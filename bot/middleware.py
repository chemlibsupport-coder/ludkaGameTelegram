"""Session-per-update middleware with global Telegram update deduplication."""
from collections.abc import Awaitable,Callable
from typing import Any
from aiogram import BaseMiddleware
from aiogram.types import TelegramObject,Update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from bot.db.models import ProcessedUpdate
from bot.db.session import SessionLocal

class DatabaseMiddleware(BaseMiddleware):
    async def __call__(self,handler: Callable[[TelegramObject,dict[str,Any]],Awaitable[Any]],
                       event: TelegramObject,data: dict[str,Any]) -> Any:
        async with SessionLocal() as session:
            if isinstance(event,Update):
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
                await session.commit()
                if inserted is None:
                    return None
            data["session"]=session
            return await handler(event,data)
