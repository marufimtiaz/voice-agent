import json
from datetime import datetime, date, time
from typing import Dict, Any
from sqlmodel import select
from sqlalchemy.exc import IntegrityError
from voice_agent.core.database import get_session
from voice_agent.core.models import Doctor, Appointment, DoctorSchedule, DoctorException
from voice_agent.core.logger import get_logger

logger = get_logger("Tools")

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
            "description": "Book an appointment for a patient. returns success or failure.",
            "parameters": {
                "type": "object",
                "properties": {
                    "doctor_name": {"type": "string"},
                    "date_time": {"type": "string", "description": "ISO 8601 date time"},
                    "patient_name": {"type": "string", "description": "Full name of the patient"}
                },
                "required": ["doctor_name", "date_time", "patient_name"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "list_doctors",
            "description": "List all doctors available in the clinic.",
            "parameters": {
                "type": "object",
                "properties": {},
                "required": []
            }
        }
    }
]

# 2. PYTHON IMPLEMENTATION
class AppointmentToolkit:
    
    @staticmethod
    async def check_availability(doctor_name: str, date_time: str) -> str:
        """Read-only check for slots."""
        logger.info(f"Checking availability: {doctor_name} @ {date_time}")
        try:
            try:
                requested_dt = datetime.fromisoformat(date_time)
            except ValueError:
                return json.dumps({"status": "error", "message": "Invalid date_time format."})

            requested_date = requested_dt.date()
            requested_time = requested_dt.time()
            requested_day = requested_dt.weekday()

            async for session in get_session():
                # 1. Find Doctor
                # SQLModel uses session.exec for 2.0 style execution, but standard SQLAlchemy use session.execute
                # Since AsyncSession is from sqlalchemy.ext.asyncio, we use .execute() and .scalars()
                statement = select(Doctor).where(Doctor.name == doctor_name)
                result = await session.execute(statement)
                doctor = result.scalars().first()
                
                if not doctor:
                    return json.dumps({"status": "error", "message": "Doctor not found."})

                # 2. Exceptions (Day Off / Overrides)
                ex_stmt = select(DoctorException).where(
                    DoctorException.doctor_id == doctor.id,
                    DoctorException.date == requested_date
                )
                ex_result = await session.execute(ex_stmt)
                exception = ex_result.scalars().first()

                if exception:
                    if exception.is_unavailable:
                        return json.dumps({"status": "busy", "message": "Doctor is unavailable on this date."})
                    if exception.start_time and exception.end_time:
                        if not (exception.start_time <= requested_time < exception.end_time):
                            return json.dumps({"status": "busy", "message": "Outside custom availability hours."})

                # 3. Recurring Schedule (Day of Week)
                sched_stmt = select(DoctorSchedule).where(
                    DoctorSchedule.doctor_id == doctor.id,
                    DoctorSchedule.day_of_week == requested_day
                )
                sched_result = await session.execute(sched_stmt)
                schedule = sched_result.scalars().first()

                if not schedule:
                    return json.dumps({"status": "busy", "message": "Doctor is not scheduled on this day."})

                if not (schedule.start_time <= requested_time < schedule.end_time):
                    return json.dumps({"status": "busy", "message": "Outside working hours."})

                # 4. Check if booked
                # Note: This is an exact match check. Real production logic would check ranges.
                stmt = select(Appointment).where(
                    Appointment.doctor_id == doctor.id, 
                    Appointment.start_time == requested_dt,
                    Appointment.status == "scheduled"
                )
                existing = await session.execute(stmt)
                
                if existing.scalars().first():
                    return json.dumps({"status": "busy", "message": "Slot already taken."})
                else:
                    return json.dumps({"status": "available", "message": "Slot is open."})
            
            # Use of generator requires handling the implicit fall-through if loop never runs (unlikely but type-safe)
            return json.dumps({"status": "error", "message": "Database session failed."})

        except Exception as e:
            logger.error(f"DB Error: {e}")
            return json.dumps({"status": "error", "message": "System error checking schedule."})

    @staticmethod
    async def book_appointment(doctor_name: str, date_time: str, patient_name: str) -> str:
        """Atomic booking with commit."""
        logger.info(f"Booking: {patient_name} with {doctor_name}")
        try:
            try:
                requested_dt = datetime.fromisoformat(date_time)
            except ValueError:
                return json.dumps({"status": "error", "message": "Invalid date_time format."})

            async for session in get_session():
                # 1. Find Doctor
                statement = select(Doctor).where(Doctor.name == doctor_name)
                result = await session.execute(statement)
                doctor = result.scalars().first()
                
                if not doctor:
                    return json.dumps({"error": "Doctor not found"})

                # 2. Attempt Booking
                if not doctor.id: # Concurrency/State check
                     return json.dumps({"error": "Doctor ID Invalid"})

                new_appt = Appointment(
                    doctor_id=doctor.id,
                    patient_name=patient_name,
                    start_time=requested_dt,
                    status="scheduled"
                )
                session.add(new_appt)
                
                try:
                    await session.commit()
                    # Refresh to get ID if needed, but return simple JSON
                    return json.dumps({"status": "confirmed", "id": new_appt.id})
                except IntegrityError:
                    await session.rollback()
                    return json.dumps({"status": "failed", "reason": "Double Booking Detected! Slot was just taken."})
            
            return json.dumps({"status": "error", "message": "Database connection lost."})

        except Exception as e:
            return json.dumps({"status": "error", "message": str(e)})

    @staticmethod
    async def list_doctors() -> str:
        """List all doctors."""
        logger.info("Listing all doctors")
        try:
            async for session in get_session():
                statement = select(Doctor)
                result = await session.execute(statement)
                doctors = result.scalars().all()
                
                doctor_list = [{"name": d.name, "specialization": d.specialization} for d in doctors]
                return json.dumps({"status": "success", "doctors": doctor_list})
            return json.dumps({"status": "error", "message": "Database session failed."})
        except Exception as e:
            logger.error(f"DB Error: {e}")
            return json.dumps({"status": "error", "message": "System error listing doctors."})

    @staticmethod
    async def execute_tool(tool_name: str, args: Dict[str, Any]) -> str:
        if tool_name == "check_availability":
            d_name = args.get("doctor_name")
            d_time = args.get("date_time")
            
            if not isinstance(d_name, str) or not isinstance(d_time, str):
                return json.dumps({"error": "Invalid arguments for check_availability"})
                
            return await AppointmentToolkit.check_availability(d_name, d_time)

        elif tool_name == "book_appointment":
            d_name = args.get("doctor_name")
            d_time = args.get("date_time")
            p_name = args.get("patient_name")

            if not isinstance(d_name, str) or not isinstance(d_time, str) or not isinstance(p_name, str):
                return json.dumps({"error": "Invalid arguments for book_appointment"})

            return await AppointmentToolkit.book_appointment(d_name, d_time, p_name)
            
        elif tool_name == "list_doctors":
            return await AppointmentToolkit.list_doctors()
            
        return json.dumps({"error": "Unknown tool"})
