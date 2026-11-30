"""How the booking tools read what the model sends: tool arguments, times with
a zone suffix, dates, and phone numbers written different ways. Also the CLI's
`db` listing, which should show what the tools actually stored."""
import importlib.util
import json
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from voice_agent.core.database import get_session
from voice_agent.core.models import Appointment
from voice_agent.services.tools import AppointmentToolkit
from voice_agent.services.tool_events import build_tool_event
from tests.conftest import at, call, next_weekday

MON = next_weekday(0)


def other_offset(day) -> str:
    """A UTC offset that isn't this machine's local one on that day, so a
    conversion to local time would always move the clock."""
    local = datetime.combine(day, datetime.min.time()).astimezone().utcoffset()
    hours = 3 if local != timedelta(hours=3) else -5
    return f"{hours:+03d}:00"


async def book(time_iso, name="Ann Lee", phone="555-010-2000", doctor="Dr. Smith"):
    return await call("book_appointment", doctor_name=doctor, date_time=time_iso,
                      patient_name=name, patient_phone=phone)


async def cancel(time_iso, phone, name="Ann Lee", doctor="Dr. Smith"):
    return await call("cancel_appointment", doctor_name=doctor, date_time=time_iso,
                      patient_name=name, patient_phone=phone)


async def stored_times() -> list:
    async for session in get_session():
        rows = (await session.execute(
            Appointment.__table__.select().where(Appointment.status == "scheduled")
        )).all()
        return sorted(r.start_time for r in rows)


# --- Tool arguments that aren't a JSON object ------------------------------------

@pytest.mark.parametrize("raw", ["null", "[]", '"x"', "3"])
async def test_arguments_that_are_not_an_object_get_the_usual_error(raw):
    result = json.loads(await AppointmentToolkit.execute_tool("list_doctors", raw))
    assert result == {"error": "Invalid tool arguments"}


# --- Times with a zone suffix ----------------------------------------------------

async def test_zone_suffix_is_dropped_so_the_booking_keeps_its_clock_time(db):
    result = await book(at(MON, 10) + other_offset(MON))

    assert result["status"] == "confirmed"
    assert await stored_times() == [datetime.combine(MON, datetime.min.time()).replace(hour=10)]


async def test_utc_z_suffix_is_read_as_clinic_time(db):
    check = await call("check_availability", doctor_name="Dr. Smith", date_time=at(MON, 10) + "Z")
    assert check["status"] == "available"
    assert (await book(at(MON, 10) + "Z"))["status"] == "confirmed"
    assert (await cancel(at(MON, 10), phone="555-010-2000"))["status"] == "cancelled"


async def test_booking_result_reads_back_the_stored_time(db):
    result = await book(at(MON, 10, 15) + other_offset(MON))
    assert result["start_time"] == at(MON, 10, 15)


def test_schedule_focus_uses_the_same_clock_time():
    event = build_tool_event(
        "book_appointment",
        {"doctor_name": "smith", "date_time": "2026-11-30T10:00:00" + other_offset(MON)},
        json.dumps({"status": "confirmed", "id": 1, "doctor": "Dr. Smith"}), 5,
    )
    assert event["focus"]["time"] == "10:00"


# --- Dates that can't be read ----------------------------------------------------

@pytest.mark.parametrize("bad", ["tomorrow", "2026-12-1", "next monday"])
async def test_list_available_doctors_rejects_an_unreadable_date(db, bad):
    result = await call("list_available_doctors", date=bad)
    assert result["status"] == "error"
    assert "YYYY-MM-DD" in result["message"]


@pytest.mark.parametrize("bad", ["tomorrow", "2026-12-1"])
async def test_get_doctor_schedule_rejects_an_unreadable_date(db, bad):
    result = await call("get_doctor_schedule", doctor_name="Dr. Smith", date=bad)
    assert result["status"] == "error"
    assert "YYYY-MM-DD" in result["message"]


async def test_missing_date_still_means_today(db):
    result = await call("list_available_doctors")
    assert result["status"] == "success"
    assert result["date"] == datetime.now().date().isoformat()


# --- Phone numbers written different ways ----------------------------------------

@pytest.mark.parametrize("booked, later", [
    ("+1 555 123 4567", "555-123-4567"),
    ("555-123-4567", "+1 (555) 123-4567"),
    ("+44 7700 900123", "07700 900123"),
    ("07700 900123", "0044 7700 900123"),
    ("+33 6 12 34 56 78", "06 12 34 56 78"),
    ("06 12 34 56 78", "6 12 34 56 78"),
])
async def test_same_number_with_or_without_country_code_matches(db, booked, later):
    await book(at(MON, 10), phone=booked)

    found = await call("find_my_appointments", patient_name="Ann Lee", patient_phone=later)
    moved = await call("reschedule_appointment", doctor_name="Dr. Smith", old_date_time=at(MON, 10),
                       new_date_time=at(MON, 11), patient_name="Ann Lee", patient_phone=later)
    cancelled = await cancel(at(MON, 11), phone=later)

    assert [a["start_time"] for a in found["appointments"]] == [at(MON, 10)]
    assert moved["status"] == "rescheduled"
    assert cancelled["status"] == "cancelled"


@pytest.mark.parametrize("booked, other", [
    ("+1 555 123 4567", "+44 555 123 4567"),   # same digits, different country
    ("+1 555 123 4567", "555 123 4568"),       # one digit different
    ("+1 555 123 4567", "55 123 4567"),        # a digit dropped
    ("+44 7700 900123", "700 900123"),         # national number cut short
    ("07700 900123", "07700 900123 1"),        # an extra digit on a national number
])
async def test_different_numbers_never_match(db, booked, other):
    await book(at(MON, 10), phone=booked)

    found = await call("find_my_appointments", patient_name="Ann Lee", patient_phone=other)
    cancelled = await cancel(at(MON, 10), phone=other)

    assert found["appointments"] == []
    assert cancelled["status"] != "cancelled"


# --- The CLI's `db` listing ------------------------------------------------------

def load_cli():
    path = Path(__file__).resolve().parents[1] / "scripts" / "cli_chat.py"
    spec = importlib.util.spec_from_file_location("cli_chat", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


async def test_cli_db_listing_shows_cancelled_bookings_as_cancelled(db):
    await book(at(MON, 10))
    await book(at(MON, 11), name="Bob Ray", phone="555-010-3000")
    await cancel(at(MON, 10), phone="555-010-2000")

    lines = await load_cli().appointment_lines()

    (ann,) = [line for line in lines if "Ann Lee" in line]
    (bob,) = [line for line in lines if "Bob Ray" in line]
    assert "cancelled" in ann and "✅" not in ann
    assert "scheduled" in bob
