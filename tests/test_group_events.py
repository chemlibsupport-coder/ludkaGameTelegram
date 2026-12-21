from datetime import UTC,datetime,timedelta
import pytest
from aiogram.types import Chat,Message,User,Dice
from sqlalchemy.ext.asyncio import async_sessionmaker,create_async_engine
from bot.db.models import Base,Giveaway,Exclusion,GroupBinding,Participant,utcnow
from bot.handlers.group import _claim_event,_eligible,process_group_message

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


class FakeBot:
    id=999

@pytest.mark.asyncio
async def test_active_perebiv_message_updates_leader_and_timer(monkeypatch):
    engine=create_async_engine("sqlite+aiosqlite:///:memory:")
    scheduled=[]
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        Session=async_sessionmaker(engine,expire_on_commit=False)
        monkeypatch.setattr("bot.handlers.group.schedule",
            lambda bot,giveaway_id,deadline: scheduled.append((giveaway_id,deadline)))
        async with Session() as session:
            session.add(GroupBinding(id=1,group_id=-100123,group_title="Test",
                                     bot_is_admin=True,bind_pending=False))
            started=utcnow()-timedelta(seconds=10)
            game=Giveaway(name="Перебив test",mode="perebiv",prize="P",created_by=1,
                group_id=-100123,status="active",started_at=started,
                announcement_message_id=1,timer_seconds=60,admins_participate=True)
            session.add(game)
            await session.commit()
            game_id=game.id
            message=make_message(message_id=2,user_id=88)
            message.date=datetime.now(UTC)
            await process_group_message(message,FakeBot(),session)
            await session.refresh(game)
            assert game.leader_id==88
            assert game.leader_message_id==2
            assert game.timer_deadline_at is not None
            assert game.timer_seconds==60
            assert len(scheduled)==1
            assert scheduled[0][0]==game_id
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_real_telegram_slot_value_64_finishes_777_and_records_winner(monkeypatch):
    engine=create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        Session=async_sessionmaker(engine,expire_on_commit=False)
        async with Session() as session:
            session.add(GroupBinding(id=1,group_id=-100123,group_title="Test",
                                     bot_is_admin=True,bind_pending=False))
            game=Giveaway(name="777 test",mode="777",prize="Мишка",created_by=1,
                group_id=-100123,status="active",announcement_message_id=1,
                notifications_enabled=False)
            session.add(game)
            await session.commit()
            game_id=game.id
            message=Message(message_id=2,date=datetime.now(UTC),
                chat=Chat(id=-100123,type="supergroup"),
                from_user=User(id=88,is_bot=False,first_name="Слот"),
                dice=Dice(emoji="🎰",value=64))
            await process_group_message(message,FakeBot(),session)
            await session.refresh(game)
            assert game.status=="finished"
            assert game.winner_id==88
            assert game.winner_label=="Слот"
            participant=await session.get(Participant,(game_id,88))
            assert participant is not None
            assert participant.dice_count==1
    finally:
        await engine.dispose()
