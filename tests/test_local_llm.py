"""The local (Ollama) LLM turn.

The real ollama.AsyncClient is used, with an httpx mock transport standing in for
the Ollama server, so requests go through the client's own message checks."""
import asyncio
import json
from types import SimpleNamespace

import httpx
import ollama
import pytest

from voice_agent.config import settings
from voice_agent.core.queue_manager import queues
from voice_agent.services.llm_base import HOLDING_LINE
from voice_agent.services.local.llm import LocalLLMService
from voice_agent.services.tools import AppointmentToolkit

OLLAMA_URL = "http://ollama.test:4321"
ANN = {"doctor_name": "Dr. Smith", "date_time": "2030-01-07T10:00:00",
       "patient_name": "Ann Lee", "patient_phone": "555-010-2000"}


def text(content):
    return {"message": {"role": "assistant", "content": content}, "done": False}


def tool_calls(*calls):
    """One chunk carrying finished tool calls, as Ollama streams them: no ids."""
    return {"message": {"role": "assistant", "content": "",
                        "tool_calls": [{"function": {"name": n, "arguments": a}} for n, a in calls]},
            "done": False}


DONE = {"message": {"role": "assistant", "content": ""}, "done": True}


class FakeOllama:
    """An Ollama server: plays one scripted step (chunks, or asyncio.Events to stall on,
    or "interrupt") per /api/chat request."""

    def __init__(self, steps):
        self.steps = list(steps)
        self.requests = []

    async def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        step = self.steps.pop(0)
        return httpx.Response(200, content=self._play(step))

    async def _play(self, step):
        for item in [*step, DONE]:
            if item == "interrupt":
                await queues.interrupt()
            elif isinstance(item, asyncio.Event):
                await item.wait()
            else:
                await asyncio.sleep(0)
                yield (json.dumps(item) + "\n").encode()


def no_network(*args, **kwargs):
    raise AssertionError("the module-level ollama client talks to a real server")


@pytest.fixture
def make_llm(monkeypatch):
    monkeypatch.setattr(settings, "OLLAMA_URL", OLLAMA_URL)
    real_client = ollama.AsyncClient

    def make(*steps):
        server = FakeOllama(steps)
        monkeypatch.setattr(ollama, "AsyncClient", lambda host=None, **kw: real_client(
            host, transport=httpx.MockTransport(server.handle), **kw))
        monkeypatch.setattr(ollama, "chat", no_network)
        llm = LocalLLMService(asyncio.Queue(), asyncio.Queue())
        llm.server = server
        return llm
    return make


@pytest.fixture
def tools(monkeypatch):
    calls = []
    results = {}

    async def execute_tool(name, args):
        calls.append((name, args))
        result = results.get(name, json.dumps({"status": "success"}))
        if isinstance(result, Exception):
            raise result
        return result

    monkeypatch.setattr(AppointmentToolkit, "execute_tool", staticmethod(execute_tool))
    return SimpleNamespace(calls=calls, results=results)


def spoken(llm):
    said = []
    while not llm.output_queue.empty():
        said.append(llm.output_queue.get_nowait())
    return said


async def turn(llm, words):
    llm._append_user_message(words)
    await llm._reasoning_loop()


async def test_requests_go_to_the_configured_ollama_url(make_llm, tools):
    llm = make_llm([text("We open at eight.")])

    await turn(llm, "When do you open?")

    assert str(llm.server.requests[0].url) == f"{OLLAMA_URL}/api/chat"
    assert spoken(llm) == ["We open at eight."]


async def test_event_loop_keeps_running_while_the_model_generates(make_llm, tools):
    generating = asyncio.Event()
    finish = asyncio.Event()

    llm = make_llm([text("We open "), finish, text("at eight.")])
    original = llm.server._play

    async def play(step):
        async for chunk in original(step):
            yield chunk
            generating.set()
    llm.server._play = play

    reply = asyncio.create_task(turn(llm, "When do you open?"))
    await asyncio.wait_for(generating.wait(), 2)
    # Other work (audio, the websocket) still runs while the reply is being generated.
    await asyncio.sleep(0.01)
    assert not reply.done()
    finish.set()
    await asyncio.wait_for(reply, 2)

    assert spoken(llm) == ["We open at eight."]


async def test_tool_call_without_arguments_keeps_later_requests_valid(make_llm, tools):
    llm = make_llm(
        [tool_calls(("list_doctors", {}))],
        [text("We have Dr. Smith.")],
        [text("We open at eight.")],
    )

    await turn(llm, "Who works there?")
    await turn(llm, "When do you open?")

    assert spoken(llm) == [HOLDING_LINE, "We have Dr. Smith.", "We open at eight."]
    call = next(m for m in llm.messages if m.get("tool_calls"))
    assert call["tool_calls"][0]["function"]["arguments"] == {}


async def test_model_answers_from_the_tool_result(make_llm, tools):
    result = json.dumps({"status": "available", "message": "Slot is open."})
    tools.results["check_availability"] = result
    llm = make_llm(
        [tool_calls(("check_availability", {"doctor_name": "Dr. Smith", "date_time": "2030-01-07T10:00:00"}))],
        [text("Yes, Dr. Smith is free at 10. Can I have your name and phone number?")],
    )

    await turn(llm, "Is Dr. Smith free tomorrow at 10?")

    assert spoken(llm) == [HOLDING_LINE, "Yes, Dr. Smith is free at 10. Can I have your name and phone number?"]
    tool_reply = next(m for m in llm.messages if m["role"] == "tool")
    assert tool_reply["content"] == result  # the data, not a canned sentence


async def test_parallel_tool_calls_each_run_with_their_own_arguments(make_llm, tools):
    smith = {"doctor_name": "Dr. Smith", "date_time": "2030-01-07T10:00:00"}
    jones = {"doctor_name": "Dr. Jones", "date_time": "2030-01-07T10:00:00"}
    llm = make_llm(
        [tool_calls(("check_availability", smith)), tool_calls(("check_availability", jones))],
        [text("Both are free.")],
    )

    await turn(llm, "Is Dr Smith or Dr Jones free tomorrow at 10?")

    assert tools.calls == [("check_availability", smith), ("check_availability", jones)]
    replies = [m for m in llm.messages if m["role"] == "tool"]
    call_ids = [tc["id"] for tc in llm.messages[2]["tool_calls"]]
    assert len(replies) == 2 and len(set(call_ids)) == 2
    assert [r["tool_call_id"] for r in replies] == call_ids


async def test_turn_from_an_ended_call_adds_nothing_to_the_next_callers_history(make_llm, tools):
    hung_up = asyncio.Event()
    llm = make_llm([hung_up, tool_calls(("book_appointment", ANN))])
    caller_a = asyncio.create_task(turn(llm, "Book me with Dr. Smith, Ann Lee, 555-010-2000"))
    await asyncio.sleep(0.05)

    llm.reset_state()
    hung_up.set()
    await asyncio.wait_for(caller_a, 2)

    assert [m["role"] for m in llm.messages] == ["system"]
    assert spoken(llm) == []


async def test_interrupted_answer_is_not_kept_as_said(make_llm, tools):
    llm = make_llm([text("We open at eight."), "interrupt"])

    await turn(llm, "When do you open?")

    assert spoken(llm) == []
    assert [m["role"] for m in llm.messages] == ["system", "user"]


async def test_tool_that_raises_still_gets_a_tool_reply(make_llm, tools):
    tools.results["list_doctors"] = RuntimeError("database is locked")
    llm = make_llm([tool_calls(("list_doctors", {}))], [text("Sorry, I couldn't look that up.")])

    await turn(llm, "Who works there?")

    assert [m["role"] for m in llm.messages] == ["system", "user", "assistant", "tool", "assistant"]
    assert "error" in json.loads(llm.messages[3]["content"])
