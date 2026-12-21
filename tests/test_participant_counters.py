from datetime import UTC,datetime
import pytest
from aiogram.types import Chat,Message,User
from sqlalchemy.ext.asyncio import async_sessionmaker,create_async_engine
from bot.db.models import Base,Giveaway,Participant
from bot.handlers.group import _participant

def make_message():
    return Message(message_id=42,date=datetime(2026,12,21,tzinfo=UTC),
        chat=Chat(id=-100123,type="supergroup"),
        from_user=User(id=88,is_bot=False,first_name="Первый",username="first_user"),
        text="Привет")

@pytest.mark.asyncio
async def test_first_participant_message_and_dice_counters_start_at_one():
    engine=create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        Session=async_sessionmaker(engine,expire_on_commit=False)
        async with Session() as session:
            game=Giveaway(name="Test",mode="777",prize="Мишка",created_by=1)
            session.add(game)
            await session.commit()
            message=make_message()
            await _participant(session,game,message,"slot")
            await session.commit()
            person=await session.get(Participant,(game.id,88))
            assert person is not None
            assert person.dice_count==1
            assert person.messages_count==0
            await _participant(session,game,message,"message")
            await session.commit()
            assert person.dice_count==1
            assert person.messages_count==1
    finally:
        await engine.dispose()
