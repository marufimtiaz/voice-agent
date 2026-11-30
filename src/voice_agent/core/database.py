from typing import AsyncGenerator
from sqlmodel import SQLModel
from sqlalchemy import Connection, inspect
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine, async_sessionmaker
from voice_agent.config import settings
from voice_agent.core.models import Appointment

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
        await conn.run_sync(_upgrade_legacy_appointment_table)
        await conn.run_sync(SQLModel.metadata.create_all)


def _upgrade_legacy_appointment_table(conn: Connection) -> None:
    """Rebuild an appointment table from before 15-minute slots and phone numbers.

    The old table had a UNIQUE (doctor_id, start_time) constraint that also
    counted cancelled appointments, so a cancelled slot could never be rebooked,
    and it had no patient_phone column. SQLite can't drop a constraint in place,
    so the table is recreated and its rows copied over (phone stays NULL).
    Does nothing on an up-to-date database.

    The rebuild runs in one explicit transaction. Python's sqlite3 only opens a
    transaction before INSERT/UPDATE/DELETE, so without the BEGIN the RENAME
    and CREATE TABLE would each commit on their own, and a failure part way
    through would leave every booking stranded in appointment_legacy.
    """
    if conn.dialect.name != "sqlite":
        return
    inspector = inspect(conn)
    if "appointment" not in inspector.get_table_names():
        return
    if "patient_phone" in {c["name"] for c in inspector.get_columns("appointment")}:
        return

    conn.exec_driver_sql("BEGIN")
    conn.exec_driver_sql("ALTER TABLE appointment RENAME TO appointment_legacy")
    # Indexes follow the renamed table; drop them so the new table can reuse the names.
    legacy_indexes = conn.exec_driver_sql(
        "SELECT name FROM sqlite_master WHERE type = 'index' "
        "AND tbl_name = 'appointment_legacy' AND sql IS NOT NULL"
    ).scalars().all()
    for name in legacy_indexes:
        conn.exec_driver_sql(f'DROP INDEX "{name}"')

    Appointment.__table__.create(conn)  # type: ignore[attr-defined]
    conn.exec_driver_sql(
        "INSERT INTO appointment (id, doctor_id, patient_name, start_time, status) "
        "SELECT id, doctor_id, patient_name, start_time, status FROM appointment_legacy"
    )
    conn.exec_driver_sql("DROP TABLE appointment_legacy")
