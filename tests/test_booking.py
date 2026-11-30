from datetime import date, datetime, time, timedelta

from sqlmodel import select

from voice_agent.core.database import get_session
from voice_agent.core.models import Appointment, Doctor, DoctorException
from tests.conftest import at, call, next_weekday

MON = next_weekday(0)
SAT = next_weekday(5)
PHONE = "555-010-2000"


async def book(time_iso, name="Ann Lee", phone=PHONE, doctor="Dr. Smith"):
    args = {"doctor_name": doctor, "date_time": time_iso, "patient_name": name}
    if phone is not None:
        args["patient_phone"] = phone
    return await call("book_appointment", **args)


async def cancel(time_iso, name="Ann Lee", phone=PHONE, doctor="Dr. Smith"):
    return await call(
        "cancel_appointment",
        doctor_name=doctor, date_time=time_iso, patient_name=name, patient_phone=phone,
    )


async def doctor_id(name: str) -> int:
    async for session in get_session():
        doctor = (await session.execute(select(Doctor).where(Doctor.name == name))).scalars().one()
        return doctor.id


async def add_row(row) -> None:
    async for session in get_session():
        session.add(row)
        await session.commit()


# --- Cancelled slots ---------------------------------------------------------

async def test_cancelled_slot_can_be_rebooked(db):
    assert (await book(at(MON, 10)))["status"] == "confirmed"
    assert (await cancel(at(MON, 10)))["status"] == "cancelled"

    result = await book(at(MON, 10), name="Bob Ray", phone="555-010-3000")

    assert result["status"] == "confirmed"


# --- 15-minute slots ---------------------------------------------------------

async def test_booking_off_the_quarter_hour_is_rejected(db):
    assert (await book(at(MON, 11, 10)))["status"] == "failed"
    assert (await book(at(MON, 11, 15)))["status"] == "confirmed"


async def test_booking_must_end_within_working_hours(db):
    # Dr. Smith works until 17:00; a 15-minute slot at 16:50 would run over.
    assert (await book(at(MON, 16, 50)))["status"] == "failed"
    assert (await book(at(MON, 16, 45)))["status"] == "confirmed"


async def test_booking_overlapping_an_existing_appointment_is_rejected(db):
    # A legacy appointment booked off the grid at 11:10 occupies 11:10-11:25.
    await add_row(Appointment(
        doctor_id=await doctor_id("Dr. Smith"), patient_name="Old Booking",
        start_time=datetime.combine(MON, time(11, 10)), status="scheduled",
    ))

    assert (await book(at(MON, 11, 0)))["status"] == "failed"
    assert (await book(at(MON, 11, 15)))["status"] == "failed"
    assert (await book(at(MON, 11, 30)))["status"] == "confirmed"


# --- Past times --------------------------------------------------------------

async def test_booking_in_the_past_is_rejected(db):
    past = date.today() - timedelta(days=7)
    while past.weekday() > 4:  # a weekday Dr. Smith works
        past -= timedelta(days=1)

    assert (await book(at(past, 10)))["status"] == "failed"
    check = await call("check_availability", doctor_name="Dr. Smith", date_time=at(past, 10))
    assert check["status"] != "available"


# --- Caller identity ---------------------------------------------------------

async def test_booking_requires_a_phone_number(db):
    assert (await book(at(MON, 10), phone=None))["status"] != "confirmed"
    assert (await book(at(MON, 10), phone="no number"))["status"] != "confirmed"


async def test_cancel_with_the_wrong_phone_number_is_refused(db):
    await book(at(MON, 10))

    result = await cancel(at(MON, 10), phone="555-999-9999")

    assert result["status"] != "cancelled"
    check = await call("check_availability", doctor_name="Dr. Smith", date_time=at(MON, 10))
    assert check["status"] != "available"


async def test_cancel_ignores_name_case_and_phone_formatting(db):
    await book(at(MON, 10), name="Ann Lee", phone="555-010-2000")

    result = await cancel(at(MON, 10), name="  ann lee ", phone="(555) 010 2000")

    assert result["status"] == "cancelled"


async def test_reschedule_requires_the_matching_phone_number(db):
    await book(at(MON, 10))
    args = dict(doctor_name="Dr. Smith", old_date_time=at(MON, 10),
                new_date_time=at(MON, 14), patient_name="Ann Lee")

    refused = await call("reschedule_appointment", **args, patient_phone="555-999-9999")
    accepted = await call("reschedule_appointment", **args, patient_phone=PHONE)

    assert refused["status"] != "rescheduled"
    assert accepted["status"] == "rescheduled"


# --- Privacy -----------------------------------------------------------------

async def test_list_appointments_does_not_reveal_patients(db):
    await book(at(MON, 10), name="Ann Lee", phone=PHONE)

    result = await call("list_appointments", doctor_name="Dr. Smith", date=MON.isoformat())

    assert [a["start_time"] for a in result["appointments"]] == [at(MON, 10)]
    for appointment in result["appointments"]:
        assert set(appointment) <= {"start_time", "status"}
    assert "Ann Lee" not in str(result) and "555" not in str(result)


# --- Schedule exceptions -----------------------------------------------------

async def test_extra_clinic_day_is_listed_and_bookable(db):
    # Dr. House normally works Tue/Thu; add a Saturday clinic 10:00-12:00.
    await add_row(DoctorException(
        doctor_id=await doctor_id("Dr. House"), date=SAT,
        is_unavailable=False, start_time=time(10), end_time=time(12),
    ))

    listed = await call("list_available_doctors", date=SAT.isoformat())
    check = await call("check_availability", doctor_name="Dr. House", date_time=at(SAT, 10, 30))

    assert [d["name"] for d in listed["available"]] == ["Dr. House"]
    assert check["status"] == "available"
    assert (await book(at(SAT, 10, 30), doctor="Dr. House"))["status"] == "confirmed"
    assert (await book(at(SAT, 11, 50), doctor="Dr. House"))["status"] == "failed"


async def test_exception_without_hours_keeps_the_weekly_schedule(db):
    # An exception that neither cancels the day nor sets hours changes nothing.
    await add_row(DoctorException(
        doctor_id=await doctor_id("Dr. Smith"), date=MON, is_unavailable=False,
    ))

    listed = await call("list_available_doctors", date=MON.isoformat(), specialization="Cardiologist")
    check = await call("check_availability", doctor_name="Dr. Smith", date_time=at(MON, 10))

    assert [d["name"] for d in listed["available"]] == ["Dr. Smith"]
    assert check["status"] == "available"


# --- Finding a caller's own appointments ------------------------------------

async def find_mine(name="Ann Lee", phone=PHONE):
    return await call("find_my_appointments", patient_name=name, patient_phone=phone)


async def test_find_my_appointments_lists_upcoming_bookings_for_that_caller(db):
    await book(at(MON, 14))
    await book(at(MON, 10))
    await book(at(next_weekday(1), 11), doctor="Dr. House")
    await book(at(MON, 11), name="Bob Ray", phone="555-010-3000")

    result = await find_mine(name=" ann  LEE", phone="(555) 010-2000")

    assert result["status"] == "success"
    assert [(a["doctor"], a["start_time"]) for a in result["appointments"]] == sorted(
        [("Dr. Smith", at(MON, 10)), ("Dr. Smith", at(MON, 14)), ("Dr. House", at(next_weekday(1), 11))],
        key=lambda pair: pair[1],
    )
    assert "Bob Ray" not in str(result)


async def test_find_my_appointments_skips_cancelled_and_past_bookings(db):
    await book(at(MON, 10))
    await cancel(at(MON, 10))
    await add_row(Appointment(
        doctor_id=await doctor_id("Dr. Smith"), patient_name="Ann Lee", patient_phone="5550102000",
        start_time=datetime.combine(date.today() - timedelta(days=3), time(10)), status="scheduled",
    ))

    result = await find_mine()

    assert result["appointments"] == []


async def test_find_my_appointments_needs_the_matching_phone_number(db):
    await book(at(MON, 10))

    wrong_phone = await find_mine(phone="555-999-9999")
    no_phone = await find_mine(phone="")

    assert wrong_phone["appointments"] == []
    assert no_phone["status"] == "error"
    assert "Ann Lee" not in str(wrong_phone) and at(MON, 10) not in str(wrong_phone)


async def test_cancel_and_reschedule_results_name_the_doctor(db):
    await book(at(MON, 10), doctor="smith")
    moved = await call("reschedule_appointment", doctor_name="doctor smith", old_date_time=at(MON, 10),
                       new_date_time=at(MON, 11), patient_name="Ann Lee", patient_phone=PHONE)
    cancelled = await cancel(at(MON, 11), doctor="Smith")
    assert moved["doctor"] == "Dr. Smith"
    assert cancelled["doctor"] == "Dr. Smith"


async def test_failed_booking_names_the_doctor(db):
    assert (await book(at(MON, 10, 10), doctor="smith"))["doctor"] == "Dr. Smith"


async def test_booking_keeps_the_callers_name_and_phone_out_of_the_logs(db, caplog):
    import logging
    caplog.set_level(logging.INFO)

    result = await book(at(MON, 10), name="Zelda Quist")

    assert result["status"] == "confirmed"
    logged = "\n".join(r.getMessage() for r in caplog.records)
    assert "Zelda Quist" not in logged and PHONE not in logged
