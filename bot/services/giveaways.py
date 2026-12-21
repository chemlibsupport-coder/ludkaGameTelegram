"""State transitions and publication for independent giveaways."""
import asyncio
from datetime import timedelta
from html import escape
from aiogram import Bot
from aiogram.enums import ChatMemberStatus
from aiogram.exceptions import TelegramAPIError
from sqlalchemy.ext.asyncio import AsyncSession
from bot.db.models import GroupBinding,Giveaway,utcnow
from bot.keyboards import slot_button
from bot.services import timers
from bot.services.audit import record
from bot.services.outbox import enqueue,deliver_pending

async def create_draft(session: AsyncSession,*,name: str,description: str|None,mode: str,
                       timer_seconds: int|None,prize: str,announcement_text: str|None,
                       created_by: int,admins_participate: bool=True,
                       auto_finish: bool|None=None,notifications_enabled: bool=True) -> Giveaway:
    if not name.strip() or len(name)>100: raise ValueError("Название должно содержать 1–100 символов.")
    if mode not in {"777","perebiv"}: raise ValueError("Неизвестный режим.")
    if mode=="perebiv" and (timer_seconds is None or not 1<=timer_seconds<=86400):
        raise ValueError("Таймер «Перебива» должен быть от 1 до 86400 секунд.")
    if mode=="777" and timer_seconds is not None and not 1<=timer_seconds<=86400:
        raise ValueError("Продолжительность должна быть от 1 до 86400 секунд.")
    if not prize.strip() or len(prize)>255: raise ValueError("Приз должен содержать 1–255 символов.")
    game=Giveaway(name=name.strip(),description=description or None,mode=mode,
                  timer_seconds=timer_seconds,prize=prize.strip(),
                  announcement_text=announcement_text or None,created_by=created_by,
                  status="draft",admins_participate=admins_participate,
                  auto_finish=(bool(mode=="777" and timer_seconds) if auto_finish is None else bool(auto_finish)),
                  notifications_enabled=notifications_enabled)
    session.add(game);await session.commit()
    await record(session,created_by,"giveaway_created",game.id,f"mode={mode}; name={game.name}")
    await session.commit()
    return game

def _announcement(game: Giveaway) -> str:
    if game.announcement_text: return escape(game.announcement_text)
    lines=[f"🎁 <b>{escape(game.name)}</b>"]
    if game.description: lines.append(escape(game.description))
    lines += [f"Приз: <b>{escape(game.prize)}</b>",""]
    if game.mode=="777":
        lines.append("Отправьте настоящий слот Telegram 🎰. Победный результат — 64 (три семёрки).")
    else:
        lines.append(f"Каждое подходящее сообщение обновляет таймер на {game.timer_seconds} сек.")
        lines.append("Побеждает последний участник. Объявление может появиться с небольшой задержкой, пока бот проверяет доставленные Telegram сообщения.")
    return "\n".join(lines)

async def start(bot: Bot,session: AsyncSession,game_id: int,actor_id: int) -> bool:
    async with timers.lock_for(game_id):
        game=await session.get(Giveaway,game_id)
        if game is None or game.status!="draft": return False
        binding=await session.get(GroupBinding,1)
        if binding is None or binding.group_id is None or not binding.bot_is_admin or binding.bind_pending:
            raise RuntimeError("Сначала завершите привязку группы и проверьте права администратора бота.")
        try:
            member=await bot.get_chat_member(binding.group_id,bot.id)
        except TelegramAPIError as exc:
            binding.bot_is_admin=False
            await session.commit()
            raise RuntimeError("Не удалось проверить права бота в группе. Проверьте доступ и повторите запуск.") from exc
        if member.status not in {ChatMemberStatus.ADMINISTRATOR,ChatMemberStatus.CREATOR}:
            binding.bot_is_admin=False
            await session.commit()
            raise RuntimeError("У бота нет прав администратора в привязанной группе.")
        game.group_id=binding.group_id;game.status="active";game.started_by=actor_id
        game.started_at=utcnow();game.finished_at=None;game.winner_id=None;game.winner_label=None
        game.leader_id=None;game.leader_label=None;game.leader_message_id=None
        game.timer_deadline_at=(utcnow()+timedelta(seconds=game.timer_seconds)
            if game.mode=="777" and game.auto_finish and game.timer_seconds else None)
        await session.commit()
        try:
            sent=await bot.send_message(binding.group_id,_announcement(game),
                reply_markup=slot_button() if game.mode=="777" else None)
        except TelegramAPIError:
            game.status="draft";game.started_by=None;game.started_at=None
            game.timer_deadline_at=None;await session.commit();raise
        game.announcement_message_id=sent.message_id
        deadline=game.timer_deadline_at
        await session.commit()
        await record(session,actor_id,"giveaway_started",game.id);await session.commit()
        if deadline: timers.schedule(bot,game.id,deadline)
        return True

async def pause(bot: Bot,session: AsyncSession,game_id: int,actor_id: int) -> bool:
    async with timers.lock_for(game_id):
        game=await session.get(Giveaway,game_id)
        if game is None or game.status!="active": return False
        game.remaining_seconds=(max(0.0,(game.timer_deadline_at-utcnow()).total_seconds())
                                if game.timer_deadline_at else None)
        game.status="paused";game.timer_deadline_at=None
        group_id=game.group_id;name=game.name;notify=game.notifications_enabled
        await session.commit();timers.cancel(game_id)
        await record(session,actor_id,"giveaway_paused",game_id);await session.commit()
    if group_id and notify:
        try: await bot.send_message(group_id,f"⏸ <b>{escape(name)}</b> временно приостановлен.")
        except TelegramAPIError: pass
    return True

async def resume(bot: Bot,session: AsyncSession,game_id: int,actor_id: int) -> bool:
    async with timers.lock_for(game_id):
        game=await session.get(Giveaway,game_id)
        if game is None or game.status!="paused": return False
        game.status="active"
        if game.remaining_seconds is not None:
            game.timer_deadline_at=utcnow()+timedelta(seconds=game.remaining_seconds)
        deadline=game.timer_deadline_at;group_id=game.group_id;name=game.name;notify=game.notifications_enabled
        game.remaining_seconds=None;await session.commit()
        if deadline: timers.schedule(bot,game_id,deadline)
        await record(session,actor_id,"giveaway_resumed",game_id);await session.commit()
    if group_id and notify:
        try: await bot.send_message(group_id,f"▶️ <b>{escape(name)}</b> возобновлён.")
        except TelegramAPIError: pass
    return True

async def finish(bot: Bot,session: AsyncSession,game_id: int,actor_id: int) -> bool:
    async with timers.lock_for(game_id):
        game=await session.get(Giveaway,game_id)
        if game is None or game.status not in {"draft","active","paused"}: return False
        if game.mode=="perebiv" and game.leader_id is not None:
            game.winner_id=game.leader_id;game.winner_label=game.leader_label
        game.status="finished";game.finished_at=utcnow();game.timer_deadline_at=None
        group_id=game.group_id;name=game.name;winner_id=game.winner_id
        winner_label=game.winner_label;notify=game.notifications_enabled
        if group_id and notify:
            message=(f"🏁 <b>{escape(name)}</b> завершён.\n"+
                (f"🏆 Победитель: <a href=\"tg://user?id={winner_id}\">{escape(winner_label or str(winner_id))}</a>"
                 if winner_id else "Победитель не определён."))
            await enqueue(session,game.id,group_id,message)
        await session.commit();timers.cancel(game_id)
        await record(session,actor_id,"giveaway_finished",game_id);await session.commit()
    await deliver_pending(bot,limit=1,giveaway_id=game_id)
    return True
