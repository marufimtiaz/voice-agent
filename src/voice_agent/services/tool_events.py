"""The `tool` event the browser gets after each tool call.

Everything the page shows about a tool call is worked out here, from the
arguments the model sent and the JSON the tool returned, so the browser never
parses tool results itself.
"""
import json
from datetime import date, time
from typing import Any

from voice_agent.services.tools import AppointmentToolkit

# A successful result with one of these statuses changed the schedule.
_CHANGES = {
    "book_appointment": "confirmed",
    "cancel_appointment": "cancelled",
    "reschedule_appointment": "rescheduled",
}

# Tools whose result names a doctor but no single slot or day to show.
_NO_FOCUS = {"list_doctors", "list_doctors_by_specialization", "find_my_appointments"}

_WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")


def _parse_args(args: dict[str, Any] | str | None) -> dict[str, Any]:
    """The tool arguments as a dict; anything unparseable becomes {}."""
    if isinstance(args, dict):
        return args
    if isinstance(args, str):
        try:
            parsed = json.loads(args)
        except ValueError:
            return {}
        return parsed if isinstance(parsed, dict) else {}
    return {}


def _parse_result(result_json: str) -> dict[str, Any]:
    try:
        parsed = json.loads(result_json)
    except ValueError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _status(result: dict[str, Any]) -> str:
    if isinstance(result.get("status"), str):
        return result["status"]
    return "error" if "error" in result else "unknown"


def _date_arg(value: Any) -> date | None:
    return AppointmentToolkit._parse_date(value) if isinstance(value, str) else None


def _focus(name: str, args: dict[str, Any], result: dict[str, Any]) -> dict[str, Any] | None:
    """Where the schedule should jump to, or None."""
    if name in _NO_FOCUS:
        return None
    if name == "list_available_doctors":
        day = _date_arg(result.get("date")) or _date_arg(args.get("date"))
        return {"date": day.isoformat(), "doctor": None, "time": None} if day else None

    doctor = result.get("doctor")
    if not isinstance(doctor, str):
        return None
    if name in ("list_appointments", "get_doctor_schedule"):
        day = _date_arg(args.get("date")) or _date_arg(result.get("date"))
        return {"date": day.isoformat(), "doctor": doctor, "time": None} if day else None

    key = "new_date_time" if name == "reschedule_appointment" else "date_time"
    value = args.get(key)
    when = AppointmentToolkit._parse_datetime(value) if isinstance(value, str) else None
    if when is None:
        return None
    return {"date": when.date().isoformat(), "doctor": doctor, "time": when.strftime("%H:%M")}


def _hhmm(value: str) -> str:
    try:
        return time.fromisoformat(value).strftime("%H:%M")
    except ValueError:
        return value


def _schedule_summary(args: dict[str, Any], result: dict[str, Any]) -> str:
    """'→ Mon 09:00–17:00' for the asked-about day, else the working weekdays."""
    rows = [r for r in result.get("schedule") or [] if isinstance(r, dict)]
    day = _date_arg(args.get("date"))
    if day is None:
        days = sorted({r.get("day_of_week") for r in rows if isinstance(r.get("day_of_week"), int)})
        return "→ " + (", ".join(_WEEKDAYS[d] for d in days if 0 <= d <= 6) or "no working days")

    weekday = _WEEKDAYS[day.weekday()]
    for ex in result.get("exceptions") or []:
        if ex.get("is_unavailable"):
            return f"→ off {weekday}"
        if ex.get("start_time") and ex.get("end_time"):
            return f"→ {weekday} {_hhmm(ex['start_time'])}–{_hhmm(ex['end_time'])}"
    for r in rows:
        if r.get("day_of_week") == day.weekday():
            return f"→ {weekday} {_hhmm(str(r.get('start_time')))}–{_hhmm(str(r.get('end_time')))}"
    return f"→ off {weekday}"


def _appointments_summary(args: dict[str, Any], result: dict[str, Any]) -> str:
    """'→ 4 booked' counts scheduled rows only: unfiltered, the tool also returns
    cancelled ones. With a status filter the rows all have that status, so name it."""
    rows = [a for a in result.get("appointments") or [] if isinstance(a, dict)]
    wanted = args.get("status")
    if isinstance(wanted, str) and wanted and wanted != "scheduled":
        return f"→ {sum(1 for a in rows if a.get('status') == wanted)} {wanted}"
    return f"→ {sum(1 for a in rows if a.get('status') == 'scheduled')} booked"


def _summary(name: str, args: dict[str, Any], result: dict[str, Any], status: str) -> str:
    """A short human line for the tool call. Counts only: no patient details."""
    if status in ("error", "unknown"):
        message = result.get("message") or result.get("error")
        return f"→ {message}" if isinstance(message, str) and message else f"→ {status}"
    if status == "failed" and isinstance(result.get("reason"), str):
        return f"→ failed: {result['reason']}"
    if status == "success":
        if name == "list_appointments":
            return _appointments_summary(args, result)
        if name == "list_available_doctors":
            return f"→ {len(result.get('available') or [])} available"
        if name in ("list_doctors", "list_doctors_by_specialization"):
            return f"→ {len(result.get('doctors') or [])} doctors"
        if name == "find_my_appointments":
            count = len(result.get("appointments") or [])
            return f"→ {count} appointment" + ("" if count == 1 else "s")
        if name == "get_doctor_schedule":
            return _schedule_summary(args, result)
    return f"→ {status}"


def build_tool_event(name: str, args: dict[str, Any] | str | None, result_json: str, ms: float) -> dict[str, Any]:
    """The `tool` UI event for one tool call that took `ms` milliseconds."""
    args_dict = _parse_args(args)
    result = _parse_result(result_json)
    status = _status(result)
    return {
        "event": "tool",
        "name": name,
        "args": args_dict,
        "status": status,
        "summary": _summary(name, args_dict, result, status),
        "ms": round(ms),
        "focus": _focus(name, args_dict, result),
        "changed": _CHANGES.get(name) == status,
    }
