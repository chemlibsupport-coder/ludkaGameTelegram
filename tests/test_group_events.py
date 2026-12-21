from datetime import UTC,datetime
import pytest
from aiogram.types import Chat,Message,User
from sqlalchemy.ext.asyncio import async_sessionmaker,create_async_engine
from bot.db.models import Base,Giveaway,Exclusion
from bot.handlers.group import _claim_event,_eligible

def make_message(message_id=55,user_id=88):
    return Message(message_id=message_id,date=datetime(2026,12,21,tzinfo=UTC),
        chat=Chat(id=-100123,type="supergroup"),
        from_user=User(id=user_id,is_bot=False,first_name="Тест"),
        text="Привет")

@pytest.mark.asyncio
async def test_same_telegram_event_is_claimed_only_once_per_giveaway():
    engine=create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        Session=async_sessionmaker(engine,expire_on_commit=False)
        async with Session() as session:
            game=Giveaway(name="Test",mode="perebiv",prize="P",created_by=1)
            session.add(game)
            await session.commit()
            game_id=game.id
            message=make_message()
            assert await _claim_event(session,game_id,message,"message") is True
            await session.commit()
            assert await _claim_event(session,game_id,message,"message") is False
            await session.rollback()
            # The same Telegram message is still a different game event type.
            assert await _claim_event(session,game_id,message,"dice") is True
    finally:
        await engine.dispose()

@pytest.mark.asyncio
async def test_exclusion_and_admin_participation_are_giveaway_specific():
    engine=create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        Session=async_sessionmaker(engine,expire_on_commit=False)
        async with Session() as session:
            game=Giveaway(name="Test",mode="777",prize="P",created_by=1,
                          admins_participate=False)
            session.add(game)
            await session.commit()
            session.add(Exclusion(giveaway_id=game.id,user_id=77,full_name="Excluded",added_by=1))
            await session.commit()
            assert await _eligible(session,game,10,False) is True
            assert await _eligible(session,game,11,True) is False
            assert await _eligible(session,game,12,None) is False
            assert await _eligible(session,game,77,False) is False
            game.admins_participate=True
            await session.commit()
            assert await _eligible(session,game,11,True) is True
    finally:
        await engine.dispose()
