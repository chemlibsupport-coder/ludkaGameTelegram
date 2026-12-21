from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine,inspect
from bot.config import settings

def test_alembic_upgrade_creates_all_runtime_tables(tmp_path,monkeypatch):
    database=tmp_path/"migration.db"
    monkeypatch.setattr(settings,"database_url",f"sqlite+aiosqlite:///{database}")
    config=Config("alembic.ini")
    command.upgrade(config,"head")
    engine=create_engine(f"sqlite:///{database}")
    try:
        tables=set(inspect(engine).get_table_names())
        assert {
            "group_binding","giveaways","participants","exclusions","admins",
            "audit_log","game_events","notification_outbox","processed_updates","alembic_version"
        }.issubset(tables)
        assert "ix_notification_pending" in {
            index["name"] for index in inspect(engine).get_indexes("notification_outbox")
        }
        assert "ix_processed_updates_processed_at" in {
            index["name"] for index in inspect(engine).get_indexes("processed_updates")
        }
    finally:
        engine.dispose()
