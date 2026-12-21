"""Application entry point."""
import asyncio
import logging
from aiogram import Bot,Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.types import BotCommand,BotCommandScopeAllPrivateChats,BotCommandScopeAllGroupChats
from bot.config import settings
from bot.db.session import acquire_polling_lock,close_db
from bot.middleware import DatabaseMiddleware
from bot.handlers import admin,binding,group
from bot.services import timers, outbox

def setup_logging() -> None:
    logging.basicConfig(level=getattr(logging,settings.log_level.upper(),logging.INFO),
        format="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s")

async def main() -> None:
    setup_logging()
    logger=logging.getLogger(__name__)
    bot=Bot(token=settings.bot_token,default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    dp=Dispatcher()
    dp.update.outer_middleware(DatabaseMiddleware())
    dp.include_router(admin.router)
    dp.include_router(binding.router)
    dp.include_router(group.router)
    outbox_task=None
    try:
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
        restored=await timers.restore(bot)
        logger.info("Восстановлено таймеров: %s",restored)
        delivered=await outbox.deliver_pending(bot)
        logger.info("Доставлено ожидающих уведомлений: %s",delivered)
        outbox_task=asyncio.create_task(outbox.retry_worker(bot),name="ludka-notification-outbox")
        @dp.errors()
        async def global_error(event,bot: Bot) -> bool:
            logger.exception("Ошибка обработки Telegram update %s",event.update.update_id,
                             exc_info=event.exception)
            try:
                await bot.send_message(settings.owner_id,
                    f"⚠️ Ошибка Ludka: {type(event.exception).__name__}. Подробности записаны в лог контейнера.")
            except Exception:
                logger.warning("Не удалось уведомить владельца об ошибке.")
            return True
        await dp.start_polling(bot,allowed_updates=["message","callback_query","my_chat_member"])
    finally:
        if outbox_task is not None:
            outbox_task.cancel()
            await asyncio.gather(outbox_task,return_exceptions=True)
        await timers.stop_all()
        await bot.session.close()
        await close_db()
        logger.info("Ludka остановлена.")

if __name__=="__main__":
    try: asyncio.run(main())
    except (KeyboardInterrupt,SystemExit): pass
