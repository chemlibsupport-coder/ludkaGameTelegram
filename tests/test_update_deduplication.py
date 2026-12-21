import pytest
from aiogram.types import Update
from sqlalchemy.ext.asyncio import async_sessionmaker,create_async_engine
from bot.db.models import Base,ProcessedUpdate
from bot.middleware import DatabaseMiddleware

@pytest.mark.asyncio
async def test_duplicate_telegram_update_is_not_dispatched_twice(monkeypatch):
    engine=create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        Session=async_sessionmaker(engine,expire_on_commit=False)
        monkeypatch.setattr("bot.middleware.SessionLocal",Session)
        calls=[]
        async def handler(event,data):
            calls.append(event.update_id)
            assert "session" in data
            return "handled"
        middleware=DatabaseMiddleware()
        update=Update(update_id=987654321)
        first=await middleware(handler,update,{})
        second=await middleware(handler,update,{})
        assert first=="handled"
        assert second is None
        assert calls==[987654321]
        async with Session() as session:
            row=await session.get(ProcessedUpdate,987654321)
            assert row is not None
            assert row.update_type=="unknown"
    finally:
        await engine.dispose()
