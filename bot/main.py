"""Ludka application entry point."""
import asyncio
import logging
from datetime import timedelta

from aiogram import Bot,Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.types import BotCommand,BotCommandScopeAllGroupChats,BotCommandScopeAllPrivateChats
from sqlalchemy import delete

from bot.config import settings
from bot.db.models import ProcessedUpdate,utcnow
from bot.db.session import SessionLocal,acquire_polling_lock,close_db
from bot.handlers import admin,binding,group
from bot.middleware import DatabaseMiddleware
from bot.services import outbox,timers

logger=logging.getLogger(__name__)
UPDATE_RETENTION_DAYS=30
UPDATE_CLEANUP_INTERVAL_SECONDS=6*60*60

def setup_logging() -> None:
    logging.basicConfig(
        level=getattr(logging,settings.log_level.upper(),logging.INFO),
        format="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s")

async def cleanup_processed_updates() -> int:
    cutoff=utcnow()-timedelta(days=UPDATE_RETENTION_DAYS)
    async with SessionLocal() as session:
        result=await session.execute(
            delete(ProcessedUpdate).where(ProcessedUpdate.processed_at<cutoff))
        await session.commit()
        return int(result.rowcount or 0)

async def update_cleanup_worker() -> None:
    while True:
        await asyncio.sleep(UPDATE_CLEANUP_INTERVAL_SECONDS)
        try:
            removed=await cleanup_processed_updates()
            logger.info("Удалено старых маркеров Telegram updates: %s",removed)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Не удалось очистить историю обработанных Telegram updates")

async def main() -> None:
    setup_logging()
    bot=Bot(token=settings.bot_token,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    dp=Dispatcher()
    dp.update.outer_middleware(DatabaseMiddleware())
    dp.include_router(admin.router)
    dp.include_router(binding.router)
    dp.include_router(group.router)

    outbox_task: asyncio.Task|None=None
    cleanup_task: asyncio.Task|None=None
    try:
        # A PostgreSQL advisory lock prevents a second poller using the same bot token
        # and database from starting concurrently.
        await acquire_polling_lock()
        me=await bot.get_me()
        logger.info("Ludka запущена: @%s (id=%s)",me.username,me.id)

        await bot.delete_webhook(drop_pending_updates=False)
        await bot.set_my_commands(
            [BotCommand(command="start",description="Открыть панель Ludka")],
            scope=BotCommandScopeAllPrivateChats())
        await bot.set_my_commands(
            [BotCommand(command="bind",description="Подтвердить привязку группы")],
            scope=BotCommandScopeAllGroupChats())

        removed=await cleanup_processed_updates()
        restored=await timers.restore(bot)
        delivered=await outbox.deliver_pending(bot)
        logger.info("Удалено маркеров: %s; восстановлено таймеров: %s; доставлено уведомлений: %s",
                    removed,restored,delivered)

        outbox_task=asyncio.create_task(
            outbox.retry_worker(bot),name="ludka-notification-outbox")
        cleanup_task=asyncio.create_task(
            update_cleanup_worker(),name="ludka-update-cleanup")

        @dp.errors()
        async def global_error(event,bot: Bot) -> bool:
            logger.error("Ошибка обработки Telegram update %s",
                         event.update.update_id,exc_info=event.exception)
            try:
                await bot.send_message(settings.owner_id,
                    f"⚠️ Ошибка Ludka: {type(event.exception).__name__}. Подробности записаны в лог контейнера.")
            except Exception:
                logger.warning("Не удалось уведомить владельца об ошибке.")
            return True

        await dp.start_polling(
            bot,allowed_updates=["message","callback_query","my_chat_member"])
    finally:
        for task in (outbox_task,cleanup_task):
            if task is not None:
                task.cancel()
                await asyncio.gather(task,return_exceptions=True)
        await timers.stop_all()
        await bot.session.close()
        await close_db()
        logger.info("Ludka остановлена.")

if __name__=="__main__":
    try:
        asyncio.run(main())
    except (KeyboardInterrupt,SystemExit):
        pass
