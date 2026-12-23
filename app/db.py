from collections.abc import AsyncGenerator

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.utils.config import settings

# hide_parameters keeps SQLAlchemy's list of bound values (tokens, emails) out of database errors. Postgres's own
# message can still quote a value, e.g. "Key (email)=(a@b.c) already exists".
engine = create_async_engine(settings.database_url, pool_pre_ping=True, hide_parameters=True)
_SessionLocal = async_sessionmaker(engine, expire_on_commit=False)


def get_session_factory() -> async_sessionmaker[AsyncSession]:
    """For background tasks, which run after the response and so need a session of their own."""
    return _SessionLocal


async def get_session() -> AsyncGenerator[AsyncSession]:
    async with _SessionLocal() as session:
        yield session
