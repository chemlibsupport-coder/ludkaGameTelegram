"""Role checks used on every privileged callback and message action."""
from enum import IntEnum
from sqlalchemy.ext.asyncio import AsyncSession
from bot.config import settings
from bot.db.models import Admin

class Role(IntEnum):
    MODERATOR=1
    ADMIN=2
    OWNER=3

class PermissionDenied(Exception):
    pass

async def get_role(session: AsyncSession, user_id: int) -> Role | None:
    if user_id == settings.owner_id:
        return Role.OWNER
    admin = await session.get(Admin,user_id)
    if admin is None:
        return None
    return Role.ADMIN if admin.role=="admin" else Role.MODERATOR

async def require_role(session: AsyncSession, user_id: int, minimum: Role=Role.MODERATOR) -> Role:
    role=await get_role(session,user_id)
    if role is None or role<minimum:
        raise PermissionDenied("Недостаточно прав.")
    return role

async def may_exclude(session: AsyncSession,user_id: int) -> bool:
    role=await get_role(session,user_id)
    if role in (Role.OWNER,Role.ADMIN):
        return True
    if role != Role.MODERATOR:
        return False
    admin=await session.get(Admin,user_id)
    return bool(admin and admin.can_exclude)
