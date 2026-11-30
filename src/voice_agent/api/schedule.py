from datetime import date, datetime, time, timedelta
from typing import Optional

from fastapi import APIRouter, HTTPException
from sqlmodel import select

from voice_agent.core.database import get_session
from voice_agent.core.models import Appointment, Doctor, DoctorException, DoctorSchedule
from voice_agent.services.tools import SLOT, SLOT_MINUTES, AppointmentToolkit

router = APIRouter()

# day_schedule looks one slot back into the previous day and up to the next
# midnight, which datetime can't do for its very first and last days.
FIRST_DAY = date.min + timedelta(days=1)
LAST_DAY = date.max - timedelta(days=1)


def _hhmm(t: time) -> str:
    return t.strftime("%H:%M")


def _booked_slots(starts: list[datetime], day: date) -> list[str]:
    """Quarter-hour slots overlapped by appointments starting at `starts`.

    An appointment occupies [start, start + SLOT), so one booked off the grid
    (11:10) marks two slots (11:00 and 11:15).
    """
    midnight = datetime.combine(day, time())
    slots = set()
    for start in starts:
        minutes = (start - midnight) // timedelta(minutes=1)
        slot = midnight + timedelta(minutes=minutes - minutes % SLOT_MINUTES)
        while slot < start + SLOT:
            if slot.date() == day:
                slots.add(slot)
            slot += SLOT
    return [_hhmm(s.time()) for s in sorted(slots)]


async def day_schedule(day: date) -> dict:
    """Working hours and booked slots per doctor for one day. No patient details."""
    day_start = datetime.combine(day, time())
    doctors = []
    async for session in get_session():
        found = (await session.execute(select(Doctor).order_by(Doctor.name))).scalars().all()
        schedules = (await session.execute(select(DoctorSchedule))).scalars().all()
        exceptions = (await session.execute(
            select(DoctorException).where(DoctorException.date == day)
        )).scalars().all()
        appointments = (await session.execute(
            select(Appointment).where(
                Appointment.status == "scheduled",
                Appointment.start_time >= day_start - SLOT,
                Appointment.start_time < day_start + timedelta(days=1),
            )
        )).scalars().all()

        for doc in found:
            hours = AppointmentToolkit._working_hours(
                [s for s in schedules if s.doctor_id == doc.id],
                [e for e in exceptions if e.doctor_id == doc.id],
                day,
            )
            doctors.append({
                "name": doc.name,
                "specialization": doc.specialization,
                "hours": [_hhmm(hours[0]), _hhmm(hours[1])] if hours else None,
                "booked": _booked_slots(
                    [a.start_time for a in appointments if a.doctor_id == doc.id], day
                ),
            })
    return {"date": day.isoformat(), "slot_minutes": SLOT_MINUTES, "doctors": doctors}


@router.get("/api/schedule")
async def get_schedule(date: Optional[str] = None) -> dict:
    try:
        day = datetime.strptime(date, "%Y-%m-%d").date() if date else datetime.now().date()
    except ValueError:
        raise HTTPException(status_code=400, detail="Use a date like 2026-11-30.")
    if not FIRST_DAY <= day <= LAST_DAY:
        raise HTTPException(status_code=400, detail="That date is out of range.")
    return await day_schedule(day)
