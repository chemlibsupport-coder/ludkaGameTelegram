"""Async database engine, migrations bootstrap and single-poller PostgreSQL lock."""
import logging
import hashlib
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from bot.config import settings

logger = logging.getLogger(__name__)
engine = create_async_engine(settings.database_url, pool_pre_ping=True)
SessionLocal = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
_lock_connection = None
LOCK_KEY = int.from_bytes(hashlib.sha256(settings.bot_token.encode("utf-8")).digest()[:8], "big", signed=True)

async def acquire_polling_lock() -> None:
    global _lock_connection
    if engine.url.get_backend_name() != "postgresql":
        raise RuntimeError("Для рабочего запуска требуется PostgreSQL: он обеспечивает блокировку единственного polling-процесса.")
    _lock_connection = await engine.connect()
    locked = await _lock_connection.scalar(text("SELECT pg_try_advisory_lock(:key)"), {"key": LOCK_KEY})
    if not locked:
        await _lock_connection.close()
        _lock_connection = None
        raise RuntimeError("Этот BOT_TOKEN уже обслуживается другим polling-процессом.")

async def release_polling_lock() -> None:
    global _lock_connection
    if _lock_connection is not None:
        try:
            await _lock_connection.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": LOCK_KEY})
        finally:
            await _lock_connection.close()
            _lock_connection = None

async def close_db() -> None:
    await release_polling_lock()
    await engine.dispose()
