"""Session-per-update middleware with global deduplication for admin actions."""
from collections.abc import Awaitable,Callable
from typing import Any
from aiogram import BaseMiddleware
from aiogram.enums import ChatType
from aiogram.types import TelegramObject,Update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from bot.db.models import ProcessedUpdate
from bot.db.session import SessionLocal

def should_deduplicate(update: Update) -> bool:
    """Group messages are deduplicated per giveaway by Telegram message_id."""
    if update.callback_query is not None or update.my_chat_member is not None:
        return True
    if update.message is not None:
        if update.message.chat.type == ChatType.PRIVATE:
            return True
        text=update.message.text or update.message.caption or ""
        return text.lstrip().startswith("/bind")
    return False

class DatabaseMiddleware(BaseMiddleware):
    async def __call__(self,handler: Callable[[TelegramObject,dict[str,Any]],Awaitable[Any]],
                       event: TelegramObject,data: dict[str,Any]) -> Any:
        async with SessionLocal() as session:
            if isinstance(event,Update) and should_deduplicate(event):
                values={"update_id":event.update_id,
                        "update_type":event.event_type or "unknown"}
                dialect=session.bind.dialect.name
                if dialect=="postgresql":
                    statement=pg_insert(ProcessedUpdate).values(**values).on_conflict_do_nothing(
                        index_elements=["update_id"]).returning(ProcessedUpdate.update_id)
                elif dialect=="sqlite":
                    statement=sqlite_insert(ProcessedUpdate).values(**values).on_conflict_do_nothing(
                        index_elements=["update_id"]).returning(ProcessedUpdate.update_id)
                else:
                    raise RuntimeError(f"Unsupported database dialect for update deduplication: {dialect}")
                inserted=(await session.execute(statement)).scalar_one_or_none()
                if inserted is None:
                    await session.rollback()
                    return None
            data["session"]=session
            try:
                result=await handler(event,data)
                await session.commit()
                return result
            except Exception:
                await session.rollback()
                raise
