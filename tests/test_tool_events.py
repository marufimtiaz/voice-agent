"""The tool event the browser gets after each tool call: built from the tool's
arguments and result, never from anything the browser has to parse."""
import json

from voice_agent.services.tool_events import build_tool_event


def ev(name, args, result):
    return build_tool_event(name, args, json.dumps(result), 41.6)


def test_confirmed_booking_focuses_the_slot_and_marks_change():
    e = ev("book_appointment", '{"doctor_name":"smith","date_time":"2026-11-30T10:00:00"}',
           {"status": "confirmed", "id": 1, "doctor": "Dr. Smith"})
    assert e["focus"] == {"date": "2026-11-30", "doctor": "Dr. Smith", "time": "10:00"}
    assert e["changed"] is True and e["summary"] == "→ confirmed" and e["ms"] == 42


def test_reschedule_focuses_the_new_slot():
    e = ev("reschedule_appointment", {"doctor_name": "x", "old_date_time": "2026-11-30T10:00:00",
           "new_date_time": "2026-11-30T11:15:00"}, {"status": "rescheduled", "doctor": "Dr. Smith"})
    assert e["focus"]["time"] == "11:15" and e["changed"] is True


def test_unknown_doctor_has_no_focus_and_error_status():
    e = ev("check_availability", {"doctor_name": "nobody", "date_time": "2026-11-30T10:00:00"},
           {"status": "error", "message": "Doctor not found."})
    assert e["focus"] is None and e["status"] == "error" and e["changed"] is False


def test_error_without_status_and_bad_args():
    e = ev("book_appointment", "{not json", {"error": "Invalid arguments for book_appointment"})
    assert e["args"] == {} and e["status"] == "error"


def test_list_appointments_summary_counts_booked():
    e = ev("list_appointments", {"doctor_name": "smith", "date": "2026-11-30"},
           {"status": "success", "doctor": "Dr. Smith", "appointments": [{"start_time": "x", "status": "scheduled"}] * 4})
    assert e["summary"] == "→ 4 booked" and e["focus"] == {"date": "2026-11-30", "doctor": "Dr. Smith", "time": None}


def test_available_doctors_focuses_the_date_only():
    e = ev("list_available_doctors", {"date": "2026-11-30"}, {"status": "success", "date": "2026-11-30", "available": []})
    assert e["focus"] == {"date": "2026-11-30", "doctor": None, "time": None}


def test_list_appointments_counts_only_scheduled_as_booked():
    rows = [{"start_time": "x", "status": "scheduled"}] * 2 + [{"start_time": "y", "status": "cancelled"}] * 3
    e = ev("list_appointments", {"doctor_name": "smith", "date": "2026-11-30"},
           {"status": "success", "doctor": "Dr. Smith", "appointments": rows})
    assert e["summary"] == "→ 2 booked"


def test_list_appointments_with_a_status_filter_names_that_status():
    e = ev("list_appointments", {"doctor_name": "smith", "date": "2026-11-30", "status": "cancelled"},
           {"status": "success", "doctor": "Dr. Smith", "appointments": [{"start_time": "y", "status": "cancelled"}] * 2})
    assert e["summary"] == "→ 2 cancelled"
