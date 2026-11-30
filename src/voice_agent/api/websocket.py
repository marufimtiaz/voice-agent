import asyncio
import json
import base64
import time
from typing import Optional, TYPE_CHECKING
from urllib.parse import urlsplit
import numpy as np
from fastapi import WebSocket, WebSocketDisconnect
from voice_agent.core.logger import get_logger  # <--- Use your logger

from voice_agent.config import settings
from voice_agent.core.queue_manager import queues, AudioChunk
from voice_agent.utils.audio import float32_to_int16, resample_audio

logger = get_logger("ConnectionManager")

if TYPE_CHECKING:
    from voice_agent.core.lifecycle import ServiceManager


def origin_allowed(headers) -> bool:
    """May the page that opened this socket use the line?

    Browsers don't apply CORS to WebSockets, so without this any site the user
    visits could open ws://127.0.0.1:8000/media-stream and hold the only line.
    A browser always sends Origin on the handshake: it must be this server's own
    host (as the Host header names it) or one of settings.ALLOWED_ORIGINS. A
    client that sends no Origin isn't a web page, and is let through."""
    origin = headers.get("origin")
    if origin is None:
        return True
    origin = origin.strip().rstrip("/").lower()
    allowed = {o.strip().rstrip("/").lower() for o in settings.ALLOWED_ORIGINS.split(",") if o.strip()}
    if origin in allowed:
        return True
    host = (headers.get("host") or "").strip().lower()
    return bool(host) and urlsplit(origin).netloc == host  # "null" has no netloc


class ConnectionManager:
    # Agent audio is sent at playback speed, at most this far ahead of what the
    # caller has heard. The lead absorbs network jitter; on interrupt the browser
    # is told to drop it.
    PLAYBACK_LEAD_SECONDS = 0.5
    SLICE_SAMPLES = 1600  # 0.1 s at 16 kHz

    def __init__(self):
        self.active_socket: WebSocket | None = None
        self.sender_task: asyncio.Task | None = None
        self.ui_task: asyncio.Task | None = None
        self.lock = asyncio.Lock()
        self.service_manager: Optional["ServiceManager"] = None

    async def handle_connection(self, websocket: WebSocket):
        
        # --- ONLY OUR OWN PAGE ---
        # Closing before accept() refuses the handshake (HTTP 403).
        if not origin_allowed(getattr(websocket, "headers", {})):
            logger.warning("Connection Rejected: Origin not allowed")
            await websocket.close(code=1008, reason="Origin not allowed")  # 1008 = Policy Violation
            return

        # --- STRICT CONCURRENCY: BUSY SIGNAL ---
        if self.active_socket is not None:
            logger.warning("Connection Rejected: Line Busy")
            await websocket.accept()
            await websocket.close(code=1013, reason="Line Busy") # 1013 = Try Again Later
            return

        await websocket.accept()
        
        # --- SETUP ---
        async with self.lock:
            # 0. Reset Brain
            if self.service_manager is not None:
                await self.service_manager.reset_agent_memory()

            logger.debug("Client Connecting... Running cleanup.")
            
            # 1. Kill old connection check (Should be redundant now but keeping for safety)
            if self.active_socket:
                logger.error("Race condition detected in connection!")
                await websocket.close()
                return
            
            # 2. Kill zombie tasks
            await self._stop_tasks()

            # 3. Purge Stale Audio & Data
            queues.clear_all_queues()
            queues.generation += 1  # anything still being generated belongs to the last call
            queues.call_id += 1  # and its tool and turn events must not reach this caller
            queues.speaking_until = 0.0

            # 4. Register New
            self.active_socket = websocket
            queues.on_interrupt = lambda ms=None: self._clear_browser_audio(websocket, ms)
            self.sender_task = asyncio.create_task(self._outbound_loop(websocket))
            self.ui_task = asyncio.create_task(self._ui_loop(websocket))
            logger.debug("Client Connected.")

        # --- INBOUND LOOP ---
        try:
            last_audio = time.monotonic()
            while True:
                # The page streams mic frames non-stop, silence included. A client
                # that sends none for this long isn't a caller: free the line.
                wait = last_audio + settings.CALL_IDLE_TIMEOUT_SECONDS - time.monotonic()
                try:
                    message = await asyncio.wait_for(websocket.receive_text(), timeout=max(wait, 0))
                except asyncio.TimeoutError:
                    logger.warning(f"No audio for {settings.CALL_IDLE_TIMEOUT_SECONDS:g}s; hanging up.")
                    try:
                        await websocket.close(code=1000, reason="No audio")
                    except Exception:
                        pass
                    break
                if await self._process_incoming_message(message) == "media":
                    last_audio = time.monotonic()

        except WebSocketDisconnect:
            logger.debug("Client Disconnected")
        except Exception as e:
            logger.error(f"WebSocket Error: {e}")
        finally:
            async with self.lock:
                if self.active_socket == websocket:
                    self.active_socket = None
                    queues.on_interrupt = None
                    queues.speaking_until = 0.0
                    # The reply being worked on has nobody to hear it: stop it (no
                    # more lookups or bookings), and keep anything else still in
                    # flight from this call (a transcript, tool events) from
                    # reaching the next caller.
                    queues.generation += 1
                    queues.call_id += 1
                    queues.clear_all_queues()
                    await self._stop_tasks()

    async def _stop_tasks(self) -> None:
        """Cancel the tasks sending to a socket, and wait until they have stopped."""
        for task in (self.sender_task, self.ui_task):
            if task and not task.done():
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
        self.sender_task = self.ui_task = None

    async def _process_incoming_message(self, message: str) -> Optional[str]:
        """Handle one message from the browser; returns its event type."""
        data = json.loads(message)
        event_type = data.get("event")

        if event_type == "media":
            payload = data["media"]["payload"]
            audio_bytes = base64.b64decode(payload)
            # Int16 -> Float32
            audio_np = np.frombuffer(audio_bytes, dtype=np.int16).astype(np.float32) / 32768.0
            
            await queues.audio_input.put(AudioChunk(
                data=audio_np,
                sample_rate=settings.SAMPLE_RATE
            ))
            
        elif event_type == "start":
            logger.debug(f"Stream Started: {data.get('streamSid')}")

        return event_type

    async def _clear_browser_audio(self, websocket: WebSocket, ms: Optional[int] = None) -> None:
        """Tell the browser to stop agent audio it has already been sent, and that it was cut off."""
        if websocket.client_state.name != "CONNECTED":
            return
        try:
            await websocket.send_json({"event": "clear"})
            await websocket.send_json({"event": "interrupt", "ms": ms})
        except Exception as e:
            logger.debug(f"Couldn't send clear: {e}")

    async def _outbound_loop(self, websocket: WebSocket):
        rate = settings.SAMPLE_RATE
        try:
            while True:
                chunk: AudioChunk = await queues.audio_output.get()
                try:
                    if chunk.generation != queues.generation:
                        logger.debug("Dropping agent audio from before an interrupt.")
                        continue

                    if chunk.sample_rate != rate:
                        audio_data = resample_audio(chunk.data, chunk.sample_rate, rate)
                    else:
                        audio_data = chunk.data
                    audio_int16 = float32_to_int16(audio_data)

                    for i in range(0, len(audio_int16), self.SLICE_SAMPLES):
                        # Pace to playback speed instead of pushing the whole reply at once.
                        ahead = queues.speaking_until - time.monotonic()
                        if ahead > self.PLAYBACK_LEAD_SECONDS:
                            await asyncio.sleep(ahead - self.PLAYBACK_LEAD_SECONDS)
                        if chunk.generation != queues.generation:
                            break  # interrupted
                        if websocket.client_state.name != "CONNECTED":
                            break

                        slice_data = audio_int16[i : i + self.SLICE_SAMPLES]
                        payload = base64.b64encode(slice_data.tobytes()).decode('utf-8')
                        await websocket.send_text(json.dumps({
                            "event": "media",
                            "media": {"payload": payload}
                        }))
                        queues.speaking_until = (
                            max(queues.speaking_until, time.monotonic()) + len(slice_data) / rate
                        )
                finally:
                    queues.audio_output.task_done()

        except asyncio.CancelledError:
            pass
        except Exception as e:
            logger.error(f"Outbound Stream Error: {e}")
            queues.speaking_until = 0.0

    async def _ui_loop(self, websocket: WebSocket):
        """Send UI events (transcripts, timings, ...) to the client in order."""
        try:
            while True:
                event: dict = await queues.ui_events.get()
                try:
                    if websocket.client_state.name == "CONNECTED":
                        await websocket.send_json(event)
                finally:
                    queues.ui_events.task_done()
        except asyncio.CancelledError:
            pass
        except Exception as e:
            logger.error(f"UI Send Error: {e}")

    async def shutdown(self) -> None:
        """Gracefully stop any active connection and background tasks."""
        async with self.lock:
            await self._stop_tasks()

            if self.active_socket is not None:
                try:
                    await self.active_socket.close(code=1001, reason="Server shutdown")
                except Exception:
                    pass
                self.active_socket = None

            queues.on_interrupt = None
            queues.clear_all_queues()