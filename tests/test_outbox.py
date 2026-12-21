import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker,create_async_engine
from bot.db.models import Base,Giveaway,NotificationOutbox
from bot.services import outbox

class FakeBot:
    def __init__(self):
        self.sent=[]
    async def send_message(self,chat_id,text):
        self.sent.append((chat_id,text))
        return object()

@pytest.mark.asyncio
async def test_result_outbox_is_persisted_and_marked_delivered(monkeypatch):
    engine=create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        Session=async_sessionmaker(engine,expire_on_commit=False)
        monkeypatch.setattr(outbox,"SessionLocal",Session)
        async with Session() as session:
            game=Giveaway(name="Роза",mode="perebiv",prize="Роза",created_by=1,
                          group_id=-100123,status="finished")
            session.add(game)
            await session.commit()
            await outbox.enqueue(session,game.id,-100123,"Победитель определён")
            await session.commit()
            game_id=game.id
        bot=FakeBot()
        sent=await outbox.deliver_pending(bot,limit=1,giveaway_id=game_id)
        assert sent==1
        assert bot.sent==[(-100123,"Победитель определён")]
        async with Session() as session:
            item=(await session.execute(select(NotificationOutbox).where(
                NotificationOutbox.giveaway_id==game_id))).scalar_one()
            assert item.delivered_at is not None
            assert item.attempts==0
    finally:
        await engine.dispose()
