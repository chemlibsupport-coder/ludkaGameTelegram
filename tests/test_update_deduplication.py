import pytest
from datetime import datetime,timezone
from aiogram.enums import ChatType
from aiogram.types import Chat,CallbackQuery,Message,Update,User
from sqlalchemy.ext.asyncio import async_sessionmaker,create_async_engine
from bot.db.models import Base,ProcessedUpdate
from bot.middleware import DatabaseMiddleware,should_deduplicate

def make_private_callback():
    return CallbackQuery(id="query-1",
        from_user=User(id=88,is_bot=False,first_name="Тест"),
        chat_instance="chat-instance",data="toggle")

def make_private_message():
    return Message(message_id=7,date=datetime.now(timezone.utc),
        chat=Chat(id=88,type=ChatType.PRIVATE),
        from_user=User(id=88,is_bot=False,first_name="Тест"),text="Приз")

def make_group_message():
    return Message(message_id=8,date=datetime.now(timezone.utc),
        chat=Chat(id=-100123,type="supergroup"),
        from_user=User(id=88,is_bot=False,first_name="Тест"),text="Привет")

@pytest.mark.asyncio
async def test_duplicate_callback_update_is_not_dispatched_twice(monkeypatch):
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
        update=Update(update_id=987654321,callback_query=make_private_callback())
        first=await middleware(handler,update,{})
        second=await middleware(handler,update,{})
        assert first=="handled"
        assert second is None
        assert calls==[987654321]
        async with Session() as session:
            row=await session.get(ProcessedUpdate,987654321)
            assert row is not None
            assert row.update_type=="callback_query"
    finally:
        await engine.dispose()

def test_admin_private_messages_and_callbacks_are_deduplicated_but_group_messages_are_not():
    assert should_deduplicate(Update(update_id=1,message=make_private_message())) is True
    assert should_deduplicate(Update(update_id=2,callback_query=make_private_callback())) is True
    assert should_deduplicate(Update(update_id=3,message=make_group_message())) is False
