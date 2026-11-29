from datetime import datetime, time

import httpx
from fastapi import FastAPI

from voice_agent.api.schedule import router
from voice_agent.core.models import Appointment, DoctorException
from tests.conftest import at
from tests.test_booking import MON, PHONE, SAT, add_row, book, cancel, doctor_id


async def get_schedule(day=MON, raw=None):
    app = FastAPI()
    app.include_router(router)
    params = {"date": raw if raw is not None else day.isoformat()}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        return await client.get("/api/schedule", params=params)


def doctor(body, name):
    return next(d for d in body["doctors"] if d["name"] == name)


async def test_schedule_lists_hours_and_booked_slots(db):
    assert (await book(at(MON, 10)))["status"] == "confirmed"

    response = await get_schedule()
    body = response.json()

    assert response.status_code == 200
    assert body["date"] == MON.isoformat()
    assert body["slot_minutes"] == 15
    assert [d["name"] for d in body["doctors"]] == sorted(d["name"] for d in body["doctors"])
    smith = doctor(body, "Dr. Smith")
    assert smith["specialization"] == "Cardiologist"
    assert smith["hours"] == ["09:00", "17:00"]
    assert smith["booked"] == ["10:00"]
    assert doctor(body, "Dr. House")["hours"] is None


async def test_schedule_marks_both_slots_of_an_off_grid_booking(db):
    await add_row(Appointment(
        doctor_id=await doctor_id("Dr. Smith"), patient_name="Old Booking",
        start_time=datetime.combine(MON, time(11, 10)), status="scheduled",
    ))

    smith = doctor((await get_schedule()).json(), "Dr. Smith")

    assert smith["booked"] == ["11:00", "11:15"]


async def test_schedule_ignores_cancelled(db):
    await book(at(MON, 10))
    await cancel(at(MON, 10))

    assert doctor((await get_schedule()).json(), "Dr. Smith")["booked"] == []


async def test_schedule_uses_exceptions(db):
    await add_row(DoctorException(
        doctor_id=await doctor_id("Dr. House"), date=SAT,
        is_unavailable=False, start_time=time(10), end_time=time(12),
    ))

    house = doctor((await get_schedule(SAT)).json(), "Dr. House")

    assert house["hours"] == ["10:00", "12:00"]


async def test_schedule_never_contains_patient_details(db):
    await book(at(MON, 10), name="Ann Lee", phone=PHONE)

    text = (await get_schedule()).text

    assert "Ann" not in text
    assert "555" not in text


async def test_bad_date_is_400(db):
    response = await get_schedule(raw="tomorrow")

    assert response.status_code == 400
    assert response.json() == {"detail": "Use a date like 2026-11-30."}
