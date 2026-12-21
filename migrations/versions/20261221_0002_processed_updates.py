"""Deduplicate Telegram updates globally."""
from alembic import op
import sqlalchemy as sa

revision="20261221_0002"
down_revision="20261221_0001"
branch_labels=None
depends_on=None

def upgrade():
    op.create_table("processed_updates",
        sa.Column("update_id",sa.BigInteger(),primary_key=True),
        sa.Column("update_type",sa.String(32),nullable=False),
        sa.Column("processed_at",sa.DateTime(),nullable=False,server_default=sa.func.now()))
    op.create_index("ix_processed_updates_processed_at","processed_updates",["processed_at"])

def downgrade():
    op.drop_index("ix_processed_updates_processed_at",table_name="processed_updates")
    op.drop_table("processed_updates")
