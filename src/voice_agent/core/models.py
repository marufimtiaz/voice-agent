from datetime import datetime, date as dt_date, time as dt_time
from typing import Optional, List
from sqlmodel import SQLModel, Field, Relationship, UniqueConstraint
from sqlalchemy import Index, CheckConstraint

class Doctor(SQLModel, table=True):
    id: Optional[int] = Field(default=None, primary_key=True)
    name: str = Field(index=True, unique=True, max_length=128)
    specialization: str = Field(max_length=128)
    
    appointments: List["Appointment"] = Relationship(back_populates="doctor")
    schedules: List["DoctorSchedule"] = Relationship(back_populates="doctor")
    exceptions: List["DoctorException"] = Relationship(back_populates="doctor")

class Appointment(SQLModel, table=True):
    __table_args__ = (
        UniqueConstraint("doctor_id", "start_time", name="uq_doctor_start_time"),
        Index("ix_appt_doctor_time_status", "doctor_id", "start_time", "status"),
        CheckConstraint(
            "status IN ('scheduled', 'cancelled', 'completed')",
            name="ck_appointment_status"
        ),
    )
    
    id: Optional[int] = Field(default=None, primary_key=True)
    doctor_id: int = Field(foreign_key="doctor.id", index=True)
    patient_name: str = Field(max_length=128)
    start_time: datetime = Field(index=True)
    status: str = Field(default="scheduled", max_length=16)
    
    doctor: Doctor = Relationship(back_populates="appointments")


class DoctorSchedule(SQLModel, table=True):
    __table_args__ = (
        Index("ix_schedule_doctor_day", "doctor_id", "day_of_week"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    doctor_id: int = Field(foreign_key="doctor.id", index=True)
    day_of_week: int = Field(ge=0, le=6, index=True)  # 0=Mon ... 6=Sun
    start_time: dt_time
    end_time: dt_time

    doctor: Doctor = Relationship(back_populates="schedules")


class DoctorException(SQLModel, table=True):
    __table_args__ = (
        Index("ix_exception_doctor_date", "doctor_id", "date"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    doctor_id: int = Field(foreign_key="doctor.id", index=True)
    date: dt_date = Field(index=True)
    is_unavailable: bool = Field(default=True)
    start_time: Optional[dt_time] = None
    end_time: Optional[dt_time] = None

    doctor: Doctor = Relationship(back_populates="exceptions")
