from typing import AsyncGenerator
from sqlmodel import SQLModel
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine, async_sessionmaker
from voice_agent.config import settings

# Async Engine (for Services)
async_engine = create_async_engine(settings.DATABASE_URL, echo=False, future=True)

# Correctly typed factory for AsyncSession
async_session_factory = async_sessionmaker(
    bind=async_engine,
    class_=AsyncSession,
    expire_on_commit=False,
    autoflush=False
)

async def get_session() -> AsyncGenerator[AsyncSession, None]:
    """
    Dependency to provide a database session.
    Use with: async for session in get_session(): ...
    """
    async with async_session_factory() as session:
        yield session

async def init_db() -> None:
    async with async_engine.begin() as conn:
        # await conn.run_sync(SQLModel.metadata.drop_all) # UNCOMMENT TO RESET
        await conn.run_sync(SQLModel.metadata.create_all)
