"""Integration coverage against a real PostgreSQL service."""
import asyncio
import os
from datetime import datetime,timezone

import pytest
from alembic import command
from alembic.config import Config
from aiogram.types import Chat,Message,User
from sqlalchemy import inspect,text
from sqlalchemy.ext.asyncio import async_sessionmaker,create_async_engine

from bot.config import settings
from bot.db.models import Giveaway,utcnow
from bot.handlers.group import _claim_event

def test_postgresql_migrations_and_per_giveaway_event_deduplication(monkeypatch):
    url=os.getenv("TEST_POSTGRES_URL")
    if not url:
        pytest.skip("TEST_POSTGRES_URL is not configured")

    monkeypatch.setattr(settings,"database_url",url)
    command.upgrade(Config("alembic.ini"),"head")

    async def verify():
        engine=create_async_engine(url,pool_pre_ping=True)
        try:
            async with engine.connect() as connection:
                revision=await connection.scalar(text("SELECT version_num FROM alembic_version"))
                tables=await connection.run_sync(lambda conn:set(inspect(conn).get_table_names()))
                indexes=await connection.run_sync(
                    lambda conn:{item["name"] for item in inspect(conn).get_indexes("processed_updates")})
            assert revision=="20261221_0002"
            assert {"giveaways","game_events","notification_outbox","processed_updates"}.issubset(tables)
            assert "ix_processed_updates_processed_at" in indexes

            Sessions=async_sessionmaker(engine,expire_on_commit=False)
            async with Sessions() as session:
                first=Giveaway(name="PG 777",mode="777",prize="Мишка",
                    created_by=1,status="active",group_id=-100123)
                second=Giveaway(name="PG Перебив",mode="perebiv",prize="Роза",
                    created_by=1,status="active",group_id=-100123,timer_seconds=30)
                session.add_all([first,second])
                await session.commit()
                first_id,second_id=first.id,second.id
                assert first_id!=second_id

                message=Message(message_id=500,date=datetime.now(timezone.utc),
                    chat=Chat(id=-100123,type="supergroup"),
                    from_user=User(id=88,is_bot=False,first_name="PG test"),
                    text="Проверка события")
                assert await _claim_event(session,first_id,message,"message") is True
                await session.commit()
                assert await _claim_event(session,first_id,message,"message") is False
                await session.rollback()
                # A separate giveaway gets its own unique event row for the same Telegram message.
                assert await _claim_event(session,second_id,message,"message") is True
                await session.commit()
        finally:
            await engine.dispose()

    asyncio.run(verify())
