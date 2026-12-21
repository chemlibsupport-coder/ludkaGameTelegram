import pytest
from sqlalchemy.ext.asyncio import create_async_engine,async_sessionmaker
from bot.config import settings
from bot.db.models import Base,Admin
from bot.security import Role,get_role,require_role,PermissionDenied,may_exclude

@pytest.mark.asyncio
async def test_owner_admin_and_moderator_permissions():
    engine=create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with engine.begin() as conn: await conn.run_sync(Base.metadata.create_all)
        Session=async_sessionmaker(engine,expire_on_commit=False)
        async with Session() as session:
            session.add_all([
                Admin(user_id=200,role="admin",can_exclude=True,added_by=settings.owner_id),
                Admin(user_id=300,role="moderator",can_exclude=False,added_by=settings.owner_id)])
            await session.commit()
            assert await get_role(session,settings.owner_id)==Role.OWNER
            assert await get_role(session,200)==Role.ADMIN
            assert await get_role(session,300)==Role.MODERATOR
            assert await may_exclude(session,200) is True
            assert await may_exclude(session,300) is False
            with pytest.raises(PermissionDenied):
                await require_role(session,300,Role.ADMIN)
    finally:
        await engine.dispose()
