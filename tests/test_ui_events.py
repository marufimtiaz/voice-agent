"""The server -> browser UI event channel: one ordered stream of JSON events."""
import asyncio

from voice_agent.core.queue_manager import queues


async def test_ui_events_are_forwarded_in_order(call):
    queues.emit({"event": "stt", "text": "hello"})
    queues.emit({"event": "timing", "stage": "stt", "ms": 212})
    await asyncio.sleep(0.05)
    assert [m for _, m in call.events if m["event"] != "media"] == [
        {"event": "stt", "text": "hello"}, {"event": "timing", "stage": "stt", "ms": 212}]


async def test_interrupt_sends_clear_then_interrupt_with_ms(call):
    await queues.interrupt(ms=270)
    kinds = [m for _, m in call.events]
    assert kinds[-2:] == [{"event": "clear"}, {"event": "interrupt", "ms": 270}]


async def test_interrupt_without_ms_reports_null(call):
    await queues.interrupt()
    assert [m for _, m in call.events][-1] == {"event": "interrupt", "ms": None}
