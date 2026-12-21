"""Persistent per-giveaway timer registry and restart recovery."""
import asyncio
import logging
from html import escape
from aiogram import Bot
from aiogram.exceptions import TelegramAPIError
from sqlalchemy import select
from bot.db.models import Giveaway,AuditLog,utcnow
from bot.db.session import SessionLocal
from bot.services.outbox import enqueue,deliver_pending
from bot.config import settings

logger=logging.getLogger(__name__)
DELIVERY_GRACE_SECONDS=6.0
RETRY_SECONDS=5.0
_error_notified:set[int]=set()
_tasks: dict[int,asyncio.Task]={}
_locks: dict[int,asyncio.Lock]={}

def lock_for(giveaway_id: int) -> asyncio.Lock:
    return _locks.setdefault(giveaway_id,asyncio.Lock())

def cancel(giveaway_id: int) -> None:
    task=_tasks.pop(giveaway_id,None)
    if task and not task.done(): task.cancel()

def schedule(bot: Bot,giveaway_id: int,deadline) -> None:
    old=_tasks.get(giveaway_id)
    if old and not old.done(): old.cancel()
    task=asyncio.create_task(_wait_until_finish(bot,giveaway_id,deadline),
                             name=f"ludka-timer-{giveaway_id}")
    _tasks[giveaway_id]=task

async def _wait_until_finish(bot: Bot,giveaway_id: int,expected_deadline) -> None:
    try:
        delay=max(0.0,(expected_deadline-utcnow()).total_seconds())+DELIVERY_GRACE_SECONDS
        while True:
            await asyncio.sleep(delay)
            try:
                async with lock_for(giveaway_id):
                    async with SessionLocal() as session:
                        game=await session.get(Giveaway,giveaway_id)
                        if game is None or game.status!="active" or game.timer_deadline_at!=expected_deadline:
                            return
                        if game.mode=="perebiv" and game.leader_id is None:
                            return
                        game.status="finished"
                        game.finished_at=utcnow()
                        if game.mode=="perebiv" and game.leader_id is not None:
                            game.winner_id=game.leader_id
                            game.winner_label=game.leader_label
                        game.timer_deadline_at=None
                        session.add(AuditLog(admin_id=0,action="giveaway_auto_finished",
                            giveaway_id=game.id,details="timer expired"))
                        group_id=game.group_id
                        if group_id and game.notifications_enabled:
                            winner_id=game.winner_id
                            winner_label=game.winner_label
                            text=(f"🏁 <b>{escape(game.name)}</b> — розыгрыш завершён.\n"+
                                  (f"🏆 Победитель: <a href=\"tg://user?id={winner_id}\">{escape(winner_label or str(winner_id))}</a>"
                                   if winner_id else "Победитель не определён."))
                            await enqueue(session,game.id,group_id,text)
                        await session.commit()
                await deliver_pending(bot,limit=1,giveaway_id=giveaway_id)
                return
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Не удалось завершить розыгрыш #%s; проверка повторится через %s сек.",giveaway_id,RETRY_SECONDS)
                if giveaway_id not in _error_notified:
                    _error_notified.add(giveaway_id)
                    try:
                        await bot.send_message(settings.owner_id,
                            f"⚠️ Ошибка автоматического завершения розыгрыша #{giveaway_id}. Бот повторит проверку.")
                    except TelegramAPIError:
                        logger.warning("Не удалось уведомить владельца об ошибке таймера.")
                # Reuse the persisted deadline: transient DB failure must never rewrite it.
                delay=RETRY_SECONDS
    except asyncio.CancelledError:
        raise
    finally:
        current=asyncio.current_task()
        if _tasks.get(giveaway_id) is current: _tasks.pop(giveaway_id,None)
        _error_notified.discard(giveaway_id)

async def restore(bot: Bot) -> int:
    async with SessionLocal() as session:
        result=await session.execute(select(Giveaway).where(
            Giveaway.status=="active",Giveaway.timer_deadline_at.is_not(None)))
        games=list(result.scalars().all())
    for game in games: schedule(bot,game.id,game.timer_deadline_at)
    return len(games)

async def stop_all() -> None:
    tasks=list(_tasks.values());_tasks.clear()
    for task in tasks:
        if not task.done(): task.cancel()
    if tasks: await asyncio.gather(*tasks,return_exceptions=True)
