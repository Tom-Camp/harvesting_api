from collections.abc import AsyncGenerator

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.utils.config import settings

# hide_parameters: database errors otherwise include the bound values (tokens, emails) in logged tracebacks.
engine = create_async_engine(settings.database_url, pool_pre_ping=True, hide_parameters=True)
_SessionLocal = async_sessionmaker(engine, expire_on_commit=False)


async def get_session() -> AsyncGenerator[AsyncSession]:
    async with _SessionLocal() as session:
        yield session
