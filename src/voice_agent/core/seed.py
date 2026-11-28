from datetime import time
from typing import Dict, Iterable, List
from sqlmodel import select
from voice_agent.core.database import get_session
from voice_agent.core.models import Doctor, DoctorSchedule

# Plain data, not Doctor objects: ORM instances can't be re-added once a
# session has used them, which broke seeding a second database in one process.
DOCTOR_SEEDS: List[Dict[str, str]] = [
    {"name": "Dr. Smith", "specialization": "Cardiologist"},
    {"name": "Dr. Jones", "specialization": "Dermatologist"},
    {"name": "Dr. House", "specialization": "Diagnostician"},
]

SCHEDULE_SEEDS = {
    "Dr. Smith": {
        "days": range(0, 5),
        "start": time(9, 0),
        "end": time(17, 0),
    },
    "Dr. Jones": {
        "days": [0, 2, 4],
        "start": time(8, 0),
        "end": time(12, 0),
    },
    "Dr. House": {
        "days": [1, 3],
        "start": time(10, 0),
        "end": time(14, 0),
    },
}


def _build_schedules(name_map: Dict[str, Doctor]) -> List[DoctorSchedule]:
    schedules: List[DoctorSchedule] = []
    for doctor_name, spec in SCHEDULE_SEEDS.items():
        doctor = name_map.get(doctor_name)
        if doctor is None or doctor.id is None:
            raise RuntimeError(f"Seed failed: missing ID for {doctor_name}")

        for day in spec["days"]:
            schedules.append(
                DoctorSchedule(
                    doctor_id=doctor.id,
                    day_of_week=day,
                    start_time=spec["start"],
                    end_time=spec["end"],
                )
            )

    return schedules

async def seed_doctors() -> None:
    async for session in get_session():
        # Check if empty
        # SQLModel async fix: use .execute(), not .exec() for compatibility
        result = await session.execute(select(Doctor))
        first = result.scalars().first()
        
        if not first:
            print("--- Seeding Database ---")
            session.add_all([Doctor(**seed) for seed in DOCTOR_SEEDS])
            await session.commit()

            result = await session.execute(select(Doctor))
            persisted = result.scalars().all()
            name_map = {d.name: d for d in persisted}

            schedules = _build_schedules(name_map)
            session.add_all(schedules)
            await session.commit()
            print("--- Seeding Complete ---")
