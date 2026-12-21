"""Group-only event processing for any number of independent giveaways."""
import asyncio
import html
import logging
from datetime import UTC, datetime, timedelta
from aiogram import Bot, Router
from aiogram.enums import ChatMemberStatus
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command
from aiogram.types import Message, ChatMemberUpdated
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession
from bot.config import settings
from bot.db.models import GroupBinding, Giveaway, Participant, Exclusion, GameEvent, AuditLog, utcnow
from bot.keyboards import slot_button
from bot.services.timers import lock_for, schedule, cancel
from bot.services.audit import record
from bot.services.outbox import enqueue,deliver_pending

logger=logging.getLogger(__name__)
router=Router(name="group_events")
SERVICE_CONTENT_TYPES={
 "new_chat_members","left_chat_member","new_chat_title","new_chat_photo","delete_chat_photo",
 "group_chat_created","supergroup_chat_created","channel_chat_created","pinned_message",
 "video_chat_scheduled","video_chat_started","video_chat_ended","video_chat_participants_invited",
 "forum_topic_created","forum_topic_edited","forum_topic_closed","forum_topic_reopened",
 "general_forum_topic_hidden","general_forum_topic_unhidden",
}

def message_time(value: datetime) -> datetime:
    return value.astimezone(UTC).replace(tzinfo=None) if value.tzinfo else value

def is_normal_message(message: Message,bot_id: int) -> bool:
    user=message.from_user
    if user is None or user.is_bot or user.id==bot_id: return False
    if message.content_type.value in SERVICE_CONTENT_TYPES: return False
    text=message.text or message.caption or ""
    return not text.lstrip().startswith("/")

async def _eligible(session: AsyncSession,game: Giveaway,user_id: int,
                   participant_is_admin: bool|None) -> bool:
    if await session.get(Exclusion,(game.id,user_id)) is not None:
        return False
    if game.admins_participate:
        return True
    # The role is checked once per incoming message and reused for all active games.
    # None means Telegram could not verify the role; fail closed for this game.
    return participant_is_admin is False

async def _claim_event(session: AsyncSession,game_id: int,message: Message,kind: str) -> bool:
    values={"giveaway_id":game_id,"message_id":message.message_id,"event_type":kind,
            "user_id":message.from_user.id,"value":message.dice.value if message.dice else None,
            "message_date":message_time(message.date)}
    dialect=session.bind.dialect.name
    if dialect=="postgresql":
        stmt=pg_insert(GameEvent).values(**values).on_conflict_do_nothing(
            index_elements=["giveaway_id","message_id","event_type"]).returning(GameEvent.id)
    elif dialect=="sqlite":
        stmt=sqlite_insert(GameEvent).values(**values).on_conflict_do_nothing(
            index_elements=["giveaway_id","message_id","event_type"]).returning(GameEvent.id)
    else:
        raise RuntimeError(f"Unsupported SQL dialect: {dialect}")
    return (await session.execute(stmt)).scalar_one_or_none() is not None

async def _participant(session: AsyncSession,game: Giveaway,message: Message,kind: str) -> None:
    user=message.from_user
    row=await session.get(Participant,(game.id,user.id))
    now=utcnow()
    if row is None:
        row=Participant(giveaway_id=game.id,user_id=user.id,username=user.username,
                        full_name=user.full_name,first_seen_at=now,last_seen_at=now)
        session.add(row)
    row.username=user.username
    row.full_name=user.full_name
    row.last_seen_at=now
    if kind=="slot": row.dice_count=(row.dice_count or 0)+1
    else: row.messages_count=(row.messages_count or 0)+1

@router.message(Command("bind"))
async def bind_group_command(message: Message,session: AsyncSession,bot: Bot) -> None:
    if message.from_user is None or message.from_user.id!=settings.owner_id:
        return
    binding=await session.get(GroupBinding,1)
    if binding is None or not binding.bind_pending:
        return
    if message.chat.type not in {"group","supergroup"}:
        return
    member=await bot.get_chat_member(message.chat.id,bot.id)
    if member.status not in {ChatMemberStatus.ADMINISTRATOR,ChatMemberStatus.CREATOR}:
        await message.reply("Сначала выдайте Ludka права администратора группы.")
        return
    binding.group_id=message.chat.id
    binding.group_title=message.chat.title or "Telegram-группа"
    binding.bot_is_admin=True
    binding.bind_pending=False
    binding.changed_by=message.from_user.id
    await record(session,message.from_user.id,"group_bound",None,f"group={message.chat.id}; title={message.chat.title}")
    await session.commit()
    await message.reply("✅ Эта группа привязана к Ludka. Управление розыгрышами доступно владельцу в личных сообщениях бота.")

@router.my_chat_member()
async def bot_membership_changed(event: ChatMemberUpdated,session: AsyncSession,bot: Bot) -> None:
    binding=await session.get(GroupBinding,1)
    if event.chat.type not in {"group","supergroup"}:
        return
    if event.new_chat_member.user.id!=bot.id:
        return
    new_status=event.new_chat_member.status
    is_admin=new_status in {ChatMemberStatus.ADMINISTRATOR,ChatMemberStatus.CREATOR}
    if binding is not None and binding.group_id==event.chat.id:
        binding.bot_is_admin=is_admin
        if not is_admin:
            await record(session,settings.owner_id,"bot_lost_group_admin",None,f"group={event.chat.id}")
        await session.commit()
        if not is_admin:
            try: await bot.send_message(settings.owner_id,f"⚠️ Ludka потеряла права администратора в группе «{html.escape(event.chat.title or 'Группа')}». Розыгрыши не смогут корректно работать.")
            except TelegramAPIError: logger.warning("Не удалось уведомить владельца о потере прав в группе %s",event.chat.id)
        return
    if (binding is not None and binding.bind_pending and is_admin
        and event.from_user.id==settings.owner_id):
        binding.group_id=event.chat.id
        binding.group_title=event.chat.title or "Telegram-группа"
        binding.bot_is_admin=True
        binding.bind_pending=False
        binding.changed_by=event.from_user.id
        await record(session,event.from_user.id,"group_bound",None,f"group={event.chat.id}; title={event.chat.title}")
        await session.commit()
        try: await bot.send_message(settings.owner_id,f"✅ Группа «{html.escape(binding.group_title)}» успешно привязана.")
        except TelegramAPIError: logger.info("Владелец не открыл личные сообщения бота после привязки.")

@router.message()
async def process_group_message(message: Message,bot: Bot,session: AsyncSession) -> None:
    binding=await session.get(GroupBinding,1)
    if binding is None or binding.group_id is None or not binding.bot_is_admin:
        return
    if message.chat.id!=binding.group_id:
        return
    user=message.from_user
    if user is None or user.is_bot: return
    slot_event=bool(message.dice and message.dice.emoji=="🎰")
    normal=is_normal_message(message,bot.id)
    if not slot_event and not normal: return
    games=(await session.execute(select(Giveaway).where(
        Giveaway.group_id==binding.group_id,Giveaway.status=="active"))).scalars().all()
    participant_is_admin: bool|None=None
    if any(not game.admins_participate for game in games):
        try:
            member=await bot.get_chat_member(binding.group_id,user.id)
            participant_is_admin=member.status in {ChatMemberStatus.ADMINISTRATOR,ChatMemberStatus.CREATOR}
        except TelegramAPIError:
            logger.warning("Не удалось проверить административный статус участника %s; участие ограничено",user.id)
    pending_deliveries=[]
    for game in games:
        if game.announcement_message_id is None or message.message_id<=game.announcement_message_id:
            continue
        if game.mode=="777" and slot_event:
            async with lock_for(game.id):
                await session.refresh(game)
                if game.status!="active" or not await _eligible(session,game,user.id,participant_is_admin):
                    continue
                try:
                    claimed=await _claim_event(session,game.id,message,"slot")
                    if not claimed:
                        await session.rollback()
                        continue
                    await _participant(session,game,message,"slot")
                    if message.dice.value==64:
                        game.status="finished"
                        game.finished_at=utcnow()
                        game.winner_id=user.id
                        game.winner_label=f"@{user.username}" if user.username else user.full_name
                        game.timer_deadline_at=None
                        session.add(AuditLog(admin_id=0,action="giveaway_winner_777",
                            giveaway_id=game.id,details=f"user={user.id}; dice=64"))
                        label=html.escape(game.winner_label)
                        if game.notifications_enabled:
                            await enqueue(session,game.id,game.group_id,
                                f"🏆 <b>{html.escape(game.name)}</b>\nПобедитель: <a href=\"tg://user?id={user.id}\">{label}</a> — три семёрки!")
                        await session.commit()
                        cancel(game.id)
                        if game.notifications_enabled:
                            pending_deliveries.append(game.id)
                    else:
                        await session.commit()
                except Exception:
                    await session.rollback()
                    logger.exception("Ошибка обработки слота в розыгрыше #%s",game.id)
        elif game.mode=="perebiv" and normal:
            async with lock_for(game.id):
                await session.refresh(game)
                if game.status!="active" or not await _eligible(session,game,user.id,participant_is_admin):
                    continue
                sent_at=message_time(message.date)
                if game.started_at and sent_at<game.started_at:
                    continue
                if game.timer_deadline_at and sent_at>game.timer_deadline_at:
                    continue
                if game.leader_message_id and message.message_id<=game.leader_message_id:
                    continue
                try:
                    claimed=await _claim_event(session,game.id,message,"message")
                    if not claimed:
                        await session.rollback()
                        continue
                    await _participant(session,game,message,"message")
                    game.leader_id=user.id
                    game.leader_label=f"@{user.username}" if user.username else user.full_name
                    game.leader_message_id=message.message_id
                    deadline=sent_at+timedelta(seconds=game.timer_seconds)
                    game.timer_deadline_at=deadline
                    await session.commit()
                    schedule(bot,game.id,deadline)
                except Exception:
                    await session.rollback()
                    logger.exception("Ошибка обработки сообщения в розыгрыше #%s",game.id)
    for completed_id in pending_deliveries:
        try:
            await deliver_pending(bot,limit=1,giveaway_id=completed_id)
        except Exception:
            logger.exception("Не удалось сразу доставить результат розыгрыша #%s; фоновая очередь повторит отправку",completed_id)
