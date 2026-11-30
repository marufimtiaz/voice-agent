import asyncio
import json
import time
from datetime import date, datetime, timedelta
from typing import List, Dict, Any, Optional, Tuple, Callable, Awaitable
from voice_agent.services.base import BaseService
from voice_agent.core.queue_manager import queues
from voice_agent.services.tool_events import build_tool_event
from voice_agent.services.tools import AppointmentToolkit

# Said before the first lookup of a turn; it doesn't count as the answer.
HOLDING_LINE = "Let me check that for you."

# Said when the model returns nothing to say and no lookup ran this turn.
EMPTY_REPLY_LINE = "Sorry, could you say that again?"

# Said when the model can't be reached (an error, a rate limit, a timeout).
FAILURE_LINE = "Sorry, I'm having trouble with the system right now. Could you say that again?"

# Given to the model as the result of a tool that raised, so its call still gets a reply.
TOOL_FAILED_RESULT = json.dumps({"error": "The lookup failed."})

# Tool arguments that identify the caller; the logs get a placeholder instead.
PRIVATE_ARGS = {"patient_name", "patient_phone"}


def args_for_log(args: dict[str, Any] | str | None) -> str:
    """Tool arguments as they may appear in the logs: the caller's name and phone blanked out."""
    if isinstance(args, str):
        try:
            args = json.loads(args) if args.strip() else {}
        except ValueError:
            return "<unparseable arguments>"
    if not isinstance(args, dict):
        return "<invalid arguments>"
    return str({k: "<redacted>" if k in PRIVATE_ARGS else v for k, v in args.items()})


class BaseLLMService(BaseService):
    def __init__(
        self, 
        name: str, 
        input_queue: asyncio.Queue, 
        output_queue: asyncio.Queue,
        ui_callback: Optional[Callable[[str], Awaitable[None]]] = None
    ):
        super().__init__(name=name)
        self.input_queue = input_queue
        self.output_queue = output_queue
        self.ui_callback = ui_callback
        self.messages: List[Dict[str, Any]] = []
        self._system_prompt_template: str = ""

    def set_system_prompt(self, prompt: str) -> None:
        """Set and refresh the system prompt with current context."""
        self._system_prompt_template = prompt
        self._refresh_system_prompt()

    def _refresh_system_prompt(self) -> None:
        """Regenerate the system message with current date and time."""
        system_msg = self._build_system_message()
        if not self.messages:
            self.messages = [system_msg]
        else:
            self.messages[0] = system_msg

    def _build_system_message(self) -> Dict[str, str]:
        """Construct the system message with context."""
        now_str = datetime.now().strftime("%A, %B %d, %Y at %I:%M %p")
        content = (
            f"{self._system_prompt_template}\n\n"
            f"Current Date and Time: {now_str}"
        )
        return {"role": "system", "content": content}

    def reset_state(self) -> None:
        """Clear conversation history and update time context.

        The new call gets a new list rather than the old one emptied: a turn still
        running from the last call keeps its own list (see _remember) and can never
        write into this one."""
        self.messages = [self._build_system_message()]
        self.logger.debug("Memory Reset.")

    async def process(self) -> None:
        """Main processing loop for handling input and generating responses."""
        while self.is_running:
            text = await self.input_queue.get()
            self._append_user_message(text)
            await self._reasoning_loop()
            self.input_queue.task_done()

    def _append_user_message(self, text: str) -> None:
        """Append a user message to the conversation history."""
        self.messages.append({"role": "user", "content": text})

    MAX_TOOL_STEPS = 5

    async def _reasoning_loop(self) -> None:
        """Let the model call tools for up to MAX_TOOL_STEPS steps, then make it answer.

        If every step asked for more tools, one last step runs with tools disabled
        so the caller always hears a reply instead of silence.
        """
        self._acked_this_turn = False
        self._turn_generation = queues.generation
        self._turn_call = queues.call_id
        # The history this turn belongs to, and where this turn's part of it starts
        # (just after the caller's words).
        self._turn_history = self.messages
        self._turn_start = len(self.messages)
        self._turn_started = time.monotonic()
        self._answer_timed = False
        queues.emit({"event": "turn", "phase": "thinking"})
        try:
            await self._reason()
        finally:
            # Always, even for an abandoned or failed turn, so the page never stays
            # "thinking" -- unless the call itself has ended: then it isn't this page.
            self._emit_for_this_call({"event": "turn", "phase": "done"})

    async def _reason(self) -> None:
        """The body of one caller turn; see _reasoning_loop."""
        for _ in range(self.MAX_TOOL_STEPS):
            should_continue = await self._generate_step()
            if self._turn_interrupted():
                # The caller has moved on; their new words get a fresh turn.
                self.logger.info("Caller interrupted; abandoning this reply.")
                return
            if not should_continue:
                return
        self.logger.warning(f"Tool step limit ({self.MAX_TOOL_STEPS}) reached; forcing a spoken answer.")
        # Temporary nudge: with tools disabled, some models write the tool call as text.
        nudge = {
            "role": "user",
            "content": "(System: no more lookups are possible. Answer the caller now in plain "
                       "spoken sentences using only the information above.)",
        }
        self._remember(nudge)
        try:
            await self._generate_step(allow_tools=False)
        finally:
            # In place, so the list stays the one this turn's call owns.
            self._turn_history[:] = [m for m in self._turn_history if m is not nudge]
        if self._turn_interrupted():
            return
        last = self.messages[-1]
        if last.get("role") != "assistant" or not self._is_speakable(str(last.get("content") or "")):
            await self._send_response("Sorry, I couldn't finish that. Could you say it again?")

    async def _ack_once(self) -> None:
        """Say a short holding line before the first tool lookup of a caller turn."""
        if not getattr(self, "_acked_this_turn", False):
            self._acked_this_turn = True
            await self._send_response(HOLDING_LINE)

    @staticmethod
    def _is_speakable(text: str) -> bool:
        """False for empty text or raw JSON (e.g. a tool call the model wrote as text)."""
        stripped = text.strip()
        if not stripped:
            return False
        if stripped[0] in "{[":
            try:
                json.loads(stripped)
                return False
            except ValueError:
                return not stripped.endswith(("}", "]"))
        return True

    async def _generate_step(self, allow_tools: bool = True) -> bool:
        """
        Implementation-specific generation logic.
        Must return True if loop should continue (tool call), False otherwise.
        With allow_tools=False the model must answer in text; any tool calls it
        still emits are ignored.
        """
        raise NotImplementedError

    async def _flush_buffer(self, text: str) -> None:
        """Clean text and send to output queue if appropriate."""
        clean_text = self._clean_text(text)
        if not self._is_speakable(clean_text):
            # Only the length: this is usually a tool call written as text, arguments and all.
            self.logger.warning(f"Not speaking non-speech output ({len(clean_text)} chars)")
            return
        if self._is_valid_output(clean_text):
            # Only the length: replies read back the caller's name and phone number.
            self.logger.debug(f"Speaking {len(clean_text)} chars")
            await self._send_response(clean_text)

    def _call_ended(self) -> bool:
        """True once a new call has started since this turn began.

        reset_state gives the new call a new history list a moment before call_id
        is bumped, so either change means this turn's call is over."""
        return (queues.call_id != getattr(self, "_turn_call", queues.call_id)
                or self.messages is not getattr(self, "_turn_history", self.messages))

    def _turn_interrupted(self) -> bool:
        """True once the caller has talked over the reply being generated, or hung up."""
        return (queues.generation != getattr(self, "_turn_generation", queues.generation)
                or self._call_ended())

    def _remember(self, message: Dict[str, Any]) -> None:
        """Add a message to this call's history. A turn from a call that has ended adds
        nothing: the next caller must not get this caller's details or replies."""
        if self._call_ended():
            self.logger.debug(f"Not remembering a {message.get('role')} message from a call that has ended.")
            return
        self.messages.append(message)

    async def _finish_step(self, content: str, tool_calls: List[Dict[str, Any]], allow_tools: bool) -> bool:
        """Store one model step in history and run the tools it asked for.

        The services call this once the step's text has been streamed and spoken.
        Returns True if the model should be asked again (tools ran), else False."""
        if tool_calls and not allow_tools:
            self.logger.warning(f"Ignoring {len(tool_calls)} tool call(s) on the final answer step.")
            tool_calls = []
        if self._turn_interrupted():
            # The caller talked over this text, so it was never (fully) heard; keeping
            # it would make the model think it had been said. Tool calls stay: they
            # still run, and their results must follow them in the history.
            if not tool_calls:
                return False
            heard = ""
        else:
            heard = content
        message: Dict[str, Any] = {"role": "assistant", "content": heard}

        if not tool_calls:
            if content.strip():
                self._remember(message)
            else:
                await self._answer_empty_reply(message)
            return False

        message["tool_calls"] = tool_calls
        self.logger.info(f"LLM Tool Calls: {len(tool_calls)}")
        if not content.strip():
            await self._ack_once()
        replies = []
        for tool in tool_calls:
            name = tool["function"]["name"]
            args = tool["function"]["arguments"]
            self.logger.info(f"Tool Call: {name} {args_for_log(args)}")
            replies.append(self._tool_reply(tool, await self._run_tool(name, args)))
        # Only now, all together: the history never holds a tool call without its reply.
        self._remember(message)
        for reply in replies:
            self._remember(reply)
        return True

    def _tool_reply(self, tool: Dict[str, Any], result_json: str) -> Dict[str, Any]:
        """The history message carrying one tool call's result."""
        return {"role": "tool", "tool_call_id": tool.get("id", ""), "content": result_json}

    def _tool_result_for_caller(self) -> Optional[str]:
        """This turn's last tool result as a spoken sentence, if a tool ran this turn."""
        tool_context = self._get_last_tool_context()
        if not tool_context:
            return None
        return self._fallback_response_from_tool(*tool_context)

    async def _answer_empty_reply(self, message: Dict[str, Any]) -> None:
        """The model said nothing and asked for nothing (it happens, e.g. when its output
        budget went on reasoning). Say what this turn's lookup found, or ask again."""
        text = self._tool_result_for_caller() or EMPTY_REPLY_LINE
        message["content"] = text
        self._remember(message)
        await self._send_response(text)

    async def _apologise(self) -> None:
        """The model call failed: don't leave the caller in silence. If a tool already ran
        this turn (a booking may have been made), say what it found instead."""
        if self._turn_interrupted():
            return
        text = self._tool_result_for_caller() or FAILURE_LINE
        self._remember({"role": "assistant", "content": text})
        await self._send_response(text)

    async def _send_response(self, text: str) -> None:
        """Send response to both TTS and UI queues, unless the caller interrupted it."""
        if self._turn_interrupted():
            self.logger.debug(f"Not speaking interrupted reply ({len(text)} chars)")
            return
        await self.output_queue.put(text)
        if text != HOLDING_LINE and not getattr(self, "_answer_timed", True):
            self._answer_timed = True
            ms = round((time.monotonic() - self._turn_started) * 1000)
            queues.emit({"event": "timing", "stage": "llm", "ms": ms})
        if self.ui_callback:
            await self.ui_callback(text)

    async def _run_tool(self, name: str, args: dict[str, Any] | str | None) -> str:
        """Run a tool and tell the browser about it; returns the tool's JSON result.

        The event goes out even if the caller has interrupted this turn: a booking
        may already have been made, and the schedule must show it. It does not go
        out if the call has ended: the next caller must not see this one's details.

        It never raises: a tool that fails gives an error result, so the model's tool
        call still gets its reply (an unanswered one makes every later request fail)."""
        started = time.monotonic()
        try:
            result_json = await AppointmentToolkit.execute_tool(name, args)
        except Exception as e:
            self.logger.error(f"Tool {name} failed: {type(e).__name__}")
            result_json = TOOL_FAILED_RESULT
        ms = (time.monotonic() - started) * 1000
        self._emit_for_this_call(build_tool_event(name, args, result_json, ms))
        return result_json

    def _emit_for_this_call(self, event: dict[str, Any]) -> None:
        """Emit a UI event only if the call this turn started in is still the current one."""
        if queues.call_id == getattr(self, "_turn_call", queues.call_id):
            queues.emit(event)
        else:
            self.logger.debug(f"Dropping {event.get('event')} event from a call that has ended.")

    def _clean_text(self, text: str) -> str:
        """Remove unwanted characters from text."""
        return text.strip().replace("*", "")

    def _is_valid_output(self, text: str) -> bool:
        """Check if the text is suitable for output."""
        return len(text) > 1

    async def _handle_streaming_token(self, token: str, buffer: str) -> str:
        """
        Smart chunking logic for streaming tokens.
        Returns the updated buffer (empty if flushed).
        """
        buffer += token

        # if self._is_strong_pause(token):
        #     await self._flush_buffer(buffer)
        #     return ""

        # if self._is_fast_ack(buffer):
        #     await self._flush_buffer(buffer + ".")
        #     return ""

        # if self._is_mid_sentence_pause(token, buffer):
        #     await self._flush_buffer(buffer)
        #     return ""

        return buffer

    def _is_strong_pause(self, token: str) -> bool:
        """Check if the token is a strong pause."""
        return token in {".", "?", "!", "\n"}

    def _is_fast_ack(self, buffer: str) -> bool:
        """Check if the buffer is a fast acknowledgment."""
        clean_buffer = buffer.strip().lower()
        return clean_buffer in {"sure", "okay", "yes", "absolutely", "correct"}

    def _is_mid_sentence_pause(self, token: str, buffer: str) -> bool:
        """Check for mid-sentence pauses with sufficient context."""
        return token in {",", ":", ";"} and len(buffer) > 20

    def _get_last_tool_context(self) -> Optional[Tuple[str, str, Dict[str, Any]]]:
        """The last tool call of the current turn: (name, JSON result, arguments).

        Only this turn's messages count: an earlier turn's result is no answer to
        what the caller just said."""
        this_turn = self.messages[getattr(self, "_turn_start", 0):]
        last_tool_message: Optional[Dict[str, Any]] = None
        for msg in reversed(this_turn):
            if msg.get("role") == "tool":
                last_tool_message = msg
                break

        if not last_tool_message:
            return None

        tool_call_id = last_tool_message.get("tool_call_id", "")
        tool_name: Optional[str] = None
        tool_args: Dict[str, Any] = {}
        for msg in reversed(this_turn):
            if msg.get("role") == "assistant" and msg.get("tool_calls"):
                for tc in msg["tool_calls"]:
                    if tool_call_id and tc.get("id") != tool_call_id:
                        continue
                    tool_name = tc.get("function", {}).get("name")
                    args_raw = tc.get("function", {}).get("arguments", {})
                    if isinstance(args_raw, str):
                        try:
                            tool_args = json.loads(args_raw)
                        except json.JSONDecodeError:
                            tool_args = {}
                    elif isinstance(args_raw, dict):
                        tool_args = args_raw
                    break
            if tool_name:
                break

        if not tool_name:
            return None

        content = last_tool_message.get("content", "")
        return tool_name, content, tool_args

    def _format_time(self, value: str) -> str:
        try:
            if "T" in value:
                return value
            parts = value.split(":")
            hour = int(parts[0])
            minute = int(parts[1]) if len(parts) > 1 else 0
            am_pm = "AM" if hour < 12 else "PM"
            hour = hour % 12 or 12
            if minute == 0:
                return f"{hour} {am_pm}"
            return f"{hour}:{minute:02d} {am_pm}"
        except Exception:
            return value

    def _availability_for_schedule(
        self,
        schedule: List[Dict[str, Any]],
        exceptions: List[Dict[str, Any]],
        target_date: date,
    ) -> Tuple[bool, Optional[str], Optional[str]]:
        """Return availability (is_available, start_time, end_time) for a specific date."""
        # Check date-specific exceptions first
        for ex in exceptions:
            if ex.get("date") == target_date.isoformat():
                if ex.get("is_unavailable"):
                    return False, None, None
                start = ex.get("start_time")
                end = ex.get("end_time")
                if start and end:
                    return True, start, end
                return False, None, None

        # Fallback to weekly schedule
        dow = target_date.weekday()  # Monday=0
        for s in schedule:
            if s.get("day_of_week") == dow:
                start = s.get("start_time")
                end = s.get("end_time")
                if start and end:
                    return True, start, end
                return False, None, None

        return False, None, None

    def _format_date_label(self, iso_date: Optional[str]) -> str:
        if not iso_date:
            return "on that date"
        try:
            dt = date.fromisoformat(iso_date)
        except Exception:
            return f"on {iso_date}"

        today = datetime.now().date()
        if dt == today:
            return "today"
        if dt == today + timedelta(days=1):
            return "tomorrow"

        year_suffix = f", {dt.year}" if dt.year != today.year else ""
        return f"on {dt.strftime('%A')} {dt.strftime('%B')} {dt.day}{year_suffix}"

    def _parse_iso_date(self, value: Optional[str]) -> Optional[date]:
        if not value:
            return None
        try:
            return date.fromisoformat(value)
        except Exception:
            return None

    def _fallback_response_from_tool(self, tool_name: str, tool_result: str, tool_args: Dict[str, Any]) -> Optional[str]:
        try:
            data = json.loads(tool_result)
        except json.JSONDecodeError:
            return None
        if not isinstance(data, dict) or ("error" in data and "status" not in data):
            # A failed lookup has nothing to report, and the per-tool sentences below
            # would misread it (e.g. "I don't see any doctors available").
            return None

        status = data.get("status")
        message = data.get("message")

        if status == "error":
            # The tools' usual failure shape. Say only what went wrong: the per-tool
            # sentences below would read a failed lookup as an empty one.
            return message if isinstance(message, str) and message else None

        # Extract common arguments
        doctor_name = tool_args.get("doctor_name", "")

        if isinstance(message, str) and message and tool_name == "check_availability":
            # Enhance check_availability message with doctor name
            if doctor_name and "Doctor" in message and doctor_name not in message:
                message = message.replace("Doctor", doctor_name)
            return message

        # Handle tool-specific responses first (before generic message handling)
        if tool_name == "list_doctors":
            doctors = data.get("doctors")
            if not doctors:
                return "I don't see any doctors available right now."
            names = [f"{d.get('name')} ({d.get('specialization')})" for d in doctors if d.get("name")]
            if not names:
                return "I found doctors, but I couldn't read their details."
            return "We currently have " + ", ".join(names) + "."

        if tool_name == "list_available_doctors":
            available = data.get("available") or []
            unavailable = data.get("unavailable") or []
            target_date = data.get("date")
            date_label = self._format_date_label(target_date)

            if available:
                slots = [
                    f"{d.get('name')} ({d.get('specialization')}) from {self._format_time(d.get('start_time', ''))} to {self._format_time(d.get('end_time', ''))}"
                    for d in available
                    if d.get("name") and d.get("start_time") and d.get("end_time")
                ]
                if slots:
                    return f"Available {date_label}: " + "; ".join(slots) + "."
                names_only = [d.get("name") for d in available if d.get("name")]
                return f"Available {date_label}: " + ", ".join(names_only) + "."

            if unavailable and not available:
                names = [d.get("name") for d in unavailable if d.get("name")]
                if names:
                    return f"No one is available {date_label}."
            return f"I couldn't determine availability {date_label}."

        # Generic message handling for other tools
        if isinstance(message, str) and message:
            return message

        if tool_name == "check_availability":
            if status == "available":
                response = "That time is available"
                if doctor_name:
                    response = f"{doctor_name} is available at that time"
                return response + "."
            if status == "busy":
                msg = data.get("message", "That time is not available")
                if doctor_name and "Doctor" in msg:
                    msg = msg.replace("Doctor", doctor_name)
                return msg + "."
            return "I couldn't confirm availability for that time."

        if tool_name == "book_appointment":
            if status == "confirmed":
                return "Your appointment is confirmed."
            if status == "failed":
                return data.get("reason", "That appointment couldn't be booked.")
            return "I couldn't book the appointment."

        if tool_name == "list_appointments":
            appointments = data.get("appointments")
            if not appointments:
                return "There are no appointments for that date."
            times = [self._format_time(a.get("start_time")) for a in appointments if a.get("start_time")]
            if not times:
                return "I found appointments, but I couldn't read the times."
            return "I have appointments at " + ", ".join(times[:5]) + "."

        if tool_name == "find_my_appointments":
            if status != "success":
                return "I couldn't look up your appointments."
            appointments = data.get("appointments") or []
            if not appointments:
                return "I couldn't find any upcoming appointments for that name and phone number."
            spoken = []
            for a in appointments[:5]:
                try:
                    when = datetime.fromisoformat(a.get("start_time", ""))
                except ValueError:
                    continue
                spoken.append(f"{a.get('doctor', 'a doctor')} {self._format_date_label(when.date().isoformat())} "
                              f"at {self._format_time(when.strftime('%H:%M'))}")
            if not spoken:
                return "I found your appointments, but I couldn't read the times."
            return "You have an appointment with " + ", and with ".join(spoken) + "."

        if tool_name == "get_doctor_schedule":
            schedule = data.get("schedule") or []
            exceptions = data.get("exceptions") or []
            if not schedule:
                who = doctor_name or "that doctor"
                return f"I couldn't find a schedule for {who}."

            # Availability for requested date (or today) + next availability
            today = datetime.now().date()
            target_date = self._parse_iso_date(tool_args.get("date")) or today
            label = "today" if target_date == today else target_date.strftime("on %A")

            is_avail, start, end = self._availability_for_schedule(schedule, exceptions, target_date)
            day_names = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]

            if is_avail and start and end:
                return f"{doctor_name or 'The doctor'} is available {label} from {self._format_time(start)} to {self._format_time(end)}."

            # Find next availability within 7 days
            next_msg = ""
            for i in range(1, 8):
                dt = target_date + timedelta(days=i)
                avail, s2, e2 = self._availability_for_schedule(schedule, exceptions, dt)
                if avail and s2 and e2:
                    next_msg = f" Next availability is {day_names[dt.weekday()]} from {self._format_time(s2)} to {self._format_time(e2)}."
                    break

            if is_avail:
                return f"{doctor_name or 'The doctor'} is available {label}." + next_msg
            return f"{doctor_name or 'The doctor'} is not available {label}." + next_msg

        if tool_name == "cancel_appointment":
            if status == "cancelled":
                return "Your appointment has been cancelled."
            return "I couldn't cancel that appointment."

        if tool_name == "reschedule_appointment":
            if status == "rescheduled":
                return "Your appointment has been rescheduled."
            if status == "failed":
                return data.get("reason", "That appointment couldn't be rescheduled.")
            return "I couldn't reschedule that appointment."

        return None
