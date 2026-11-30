import difflib
import json
import re
from datetime import datetime, date, time, timedelta
from typing import Dict, Any, Optional, Union, List, Sequence, Tuple
from sqlmodel import select
from sqlalchemy.exc import IntegrityError
from voice_agent.core.database import get_session
from voice_agent.core.models import Doctor, Appointment, DoctorSchedule, DoctorException
from voice_agent.core.logger import get_logger

logger = get_logger("Tools")

_SPECIALTY_SUFFIXES = ("ists", "ist", "ians", "ian", "ies", "y", "s")


def _specialty_stem(value: str) -> str:
    """Reduce a specialty to a stem so 'cardiology' matches 'Cardiologist'."""
    word = value.strip().lower()
    for suffix in _SPECIALTY_SUFFIXES:
        if word.endswith(suffix) and len(word) - len(suffix) >= 4:
            return word[: -len(suffix)]
    return word


def _specialty_matches(requested: str, actual: str) -> bool:
    req, act = _specialty_stem(requested), _specialty_stem(actual)
    return len(req) >= 3 and (act.startswith(req) or req.startswith(act))


SLOT_MINUTES = 15
SLOT = timedelta(minutes=SLOT_MINUTES)

# Same reply whether the time, name or phone was wrong, so callers can't probe bookings.
_NOT_FOUND_FOR_CALLER = "No appointment was found at that time for that name and phone number."

# Says what to send instead, so the model can retry with a real date.
_INVALID_DATE = "Invalid date format. Use an ISO date, YYYY-MM-DD."


def _normalize_phone(value: Optional[str]) -> Optional[str]:
    """Digits of a phone number, or None if it doesn't look like one."""
    digits = re.sub(r"\D", "", value or "")
    return digits if 7 <= len(digits) <= 15 else None


def _phone_parts(digits: str) -> Tuple[str, bool]:
    """(number without its dialling prefix, written as a national number?).

    "0044 7700 900123" -> ("447700900123", False): "00" is the international
    prefix, so a country code follows. "07700 900123" -> ("7700900123", True):
    a single leading 0 is the trunk prefix of a national number.
    """
    if digits.startswith("00"):
        return digits[2:], False
    if digits.startswith("0"):
        return digits[1:], True
    return digits, False


def _same_phone(stored: Optional[str], given: str) -> bool:
    """Do two normalised phone numbers name the same line?

    Callers say one number several ways: with or without the country code
    ("+1 555 123 4567" / "555-123-4567"), with the trunk 0 ("07700 900123" /
    "+44 7700 900123") or with "00" for "+". Those match. Otherwise every
    digit must agree: the shorter number has to be the whole of the longer
    one after a 1-3 digit country code, and long enough to be a full national
    number (10 digits, or 9 when it was said with a trunk 0, as in France).
    So a digit too many, too few or different never matches, and neither do
    the same digits under two different country codes.
    """
    if not stored:
        return False  # bookings from before phone numbers were required
    a, b = _phone_parts(stored), _phone_parts(given)
    if a[0] == b[0]:
        return True
    (short, short_national), (long, long_national) = sorted((a, b), key=lambda p: len(p[0]))
    if long_national:
        return False  # a number with a trunk 0 has no country code in front
    return (
        len(short) >= (9 if short_national else 10)
        and 1 <= len(long) - len(short) <= 3
        and long.endswith(short)
    )


def _phone_arg(args: Dict[str, Any]) -> str:
    """The patient_phone tool argument as a string ("" if missing or not text);
    the tools themselves reply with a clear error when it's unusable."""
    value = args.get("patient_phone")
    return value if isinstance(value, str) else ""


def _same_person(name_a: str, name_b: str) -> bool:
    """Compare patient names ignoring case and extra spaces."""
    return " ".join(name_a.split()).casefold() == " ".join(name_b.split()).casefold()


_DOCTOR_TITLES = {"dr", "doctor", "doc"}


def _name_tokens(name: str) -> List[str]:
    """Lowercase name words without titles or punctuation: 'Dr. Smith' -> ['smith']."""
    words = re.findall(r"[a-z]+", name.lower())
    return [w for w in words if w not in _DOCTOR_TITLES]


def _match_doctor_name(requested: Optional[str], doctors: Sequence[Doctor]) -> Optional[Doctor]:
    """Return the single doctor a spoken name refers to, or None if no unique match.

    Tries, in order: same name ignoring title and punctuation; every spoken word
    appears in the doctor's name (e.g. surname only); a close spelling of one
    word (speech-to-text misspellings). A tier is used only if it has one match.
    """
    req = _name_tokens(requested or "")
    if not req:
        return None
    named = [(d, _name_tokens(d.name)) for d in doctors]

    tiers = [
        [d for d, toks in named if toks == req],
        [d for d, toks in named if toks and all(w in toks for w in req)],
        [
            d for d, toks in named
            if any(difflib.get_close_matches(w, toks, n=1, cutoff=0.8) for w in req)
        ],
    ]
    for matches in tiers:
        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            return None  # ambiguous: don't guess between doctors
    return None

# 1. TOOL DEFINITIONS (JSON Schema)
APPOINTMENT_TOOLS_SCHEMA = [
    {
        "type": "function",
        "function": {
            "name": "check_availability",
            "description": "Check if a doctor is available for a specified date and time.",
            "parameters": {
                "type": "object",
                "properties": {
                    "doctor_name": {"type": "string", "description": "Name of the doctor (e.g., 'Dr. Smith')"},
                    "date_time": {"type": "string", "description": "ISO 8601 date time (e.g., '2024-01-20T10:00:00')"}
                },
                "required": ["doctor_name", "date_time"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "book_appointment",
            "description": "Book a 15-minute appointment for a patient. Appointments start on the quarter hour (:00, :15, :30, :45). Requires the patient's full name and phone number. Returns success or failure.",
            "parameters": {
                "type": "object",
                "properties": {
                    "doctor_name": {"type": "string"},
                    "date_time": {"type": "string", "description": "ISO 8601 date time on a quarter hour"},
                    "patient_name": {"type": "string", "description": "Full name of the patient"},
                    "patient_phone": {"type": "string", "description": "Patient's phone number, as given by the caller"}
                },
                "required": ["doctor_name", "date_time", "patient_name", "patient_phone"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "list_doctors",
            "description": "List all doctors available in the clinic. Optionally filter by specialization.",
            "parameters": {
                "type": "object",
                "properties": {
                    "specialization": {"type": "string", "description": "Filter doctors by specialization"}
                },
                "required": []
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "get_doctor_schedule",
            "description": "Get a doctor's weekly schedule and any exceptions for a specific date.",
            "parameters": {
                "type": "object",
                "properties": {
                    "doctor_name": {"type": "string"},
                    "date": {"type": "string", "description": "Optional ISO date (YYYY-MM-DD) to include exceptions"}
                },
                "required": ["doctor_name"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "list_appointments",
            "description": "List the booked appointment times for a doctor on a given date (no patient details). Optional status filter.",
            "parameters": {
                "type": "object",
                "properties": {
                    "doctor_name": {"type": "string"},
                    "date": {"type": "string", "description": "ISO date (YYYY-MM-DD)"},
                    "status": {"type": "string", "description": "scheduled, cancelled, or completed"}
                },
                "required": ["doctor_name", "date"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "list_available_doctors",
            "description": "List doctors available on a given date (defaults to today). Optionally filter by specialization.",
            "parameters": {
                "type": "object",
                "properties": {
                    "date": {"type": "string", "description": "ISO date (YYYY-MM-DD), defaults to today"},
                    "specialization": {"type": "string", "description": "Optional specialization filter"}
                },
                "required": []
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "cancel_appointment",
            "description": "Cancel an appointment. Requires the doctor, time, and the patient's full name and the phone number used when booking.",
            "parameters": {
                "type": "object",
                "properties": {
                    "doctor_name": {"type": "string"},
                    "date_time": {"type": "string", "description": "ISO 8601 date time"},
                    "patient_name": {"type": "string", "description": "Full name of the patient"},
                    "patient_phone": {"type": "string", "description": "Patient's phone number, as given by the caller"}
                },
                "required": ["doctor_name", "date_time", "patient_name", "patient_phone"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "find_my_appointments",
            "description": "List the caller's own upcoming appointments (doctor and time). Requires the patient's full name and the phone number used when booking.",
            "parameters": {
                "type": "object",
                "properties": {
                    "patient_name": {"type": "string", "description": "Full name of the patient"},
                    "patient_phone": {"type": "string", "description": "Patient's phone number, as given by the caller"}
                },
                "required": ["patient_name", "patient_phone"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "reschedule_appointment",
            "description": "Reschedule an existing appointment to a new quarter-hour time. Requires the patient's full name and the phone number used when booking.",
            "parameters": {
                "type": "object",
                "properties": {
                    "doctor_name": {"type": "string"},
                    "old_date_time": {"type": "string", "description": "Existing ISO 8601 date time"},
                    "new_date_time": {"type": "string", "description": "New ISO 8601 date time on a quarter hour"},
                    "patient_name": {"type": "string", "description": "Full name of the patient"},
                    "patient_phone": {"type": "string", "description": "Patient's phone number, as given by the caller"}
                },
                "required": ["doctor_name", "old_date_time", "new_date_time", "patient_name", "patient_phone"]
            }
        }
    }
]

# 2. PYTHON IMPLEMENTATION
class AppointmentToolkit:
    @staticmethod
    def _parse_datetime(value: str) -> Optional[datetime]:
        """Parse an ISO datetime as clinic (server-local) wall time, which is how
        appointments and schedules are stored.

        A zone suffix ("...Z", "+02:00") is dropped, not converted. The model
        only ever sees the local time with no zone, and the caller speaks in
        clinic time, so a suffix is a formatting habit: "10:00Z" means the
        10:00 the caller asked for and the agent will read back. Converting it
        would book a different hour from the one confirmed.
        """
        try:
            parsed = datetime.fromisoformat(value)
        except ValueError:
            return None
        return parsed.replace(tzinfo=None)

    @staticmethod
    def _parse_date(value: str) -> Optional[date]:
        try:
            return date.fromisoformat(value)
        except ValueError:
            return None

    @staticmethod
    def _date_for_availability(date_str: Optional[str]) -> Optional[date]:
        """The asked-for date, today if none was given, or None if it can't be
        read (answering for today instead would give the wrong day's roster)."""
        if not date_str:
            return datetime.now().date()
        return AppointmentToolkit._parse_date(date_str)

    @staticmethod
    def _working_hours(schedule_rows: List[DoctorSchedule], exceptions: List[DoctorException], target_date: date) -> Optional[Tuple[time, time]]:
        """The doctor's (start, end) hours on a date, or None if not working.

        This is the single rule for every tool. An exception for the date wins:
        a day off removes the day, custom hours replace (or add) the day, and an
        exception with neither leaves the weekly schedule in force.
        """
        for ex in exceptions:
            if ex.date == target_date:
                if ex.is_unavailable:
                    return None
                if ex.start_time and ex.end_time:
                    return ex.start_time, ex.end_time

        dow = target_date.weekday()
        for s in schedule_rows:
            if s.day_of_week == dow:
                return s.start_time, s.end_time
        return None

    @staticmethod
    def _availability_for_date(schedule_rows: List[DoctorSchedule], exceptions: List[DoctorException], target_date: date) -> Optional[Dict[str, str]]:
        """Return availability window for the date, or None if unavailable."""
        hours = AppointmentToolkit._working_hours(schedule_rows, exceptions, target_date)
        if hours is None:
            return None
        return {"start_time": hours[0].isoformat(), "end_time": hours[1].isoformat()}

    @staticmethod
    async def _find_doctor(session, doctor_name: str) -> Optional[Doctor]:
        """Resolve a spoken doctor name ("smith", "Doctor Smith", "Dr Smyth") to one doctor."""
        result = await session.execute(select(Doctor))
        doctors = result.scalars().all()
        doctor = _match_doctor_name(doctor_name, doctors)
        if doctor is None:
            logger.info(f"No unique doctor match for {doctor_name!r}")
        return doctor

    @staticmethod
    async def _is_available(
        session, doctor: Doctor, requested_dt: datetime, ignore_appointment_id: Optional[int] = None
    ) -> Dict[str, Any]:
        """Can a SLOT_MINUTES appointment start at requested_dt with this doctor?

        ignore_appointment_id lets a reschedule move an appointment onto a slot
        that overlaps its own current time.
        """
        if requested_dt <= datetime.now():
            return {"status": "busy", "message": "That time has already passed."}

        if requested_dt.minute % SLOT_MINUTES or requested_dt.second or requested_dt.microsecond:
            return {
                "status": "invalid_time",
                "message": f"Appointments start every {SLOT_MINUTES} minutes, "
                           "for example 10:00, 10:15, 10:30 or 10:45.",
            }

        requested_date = requested_dt.date()
        ex_result = await session.execute(select(DoctorException).where(
            DoctorException.doctor_id == doctor.id,
            DoctorException.date == requested_date,
        ))
        exceptions = ex_result.scalars().all()
        sched_result = await session.execute(select(DoctorSchedule).where(
            DoctorSchedule.doctor_id == doctor.id,
            DoctorSchedule.day_of_week == requested_dt.weekday(),
        ))
        schedules = sched_result.scalars().all()

        hours = AppointmentToolkit._working_hours(schedules, exceptions, requested_date)
        if hours is None:
            if any(ex.is_unavailable for ex in exceptions):
                return {"status": "busy", "message": "Doctor is unavailable on this date."}
            return {"status": "busy", "message": "Doctor is not scheduled on this day."}

        day_start = datetime.combine(requested_date, hours[0])
        day_end = datetime.combine(requested_date, hours[1])
        if not (day_start <= requested_dt and requested_dt + SLOT <= day_end):
            return {"status": "busy", "message": "Outside working hours."}

        # Any scheduled appointment starting within one slot length either side overlaps.
        overlap_stmt = select(Appointment).where(
            Appointment.doctor_id == doctor.id,
            Appointment.status == "scheduled",
            Appointment.start_time > requested_dt - SLOT,
            Appointment.start_time < requested_dt + SLOT,
        )
        if ignore_appointment_id is not None:
            overlap_stmt = overlap_stmt.where(Appointment.id != ignore_appointment_id)
        if (await session.execute(overlap_stmt)).scalars().first():
            return {"status": "busy", "message": "Slot already taken."}

        return {"status": "available", "message": "Slot is open."}

    @staticmethod
    async def _find_patient_appointment(
        session, doctor: Doctor, start: datetime, patient_name: str, phone: str
    ) -> Optional[Appointment]:
        """The scheduled appointment at this time whose name and phone both match.

        Bookings made before phone numbers were required have no phone and
        never match, so they can't be changed over the phone.
        """
        result = await session.execute(select(Appointment).where(
            Appointment.doctor_id == doctor.id,
            Appointment.start_time == start,
            Appointment.status == "scheduled",
        ))
        for appointment in result.scalars().all():
            if _same_phone(appointment.patient_phone, phone) and _same_person(appointment.patient_name, patient_name):
                return appointment
        return None
    
    @staticmethod
    async def check_availability(doctor_name: str, date_time: str) -> str:
        """Read-only check for slots."""
        logger.info(f"Checking availability: {doctor_name} @ {date_time}")
        try:
            requested_dt = AppointmentToolkit._parse_datetime(date_time)
            if requested_dt is None:
                return json.dumps({"status": "error", "message": "Invalid date_time format."})

            async for session in get_session():
                doctor = await AppointmentToolkit._find_doctor(session, doctor_name)
                
                if not doctor:
                    return json.dumps({"status": "error", "message": "Doctor not found."})

                availability = await AppointmentToolkit._is_available(session, doctor, requested_dt)
                # Canonical name, so the agent doesn't repeat a misheard spelling.
                return json.dumps({"doctor": doctor.name, **availability})
            
            # Use of generator requires handling the implicit fall-through if loop never runs (unlikely but type-safe)
            return json.dumps({"status": "error", "message": "Database session failed."})

        except Exception as e:
            logger.error(f"DB Error: {e}")
            return json.dumps({"status": "error", "message": "System error checking schedule."})

    @staticmethod
    async def book_appointment(doctor_name: str, date_time: str, patient_name: str, patient_phone: str) -> str:
        """Atomic booking with commit."""
        logger.info(f"Booking: {patient_name} with {doctor_name}")
        try:
            requested_dt = AppointmentToolkit._parse_datetime(date_time)
            if requested_dt is None:
                return json.dumps({"status": "error", "message": "Invalid date_time format."})
            phone = _normalize_phone(patient_phone)
            if phone is None:
                return json.dumps({"status": "error", "message": "A valid phone number is required to book."})
            if not patient_name.strip():
                return json.dumps({"status": "error", "message": "The patient's full name is required to book."})

            async for session in get_session():
                # 1. Find Doctor
                doctor = await AppointmentToolkit._find_doctor(session, doctor_name)
                
                if not doctor:
                    return json.dumps({"error": "Doctor not found"})

                # 2. Attempt Booking
                if not doctor.id: # Concurrency/State check
                     return json.dumps({"error": "Doctor ID Invalid"})

                availability = await AppointmentToolkit._is_available(session, doctor, requested_dt)
                if availability.get("status") != "available":
                    return json.dumps({"status": "failed", "doctor": doctor.name, "reason": availability.get("message")})

                new_appt = Appointment(
                    doctor_id=doctor.id,
                    patient_name=" ".join(patient_name.split()),
                    patient_phone=phone,
                    start_time=requested_dt,
                    status="scheduled"
                )
                session.add(new_appt)
                
                try:
                    await session.commit()
                    # The stored time goes back too, so the agent reads back exactly what was booked.
                    return json.dumps({
                        "status": "confirmed",
                        "id": new_appt.id,
                        "doctor": doctor.name,
                        "start_time": requested_dt.isoformat(),
                    })
                except IntegrityError:
                    await session.rollback()
                    return json.dumps({"status": "failed", "doctor": doctor.name, "reason": "Double Booking Detected! Slot was just taken."})
            
            return json.dumps({"status": "error", "message": "Database connection lost."})

        except Exception as e:
            logger.error(f"DB Error in book_appointment: {e}", exc_info=True)
            return json.dumps({"status": "error", "message": "System error booking the appointment."})

    @staticmethod
    async def list_doctors() -> str:
        """List all doctors."""
        logger.info("Listing all doctors")
        try:
            logger.debug("Getting database session...")
            async for session in get_session():
                logger.debug("Database session obtained")
                statement = select(Doctor)
                logger.debug("Executing query...")
                result = await session.execute(statement)
                doctors = result.scalars().all()
                
                logger.debug(f"Found {len(doctors)} doctors in database")
                doctor_list = [{"name": d.name, "specialization": d.specialization} for d in doctors]
                return json.dumps({"status": "success", "doctors": doctor_list})
            logger.warning("Database session loop ended without returning")
            return json.dumps({"status": "error", "message": "Database session failed."})
        except Exception as e:
            logger.error(f"DB Error in list_doctors: {e}", exc_info=True)
            return json.dumps({"status": "error", "message": "System error listing doctors."})

    @staticmethod
    async def get_doctor_schedule(doctor_name: str, date_str: Optional[str]) -> str:
        logger.info(f"Schedule lookup: {doctor_name}")
        target_date = AppointmentToolkit._parse_date(date_str) if date_str else None
        if date_str and target_date is None:
            return json.dumps({"status": "error", "message": _INVALID_DATE})
        try:
            async for session in get_session():
                doctor = await AppointmentToolkit._find_doctor(session, doctor_name)
                if not doctor:
                    return json.dumps({"status": "error", "message": "Doctor not found."})

                sched_stmt = select(DoctorSchedule).where(DoctorSchedule.doctor_id == doctor.id)
                sched_result = await session.execute(sched_stmt)
                schedules = sched_result.scalars().all()

                schedule_payload = [
                    {
                        "day_of_week": s.day_of_week,
                        "start_time": s.start_time.isoformat(),
                        "end_time": s.end_time.isoformat(),
                    }
                    for s in schedules
                ]

                exceptions_payload: List[Dict[str, Any]] = []
                if target_date:
                    ex_stmt = select(DoctorException).where(
                        DoctorException.doctor_id == doctor.id,
                        DoctorException.date == target_date
                    )
                    ex_result = await session.execute(ex_stmt)
                    exception = ex_result.scalars().first()
                    if exception:
                        exceptions_payload.append({
                            "date": exception.date.isoformat(),
                            "is_unavailable": exception.is_unavailable,
                            "start_time": exception.start_time.isoformat() if exception.start_time else None,
                            "end_time": exception.end_time.isoformat() if exception.end_time else None,
                        })

                return json.dumps({
                    "status": "success",
                    "doctor": doctor.name,
                    "specialization": doctor.specialization,
                    "schedule": schedule_payload,
                    "exceptions": exceptions_payload,
                })

            return json.dumps({"status": "error", "message": "Database session failed."})
        except Exception as e:
            logger.error(f"DB Error: {e}")
            return json.dumps({"status": "error", "message": "System error retrieving schedule."})

    @staticmethod
    async def list_available_doctors(date: Optional[str] = None, specialization: Optional[str] = None) -> str:
        target_date = AppointmentToolkit._date_for_availability(date)
        if target_date is None:
            return json.dumps({"status": "error", "message": _INVALID_DATE})
        logger.info(f"Listing available doctors for {target_date.isoformat()} specialization={specialization or 'any'}")
        try:
            async for session in get_session():
                result = await session.execute(select(Doctor))
                all_doctors = result.scalars().all()
                doctors = [
                    d for d in all_doctors
                    if not specialization or _specialty_matches(specialization, d.specialization)
                ]
                if specialization and not doctors:
                    return json.dumps({
                        "status": "success",
                        "date": target_date.isoformat(),
                        "available": [],
                        "unavailable": [],
                        "message": f"No doctors match the specialization '{specialization}'.",
                        "known_specializations": sorted({d.specialization for d in all_doctors}),
                    })

                available: List[Dict[str, Any]] = []
                unavailable: List[Dict[str, Any]] = []

                for doctor in doctors:
                    sched_stmt = select(DoctorSchedule).where(DoctorSchedule.doctor_id == doctor.id)
                    sched_result = await session.execute(sched_stmt)
                    schedules = sched_result.scalars().all()

                    ex_stmt = select(DoctorException).where(
                        DoctorException.doctor_id == doctor.id,
                        DoctorException.date == target_date
                    )
                    ex_result = await session.execute(ex_stmt)
                    exceptions = ex_result.scalars().all()

                    window = AppointmentToolkit._availability_for_date(schedules, exceptions, target_date)
                    payload = {
                        "name": doctor.name,
                        "specialization": doctor.specialization,
                    }
                    if window:
                        payload.update(window)
                        available.append(payload)
                    else:
                        unavailable.append(payload)

                return json.dumps({
                    "status": "success",
                    "date": target_date.isoformat(),
                    "available": available,
                    "unavailable": unavailable,
                })

            return json.dumps({"status": "error", "message": "Database session failed."})
        except Exception as e:
            logger.error(f"DB Error in list_available_doctors: {e}", exc_info=True)
            return json.dumps({"status": "error", "message": "System error listing available doctors."})

    @staticmethod
    async def list_appointments(doctor_name: str, date_str: str, status: Optional[str]) -> str:
        logger.info(f"Listing appointments: {doctor_name} on {date_str}")
        target_date = AppointmentToolkit._parse_date(date_str)
        if target_date is None:
            return json.dumps({"status": "error", "message": _INVALID_DATE})
        try:
            async for session in get_session():
                doctor = await AppointmentToolkit._find_doctor(session, doctor_name)
                if not doctor:
                    return json.dumps({"status": "error", "message": "Doctor not found."})

                stmt = select(Appointment).where(
                    Appointment.doctor_id == doctor.id,
                    Appointment.start_time >= datetime.combine(target_date, time.min),
                    Appointment.start_time <= datetime.combine(target_date, time.max),
                )
                if status:
                    stmt = stmt.where(Appointment.status == status)

                result = await session.execute(stmt)
                appointments = result.scalars().all()

                # Booked times only: any caller can ask, so no patient details.
                payload = [
                    {"start_time": a.start_time.isoformat(), "status": a.status}
                    for a in sorted(appointments, key=lambda a: a.start_time)
                ]

                return json.dumps({
                    "status": "success",
                    "doctor": doctor.name,
                    "date": target_date.isoformat(),
                    "appointments": payload,
                })
            return json.dumps({"status": "error", "message": "Database session failed."})
        except Exception as e:
            logger.error(f"DB Error: {e}")
            return json.dumps({"status": "error", "message": "System error listing appointments."})

    @staticmethod
    async def cancel_appointment(doctor_name: str, date_time: str, patient_name: str, patient_phone: str) -> str:
        logger.info(f"Cancel appointment: {doctor_name} @ {date_time}")
        requested_dt = AppointmentToolkit._parse_datetime(date_time)
        if requested_dt is None:
            return json.dumps({"status": "error", "message": "Invalid date_time format."})
        phone = _normalize_phone(patient_phone)
        if phone is None:
            return json.dumps({"status": "error", "message": "The phone number used for the booking is required."})
        try:
            async for session in get_session():
                doctor = await AppointmentToolkit._find_doctor(session, doctor_name)
                if not doctor:
                    return json.dumps({"status": "error", "message": "Doctor not found."})

                appointment = await AppointmentToolkit._find_patient_appointment(
                    session, doctor, requested_dt, patient_name, phone
                )
                if not appointment:
                    return json.dumps({"status": "error", "message": _NOT_FOUND_FOR_CALLER})

                appointment.status = "cancelled"
                await session.commit()
                return json.dumps({"status": "cancelled", "id": appointment.id, "doctor": doctor.name})
            return json.dumps({"status": "error", "message": "Database session failed."})
        except Exception as e:
            logger.error(f"DB Error: {e}")
            return json.dumps({"status": "error", "message": "System error cancelling appointment."})

    @staticmethod
    async def reschedule_appointment(
        doctor_name: str, old_date_time: str, new_date_time: str, patient_name: str, patient_phone: str
    ) -> str:
        logger.info(f"Reschedule appointment: {doctor_name} {old_date_time} -> {new_date_time}")
        old_dt = AppointmentToolkit._parse_datetime(old_date_time)
        new_dt = AppointmentToolkit._parse_datetime(new_date_time)
        if old_dt is None or new_dt is None:
            return json.dumps({"status": "error", "message": "Invalid date_time format."})
        phone = _normalize_phone(patient_phone)
        if phone is None:
            return json.dumps({"status": "error", "message": "The phone number used for the booking is required."})
        try:
            async for session in get_session():
                doctor = await AppointmentToolkit._find_doctor(session, doctor_name)
                if not doctor:
                    return json.dumps({"status": "error", "message": "Doctor not found."})

                appointment = await AppointmentToolkit._find_patient_appointment(
                    session, doctor, old_dt, patient_name, phone
                )
                if not appointment:
                    return json.dumps({"status": "error", "message": _NOT_FOUND_FOR_CALLER})

                availability = await AppointmentToolkit._is_available(
                    session, doctor, new_dt, ignore_appointment_id=appointment.id
                )
                if availability.get("status") != "available":
                    return json.dumps({"status": "failed", "doctor": doctor.name, "reason": availability.get("message")})

                appointment.start_time = new_dt
                try:
                    await session.commit()
                except IntegrityError:
                    await session.rollback()
                    return json.dumps({"status": "failed", "doctor": doctor.name, "reason": "That slot was just taken."})
                return json.dumps({"status": "rescheduled", "id": appointment.id, "doctor": doctor.name, "new_time": new_dt.isoformat()})
            return json.dumps({"status": "error", "message": "Database session failed."})
        except Exception as e:
            logger.error(f"DB Error: {e}")
            return json.dumps({"status": "error", "message": "System error rescheduling appointment."})

    @staticmethod
    async def find_my_appointments(patient_name: str, patient_phone: str) -> str:
        """The caller's upcoming scheduled appointments, matched on name and phone.

        A wrong name or phone just gives an empty list, the same as having no
        bookings, so callers can't probe for other people's appointments.
        """
        logger.info("Finding a caller's appointments")
        phone = _normalize_phone(patient_phone)
        if phone is None:
            return json.dumps({"status": "error", "message": "The phone number used for the booking is required."})
        if not patient_name.strip():
            return json.dumps({"status": "error", "message": "The patient's full name is required."})
        try:
            async for session in get_session():
                result = await session.execute(
                    select(Appointment, Doctor)
                    .join(Doctor, Appointment.doctor_id == Doctor.id)  # type: ignore[arg-type]
                    .where(
                        Appointment.status == "scheduled",
                        Appointment.start_time >= datetime.now(),
                    )
                    .order_by(Appointment.start_time)  # type: ignore[arg-type]
                )
                payload = [
                    {"doctor": doctor.name, "start_time": appointment.start_time.isoformat()}
                    for appointment, doctor in result.all()
                    # Phone formats vary ("+1 555..." / "555..."), so match in Python.
                    if _same_phone(appointment.patient_phone, phone)
                    and _same_person(appointment.patient_name, patient_name)
                ]
                return json.dumps({"status": "success", "appointments": payload})
            return json.dumps({"status": "error", "message": "Database session failed."})
        except Exception as e:
            logger.error(f"DB Error: {e}")
            return json.dumps({"status": "error", "message": "System error finding appointments."})

    @staticmethod
    async def list_doctors_by_specialization(specialization: Optional[str]) -> str:
        logger.info("Listing all doctors")
        try:
            async for session in get_session():
                result = await session.execute(select(Doctor))
                all_doctors = result.scalars().all()
                doctors = [
                    d for d in all_doctors
                    if not specialization or _specialty_matches(specialization, d.specialization)
                ]

                doctor_list = [{"name": d.name, "specialization": d.specialization} for d in doctors]
                if not doctor_list:
                    if not all_doctors:
                        message = "No doctors are configured in the system."
                    else:
                        message = f"No doctors match the specialization '{specialization}'."
                    return json.dumps({
                        "status": "success",
                        "doctors": [],
                        "message": message,
                        "known_specializations": sorted({d.specialization for d in all_doctors}),
                    })
                return json.dumps({"status": "success", "doctors": doctor_list})
            return json.dumps({"status": "error", "message": "Database session failed."})
        except Exception as e:
            logger.error(f"DB Error: {e}")
            return json.dumps({"status": "error", "message": "System error listing doctors."})

    @staticmethod
    async def execute_tool(tool_name: str, args: Union[Dict[str, Any], str, None]) -> str:
        if isinstance(args, str):
            if not args.strip():
                args_dict = {}
            else:
                try:
                    args_dict = json.loads(args)
                except json.JSONDecodeError:
                    return json.dumps({"error": "Invalid tool arguments"})
        elif isinstance(args, dict):
            args_dict = args
        else:
            return json.dumps({"error": "Invalid tool arguments"})
        # Valid JSON that isn't an object ("null", "[]") has no arguments to read.
        if not isinstance(args_dict, dict):
            return json.dumps({"error": "Invalid tool arguments"})

        if tool_name == "check_availability":
            d_name = args_dict.get("doctor_name")
            d_time = args_dict.get("date_time")
            
            if not isinstance(d_name, str) or not isinstance(d_time, str):
                return json.dumps({"error": "Invalid arguments for check_availability"})
                
            return await AppointmentToolkit.check_availability(d_name, d_time)

        elif tool_name == "book_appointment":
            d_name = args_dict.get("doctor_name")
            d_time = args_dict.get("date_time")
            p_name = args_dict.get("patient_name")

            if not isinstance(d_name, str) or not isinstance(d_time, str) or not isinstance(p_name, str):
                return json.dumps({"error": "Invalid arguments for book_appointment"})

            return await AppointmentToolkit.book_appointment(d_name, d_time, p_name, _phone_arg(args_dict))
            
        elif tool_name == "list_doctors":
            specialization = args_dict.get("specialization")
            if specialization is not None and not isinstance(specialization, str):
                return json.dumps({"error": "Invalid arguments for list_doctors"})
            if specialization:
                return await AppointmentToolkit.list_doctors_by_specialization(specialization)
            else:
                return await AppointmentToolkit.list_doctors()

        elif tool_name == "list_available_doctors":
            date_str = args_dict.get("date")
            specialization = args_dict.get("specialization")
            if date_str is not None and not isinstance(date_str, str):
                return json.dumps({"error": "Invalid arguments for list_available_doctors"})
            if specialization is not None and not isinstance(specialization, str):
                return json.dumps({"error": "Invalid arguments for list_available_doctors"})
            return await AppointmentToolkit.list_available_doctors(date=date_str, specialization=specialization)

        elif tool_name == "get_doctor_schedule":
            d_name = args_dict.get("doctor_name")
            date_str = args_dict.get("date")
            if not isinstance(d_name, str):
                return json.dumps({"error": "Invalid arguments for get_doctor_schedule"})
            if date_str is not None and not isinstance(date_str, str):
                return json.dumps({"error": "Invalid arguments for get_doctor_schedule"})
            return await AppointmentToolkit.get_doctor_schedule(d_name, date_str)

        elif tool_name == "list_appointments":
            d_name = args_dict.get("doctor_name")
            date_str = args_dict.get("date")
            status = args_dict.get("status")
            if not isinstance(d_name, str) or not isinstance(date_str, str):
                return json.dumps({"error": "Invalid arguments for list_appointments"})
            if status is not None and not isinstance(status, str):
                return json.dumps({"error": "Invalid arguments for list_appointments"})
            return await AppointmentToolkit.list_appointments(d_name, date_str, status)

        elif tool_name == "cancel_appointment":
            d_name = args_dict.get("doctor_name")
            d_time = args_dict.get("date_time")
            p_name = args_dict.get("patient_name")
            if not isinstance(d_name, str) or not isinstance(d_time, str) or not isinstance(p_name, str):
                return json.dumps({"error": "Invalid arguments for cancel_appointment"})
            return await AppointmentToolkit.cancel_appointment(d_name, d_time, p_name, _phone_arg(args_dict))

        elif tool_name == "find_my_appointments":
            p_name = args_dict.get("patient_name")
            if not isinstance(p_name, str):
                return json.dumps({"error": "Invalid arguments for find_my_appointments"})
            return await AppointmentToolkit.find_my_appointments(p_name, _phone_arg(args_dict))

        elif tool_name == "reschedule_appointment":
            d_name = args_dict.get("doctor_name")
            old_time = args_dict.get("old_date_time")
            new_time = args_dict.get("new_date_time")
            p_name = args_dict.get("patient_name")
            if not isinstance(d_name, str) or not isinstance(old_time, str) or not isinstance(new_time, str) or not isinstance(p_name, str):
                return json.dumps({"error": "Invalid arguments for reschedule_appointment"})
            return await AppointmentToolkit.reschedule_appointment(
                d_name, old_time, new_time, p_name, _phone_arg(args_dict)
            )
            
        return json.dumps({"error": "Unknown tool"})
