import pytest
from sqlalchemy.ext.asyncio import create_async_engine,async_sessionmaker
from bot.db.models import Base,Giveaway,Exclusion,Participant,utcnow
from bot.services.giveaways import create_draft

@pytest.mark.asyncio
async def test_multiple_independent_active_giveaways_and_exclusions():
    engine=create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with engine.begin() as conn: await conn.run_sync(Base.metadata.create_all)
        Session=async_sessionmaker(engine,expire_on_commit=False)
        async with Session() as session:
            one=await create_draft(session,name="Розыгрыш 1",description=None,mode="777",
                timer_seconds=None,prize="Мишка",announcement_text=None,created_by=10)
            two=await create_draft(session,name="Розыгрыш 2",description=None,mode="perebiv",
                timer_seconds=60,prize="Роза",announcement_text=None,created_by=10)
            one.status="active";two.status="active";one.group_id=two.group_id=-100123
            await session.commit()
            assert one.id!=two.id
            assert len((await session.execute(
                __import__("sqlalchemy").select(Giveaway).where(Giveaway.status=="active")
            )).scalars().all())==2
            session.add(Exclusion(giveaway_id=one.id,user_id=55,full_name="Тест",added_by=10))
            await session.commit()
            assert await session.get(Exclusion,(one.id,55)) is not None
            assert await session.get(Exclusion,(two.id,55)) is None
    finally:
        await engine.dispose()

@pytest.mark.asyncio
async def test_create_draft_validates_mode_and_timer():
    engine=create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with engine.begin() as conn: await conn.run_sync(Base.metadata.create_all)
        Session=async_sessionmaker(engine,expire_on_commit=False)
        async with Session() as session:
            with pytest.raises(ValueError):
                await create_draft(session,name="Перебив",description=None,mode="perebiv",
                    timer_seconds=None,prize="Приз",announcement_text=None,created_by=1)
            with pytest.raises(ValueError):
                await create_draft(session,name=" ",description=None,mode="777",
                    timer_seconds=None,prize="Приз",announcement_text=None,created_by=1)
            with pytest.raises(ValueError):
                await create_draft(session,name="OK",description=None,mode="777",
                    timer_seconds=86401,prize="Приз",announcement_text=None,created_by=1)
    finally:
        await engine.dispose()

@pytest.mark.asyncio
async def test_game_event_and_participant_schema_enforces_event_uniqueness():
    from sqlalchemy.exc import IntegrityError
    from bot.db.models import GameEvent
    engine=create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with engine.begin() as conn: await conn.run_sync(Base.metadata.create_all)
        Session=async_sessionmaker(engine,expire_on_commit=False)
        async with Session() as session:
            game=Giveaway(name="Test",mode="777",prize="P",created_by=1)
            session.add(game);await session.commit()
            event=GameEvent(giveaway_id=game.id,message_id=222,event_type="slot",
                user_id=333,value=64,message_date=utcnow())
            session.add(event);await session.commit()
            session.add(GameEvent(giveaway_id=game.id,message_id=222,event_type="slot",
                user_id=333,value=64,message_date=utcnow()))
            with pytest.raises(IntegrityError): await session.commit()
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_custom_settings_are_stored_per_giveaway():
    engine=create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        Session=async_sessionmaker(engine,expire_on_commit=False)
        async with Session() as session:
            first=await create_draft(session,name="Первый",description=None,mode="777",
                timer_seconds=300,prize="Мишка",announcement_text=None,created_by=10,
                admins_participate=False,auto_finish=True,notifications_enabled=False)
            second=await create_draft(session,name="Второй",description=None,mode="perebiv",
                timer_seconds=45,prize="Роза",announcement_text=None,created_by=10,
                admins_participate=True,auto_finish=False,notifications_enabled=True)
            saved_first=await session.get(Giveaway,first.id)
            saved_second=await session.get(Giveaway,second.id)
            assert saved_first is not None and saved_second is not None
            assert (saved_first.admins_participate,saved_first.auto_finish,saved_first.notifications_enabled)==(False,True,False)
            assert (saved_second.admins_participate,saved_second.auto_finish,saved_second.notifications_enabled)==(True,False,True)
    finally:
        await engine.dispose()
