from datetime import timedelta
import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker,create_async_engine
from bot.db.models import Base,Giveaway,utcnow
from bot.services import giveaways

class FakeBot:
    pass

@pytest.mark.asyncio
async def test_pause_keeps_remaining_time_and_resume_restores_deadline(monkeypatch):
    engine=create_async_engine("sqlite+aiosqlite:///:memory:")
    scheduled=[]
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        Session=async_sessionmaker(engine,expire_on_commit=False)
        monkeypatch.setattr(giveaways.timers,"cancel",lambda gid: None)
        monkeypatch.setattr(giveaways.timers,"schedule",lambda bot,gid,deadline: scheduled.append((gid,deadline)))
        async with Session() as session:
            game=Giveaway(name="Перебив",mode="perebiv",prize="P",created_by=1,
                group_id=-100123,status="active",timer_seconds=60,
                timer_deadline_at=utcnow()+timedelta(seconds=35),
                leader_id=99,leader_label="@leader",notifications_enabled=False)
            session.add(game)
            await session.commit()
            game_id=game.id
            assert await giveaways.pause(FakeBot(),session,game_id,actor_id=1) is True
            await session.refresh(game)
            assert game.status=="paused"
            assert game.timer_deadline_at is None
            assert game.remaining_seconds is not None
            assert 0<game.remaining_seconds<=35
            saved_remaining=game.remaining_seconds
            assert await giveaways.resume(FakeBot(),session,game_id,actor_id=1) is True
            await session.refresh(game)
            assert game.status=="active"
            assert game.remaining_seconds is None
            assert game.timer_deadline_at is not None
            assert game.timer_deadline_at>utcnow()
            assert 0<=(game.timer_deadline_at-utcnow()).total_seconds()<=saved_remaining
            assert len(scheduled)==1 and scheduled[0][0]==game_id
    finally:
        await engine.dispose()

@pytest.mark.asyncio
async def test_manual_finish_uses_last_perebiv_leader_as_winner(monkeypatch):
    engine=create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        Session=async_sessionmaker(engine,expire_on_commit=False)
        monkeypatch.setattr(giveaways.timers,"cancel",lambda gid: None)
        monkeypatch.setattr(giveaways,"deliver_pending",lambda *args,**kwargs: _noop())
        async with Session() as session:
            game=Giveaway(name="Последнее сообщение",mode="perebiv",prize="P",
                created_by=1,group_id=None,status="paused",leader_id=456,
                leader_label="@winner",notifications_enabled=False)
            session.add(game)
            await session.commit()
            assert await giveaways.finish(FakeBot(),session,game.id,actor_id=1) is True
            await session.refresh(game)
            assert game.status=="finished"
            assert game.winner_id==456
            assert game.winner_label=="@winner"
            assert game.finished_at is not None
    finally:
        await engine.dispose()

async def _noop():
    return None
