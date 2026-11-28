from datetime import datetime, time

from sqlmodel import SQLModel

from voice_agent.core.database import init_db
from voice_agent.core.models import Doctor, DoctorException, DoctorSchedule
from voice_agent.core.seed import seed_doctors
from tests.conftest import at, call, next_weekday

MON = next_weekday(0)

# The appointment table as created before slots/phone numbers existed
# (copied from a real hospital.db).
OLD_APPOINTMENT_DDL = [
    """CREATE TABLE appointment (
        id INTEGER NOT NULL,
        doctor_id INTEGER NOT NULL,
        patient_name VARCHAR(128) NOT NULL,
        start_time DATETIME NOT NULL,
        status VARCHAR(16) NOT NULL,
        PRIMARY KEY (id),
        CONSTRAINT uq_doctor_start_time UNIQUE (doctor_id, start_time),
        CONSTRAINT ck_appointment_status CHECK (status IN ('scheduled', 'cancelled', 'completed')),
        FOREIGN KEY(doctor_id) REFERENCES doctor (id)
    )""",
    "CREATE INDEX ix_appointment_start_time ON appointment (start_time)",
    "CREATE INDEX ix_appointment_doctor_id ON appointment (doctor_id)",
    "CREATE INDEX ix_appt_doctor_time_status ON appointment (doctor_id, start_time, status)",
]


async def make_old_database(engine) -> None:
    async with engine.begin() as conn:
        tables = [SQLModel.metadata.tables[t.__tablename__] for t in (Doctor, DoctorSchedule, DoctorException)]
        await conn.run_sync(lambda sync: SQLModel.metadata.create_all(sync, tables=tables))
        for ddl in OLD_APPOINTMENT_DDL:
            await conn.exec_driver_sql(ddl)
    await seed_doctors()
    async with engine.begin() as conn:
        for row_id, name, hour, status in [(1, "Ann Lee", 10, "cancelled"), (2, "Cy Diaz", 11, "scheduled")]:
            await conn.exec_driver_sql(
                "INSERT INTO appointment (id, doctor_id, patient_name, start_time, status) "
                "VALUES (?, (SELECT id FROM doctor WHERE name = 'Dr. Smith'), ?, ?, ?)",
                # SQLAlchemy's SQLite DATETIME storage format.
                (row_id, name, datetime.combine(MON, time(hour)).strftime("%Y-%m-%d %H:%M:%S.%f"), status),
            )


async def appointment_rows(engine):
    async with engine.connect() as conn:
        result = await conn.exec_driver_sql(
            "SELECT id, patient_name, status, patient_phone FROM appointment ORDER BY id"
        )
        return [tuple(r) for r in result]


async def test_migration_keeps_existing_appointments(empty_db):
    await make_old_database(empty_db)

    await init_db()

    assert await appointment_rows(empty_db) == [
        (1, "Ann Lee", "cancelled", None),
        (2, "Cy Diaz", "scheduled", None),
    ]


async def test_migration_frees_cancelled_slots(empty_db):
    await make_old_database(empty_db)

    await init_db()

    rebook = await call("book_appointment", doctor_name="Dr. Smith", date_time=at(MON, 10),
                        patient_name="Bob Ray", patient_phone="555-010-3000")
    taken = await call("book_appointment", doctor_name="Dr. Smith", date_time=at(MON, 11),
                       patient_name="Bob Ray", patient_phone="555-010-3000")
    assert rebook["status"] == "confirmed"
    assert taken["status"] == "failed"


async def test_migration_is_idempotent(empty_db):
    await make_old_database(empty_db)

    await init_db()
    await init_db()

    assert len(await appointment_rows(empty_db)) == 2


async def test_legacy_appointment_without_phone_cannot_be_cancelled_over_the_phone(empty_db):
    await make_old_database(empty_db)
    await init_db()

    result = await call("cancel_appointment", doctor_name="Dr. Smith", date_time=at(MON, 11),
                        patient_name="Cy Diaz", patient_phone="555-010-3000")

    assert result["status"] != "cancelled"
