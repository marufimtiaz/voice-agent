"""The cloud LLM turn: whose history it writes to, what it keeps when the caller cut
in, and what the caller hears when OpenRouter or a tool fails.

OpenRouter is replaced by FakeOpenRouter, which plays scripted streams and, like
the real API, rejects a history with a tool call that has no tool reply."""
import asyncio
import json
import logging
from types import SimpleNamespace

import httpx
import openai
import pytest

from voice_agent.config import settings
from voice_agent.core.queue_manager import queues
from voice_agent.services.cloud.llm import CloudLLMService
from voice_agent.services.llm_base import HOLDING_LINE
from voice_agent.services.tools import AppointmentToolkit

ANN = {"doctor_name": "Dr. Smith", "date_time": "2030-01-07T10:00:00",
       "patient_name": "Ann Lee", "patient_phone": "555-010-2000"}
CONFIRMED = json.dumps({"status": "confirmed", "id": 1, "doctor": "Dr. Smith"})


# --- A fake OpenRouter --------------------------------------------------------

def text(content):
    return SimpleNamespace(choices=[SimpleNamespace(
        finish_reason=None, delta=SimpleNamespace(content=content, tool_calls=None))])


def tool_call(name, args, call_id="call_1", index=0):
    arguments = args if isinstance(args, str) else json.dumps(args)
    tc = SimpleNamespace(index=index, id=call_id,
                         function=SimpleNamespace(name=name, arguments=arguments))
    return SimpleNamespace(choices=[SimpleNamespace(
        finish_reason=None, delta=SimpleNamespace(content=None, tool_calls=[tc]))])


def stream_error():
    return SimpleNamespace(choices=[SimpleNamespace(
        finish_reason="error", delta=SimpleNamespace(content=None, tool_calls=None))])


def interrupt():
    """A step item: the caller talks over the agent at this point in the stream."""
    return "interrupt"


def wait_for(event):
    """A step item: the stream stalls until `event` is set."""
    return event


def rate_limited():
    response = httpx.Response(429, request=httpx.Request("POST", "https://openrouter.ai/api/v1/chat/completions"))
    return openai.RateLimitError("Rate limit exceeded", response=response, body=None)


def check_history(messages):
    """What the real API checks: every assistant tool call is answered by a tool message."""
    pending = set()
    for m in messages:
        if pending and m.get("role") != "tool":
            raise openai.BadRequestError(
                "assistant message with 'tool_calls' must be followed by tool messages",
                response=httpx.Response(400, request=httpx.Request("POST", "https://openrouter.ai")),
                body=None)
        if m.get("role") == "tool":
            pending.discard(m.get("tool_call_id"))
        for tc in m.get("tool_calls") or []:
            pending.add(tc["id"])
    assert not pending, "history ends with an unanswered tool call"


class FakeOpenRouter:
    """Plays one scripted step per request: a list of chunks and actions, or an exception."""

    def __init__(self, steps):
        self.steps = list(steps)
        self.requests = []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

    async def create(self, **kwargs):
        messages = [dict(m) for m in kwargs["messages"]]
        self.requests.append(messages)
        check_history(messages)
        step = self.steps.pop(0)
        if isinstance(step, Exception):
            raise step
        return self._play(step)

    async def _play(self, step):
        for item in step:
            if item == "interrupt":
                await queues.interrupt()
            elif isinstance(item, asyncio.Event):
                await item.wait()
            else:
                yield item


@pytest.fixture
def make_llm(monkeypatch):
    monkeypatch.setattr(settings, "OPENROUTER_API_KEY", "test-key")

    def make(*steps):
        llm = CloudLLMService(asyncio.Queue(), asyncio.Queue())
        llm.client = FakeOpenRouter(steps)
        return llm
    return make


@pytest.fixture
def tools(monkeypatch):
    """Tools that answer without a database; records each call."""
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


# --- Conversation memory belongs to one call ----------------------------------

@pytest.mark.parametrize("reply", [
    [tool_call("book_appointment", ANN)],
    [text("So that's Ann Lee, 555-010-2000, with Dr. Smith. Shall I book it?")],
])
async def test_turn_from_an_ended_call_adds_nothing_to_the_next_callers_history(make_llm, tools, reply):
    tools.results["book_appointment"] = CONFIRMED
    hung_up = asyncio.Event()
    llm = make_llm([wait_for(hung_up), *reply], [text("All booked.")])
    caller_a = asyncio.create_task(turn(llm, "Book me with Dr. Smith, Ann Lee, 555-010-2000"))
    await asyncio.sleep(0.01)  # caller A's turn is waiting on the model

    # Caller B connects: memory is reset first; the call id is bumped a moment later.
    llm.reset_state()
    hung_up.set()
    await asyncio.wait_for(caller_a, 2)
    queues.generation += 1
    queues.call_id += 1

    assert [m["role"] for m in llm.messages] == ["system"]
    assert "Ann Lee" not in json.dumps(llm.messages)
    assert spoken(llm) == []


async def test_turn_that_ends_after_the_call_id_changes_adds_nothing(make_llm, tools):
    hung_up = asyncio.Event()
    llm = make_llm([wait_for(hung_up), tool_call("book_appointment", ANN)])
    caller_a = asyncio.create_task(turn(llm, "Book me"))
    await asyncio.sleep(0.01)

    llm.reset_state()
    queues.generation += 1
    queues.call_id += 1
    hung_up.set()
    await asyncio.wait_for(caller_a, 2)

    assert [m["role"] for m in llm.messages] == ["system"]


# --- What the caller never heard isn't remembered as said ----------------------

async def test_interrupted_answer_is_not_kept_as_said(make_llm, tools):
    tools.results["check_availability"] = json.dumps({"status": "available", "message": "Slot is open."})
    llm = make_llm(
        [tool_call("check_availability", {"doctor_name": "Dr. Smith", "date_time": "2030-01-07T15:00:00"})],
        [text("Yes, Dr. Smith is free at 3."), interrupt()],  # caller talks over the holding line
    )

    await turn(llm, "Is Dr. Smith free tomorrow at 3?")

    assert spoken(llm) == [HOLDING_LINE]
    assert "free at 3" not in json.dumps(llm.messages)
    # The lookup itself stays, with its result, so the history is still valid.
    assert [m["role"] for m in llm.messages] == ["system", "user", "assistant", "tool"]
    assert llm.messages[2]["tool_calls"][0]["function"]["name"] == "check_availability"
    assert llm.messages[3]["content"] == tools.results["check_availability"]


async def test_interrupted_text_beside_a_tool_call_is_dropped_but_the_call_kept(make_llm, tools):
    llm = make_llm([text("Sure, one moment."), tool_call("list_doctors", {}), interrupt()])

    await turn(llm, "Who works there?")

    assert spoken(llm) == []
    assistant = llm.messages[2]
    assert assistant["content"] == "" and assistant["tool_calls"][0]["function"]["name"] == "list_doctors"
    assert llm.messages[3]["role"] == "tool"


async def test_reply_that_was_spoken_is_kept(make_llm, tools):
    llm = make_llm([text("We open at eight.")])

    await turn(llm, "When do you open?")

    assert spoken(llm) == ["We open at eight."]
    assert llm.messages[-1] == {"role": "assistant", "content": "We open at eight."}


# --- OpenRouter failing ---------------------------------------------------------

async def test_openrouter_error_gets_a_spoken_apology(make_llm, tools):
    llm = make_llm(rate_limited())

    await turn(llm, "When do you open?")

    said = spoken(llm)
    assert len(said) == 1 and said[0].startswith("Sorry")
    assert llm.messages[-1] == {"role": "assistant", "content": said[0]}


async def test_stream_that_ends_in_an_error_gets_an_apology_not_half_a_reply(make_llm, tools):
    llm = make_llm([text("Dr. Smith is in on"), stream_error()])

    await turn(llm, "Is Dr. Smith in?")

    said = spoken(llm)
    assert len(said) == 1 and said[0].startswith("Sorry")
    assert "Dr. Smith is in on" not in json.dumps(llm.messages)


async def test_failure_after_a_booking_still_tells_the_caller_it_is_booked(make_llm, tools):
    tools.results["book_appointment"] = CONFIRMED
    llm = make_llm([tool_call("book_appointment", ANN)], rate_limited())

    await turn(llm, "Yes, book it.")

    assert spoken(llm) == [HOLDING_LINE, "Your appointment is confirmed."]
    assert llm.messages[-1] == {"role": "assistant", "content": "Your appointment is confirmed."}


async def test_next_turn_works_after_a_failure(make_llm, tools):
    llm = make_llm(rate_limited(), [text("We open at eight.")])

    await turn(llm, "When do you open?")
    spoken(llm)
    await turn(llm, "When do you open?")

    assert spoken(llm) == ["We open at eight."]


def test_openrouter_requests_time_out_quickly_and_retry_at_most_once(monkeypatch):
    monkeypatch.setattr(settings, "OPENROUTER_API_KEY", "test-key")
    llm = CloudLLMService(asyncio.Queue(), asyncio.Queue())

    timeout = llm.client.timeout
    assert isinstance(timeout, httpx.Timeout)
    assert timeout.connect is not None and timeout.connect <= 10
    assert timeout.read is not None and timeout.read <= 30
    assert llm.client.max_retries <= 1


# --- Tools failing ----------------------------------------------------------------

async def test_tool_that_raises_still_gets_a_tool_reply(make_llm, tools):
    tools.results["list_doctors"] = AttributeError("'NoneType' object has no attribute 'get'")
    llm = make_llm(
        [tool_call("list_doctors", "null")],
        [text("Sorry, I couldn't look that up.")],
        [text("We open at eight.")],
    )

    await turn(llm, "Who works there?")
    await turn(llm, "When do you open?")

    # FakeOpenRouter rejects a request whose tool call has no reply, as the real API does.
    assert len(llm.client.requests) == 3
    assert spoken(llm)[-1] == "We open at eight."
    reply = next(m for m in llm.messages if m.get("role") == "tool")
    assert reply["tool_call_id"] == "call_1" and "error" in json.loads(reply["content"])


# --- An empty reply ------------------------------------------------------------------

async def test_empty_reply_does_not_repeat_an_earlier_turns_tool_result(make_llm, tools):
    llm = make_llm([text("")])
    llm.messages += [
        {"role": "user", "content": "Book me in."},
        {"role": "assistant", "content": "", "tool_calls": [
            {"id": "call_0", "type": "function",
             "function": {"name": "book_appointment", "arguments": json.dumps(ANN)}}]},
        {"role": "tool", "tool_call_id": "call_0", "content": CONFIRMED},
        {"role": "assistant", "content": "You're booked."},
    ]

    await turn(llm, "What are your opening hours?")

    said = spoken(llm)
    assert said != ["Your appointment is confirmed."]
    assert said == ["Sorry, could you say that again?"]


async def test_empty_reply_reports_this_turns_tool_result(make_llm, tools):
    tools.results["book_appointment"] = CONFIRMED
    llm = make_llm([tool_call("book_appointment", ANN)], [text("")])

    await turn(llm, "Yes, book it.")

    assert spoken(llm) == [HOLDING_LINE, "Your appointment is confirmed."]
    assert llm.messages[-1] == {"role": "assistant", "content": "Your appointment is confirmed."}


@pytest.mark.parametrize("next_step", [rate_limited(), [text("")]], ids=["failure", "empty reply"])
async def test_failed_lookup_is_not_reported_as_an_empty_one(make_llm, tools, next_step):
    tools.results["list_doctors"] = json.dumps({"status": "error", "message": "Database session failed."})
    llm = make_llm([tool_call("list_doctors", {})], next_step)

    await turn(llm, "Who works there?")

    said = spoken(llm)
    assert "I don't see any doctors available right now." not in said
    assert said == [HOLDING_LINE, "Database session failed."]
    assert llm.messages[-1] == {"role": "assistant", "content": "Database session failed."}


# --- Logs ------------------------------------------------------------------------------

async def test_caller_names_and_phones_stay_out_of_the_llm_logs(make_llm, tools, caplog):
    caplog.set_level(logging.DEBUG)
    tools.results["book_appointment"] = CONFIRMED
    llm = make_llm(
        [tool_call("book_appointment", ANN)],
        [text("You're booked, Ann Lee, 555-010-2000.")],
        [text('{"patient_name": "Ann Lee", "patient_phone": "555-010-2000"}')],
    )

    await turn(llm, "Yes, book it.")
    await turn(llm, "And again?")

    logged = "\n".join(r.getMessage() for r in caplog.records if r.name.startswith("LLM"))
    assert "book_appointment" in logged  # the tool name is still logged
    assert "Ann Lee" not in logged and "555-010-2000" not in logged
