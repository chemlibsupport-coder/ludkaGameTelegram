"""Persistent best-effort delivery queue for important giveaway results."""
import asyncio
import logging
from datetime import timedelta
from aiogram import Bot
from aiogram.exceptions import TelegramAPIError
from sqlalchemy import select
from bot.db.models import NotificationOutbox,utcnow
from bot.db.session import SessionLocal
from bot.config import settings

logger=logging.getLogger(__name__)
_delivery_lock=asyncio.Lock()

async def enqueue(session,giveaway_id: int,group_id: int,text: str,kind: str="result") -> None:
    session.add(NotificationOutbox(giveaway_id=giveaway_id,kind=kind,
        group_id=group_id,message_text=text))

async def deliver_pending(bot: Bot,limit: int=50,giveaway_id: int|None=None) -> int:
    # Single-process lock prevents worker and immediate delivery from sending the same row concurrently.
    async with _delivery_lock:
        async with SessionLocal() as session:
            query=select(NotificationOutbox.id).where(NotificationOutbox.delivered_at.is_(None))
            if giveaway_id is not None:
                query=query.where(NotificationOutbox.giveaway_id==giveaway_id)
            ids=list((await session.execute(query.order_by(
                NotificationOutbox.created_at,NotificationOutbox.id).limit(limit))).scalars().all())
        delivered=0
        for item_id in ids:
            async with SessionLocal() as session:
                item=await session.get(NotificationOutbox,item_id)
                if item is None or item.delivered_at is not None:
                    continue
                try:
                    await bot.send_message(item.group_id,item.message_text)
                except TelegramAPIError as exc:
                    item.attempts=(item.attempts or 0)+1
                    item.last_error=f"{type(exc).__name__}: {str(exc)[:1000]}"
                    await session.commit()
                    logger.warning("Не доставлено уведомление #%s для розыгрыша #%s (попытка %s)",
                        item.id,item.giveaway_id,item.attempts)
                    if item.attempts==1:
                        try:
                            await bot.send_message(settings.owner_id,
                                f"⚠️ Ludka не смогла отправить результат розыгрыша #{item.giveaway_id}. Повторная доставка будет выполнена автоматически.")
                        except TelegramAPIError:
                            logger.warning("Не удалось уведомить владельца об ошибке доставки.")
                    continue
                item.delivered_at=utcnow()
                item.last_error=None
                await session.commit()
                delivered+=1
        return delivered

async def retry_worker(bot: Bot,interval_seconds: float=30.0) -> None:
    while True:
        await asyncio.sleep(interval_seconds)
        try:
            await deliver_pending(bot)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Ошибка фоновой доставки уведомлений Ludka")
