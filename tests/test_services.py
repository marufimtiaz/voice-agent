import asyncio
import json
from datetime import datetime, timedelta

from voice_agent.services.llm_base import BaseLLMService


def fallback(tool, result, args=None):
    llm = BaseLLMService("LLM-Test", asyncio.Queue(), asyncio.Queue())
    return llm._fallback_response_from_tool(tool, json.dumps(result), args or {})


def test_find_my_appointments_fallback_reads_out_the_bookings():
    tomorrow = (datetime.now() + timedelta(days=1)).replace(hour=14, minute=30, second=0, microsecond=0)
    result = {"status": "success", "appointments": [{"doctor": "Dr. Smith", "start_time": tomorrow.isoformat()}]}

    assert fallback("find_my_appointments", result) == "You have an appointment with Dr. Smith tomorrow at 2:30 PM."


def test_find_my_appointments_fallback_when_nothing_matches():
    spoken = fallback("find_my_appointments", {"status": "success", "appointments": []})

    assert "couldn't find any upcoming appointments" in spoken
