"""Persist administrative audit events in the same DB transaction as the action."""
from sqlalchemy.ext.asyncio import AsyncSession
from bot.db.models import AuditLog

async def record(session: AsyncSession, admin_id: int, action: str,
                 giveaway_id: int | None=None, details: str | None=None,
                 result: str="success") -> None:
    session.add(AuditLog(admin_id=admin_id,action=action,giveaway_id=giveaway_id,
                         details=details,result=result))
    await session.flush()
