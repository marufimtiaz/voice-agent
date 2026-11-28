import asyncio
import json
import base64
import time
from typing import Optional, TYPE_CHECKING
import numpy as np
from fastapi import WebSocket, WebSocketDisconnect
from voice_agent.core.logger import get_logger  # <--- Use your logger

from voice_agent.config import settings
from voice_agent.core.queue_manager import queues, AudioChunk
from voice_agent.utils.audio import float32_to_int16, resample_audio

logger = get_logger("ConnectionManager")

if TYPE_CHECKING:
    from voice_agent.core.lifecycle import ServiceManager

class ConnectionManager:
    # Agent audio is sent at playback speed, at most this far ahead of what the
    # caller has heard. The lead absorbs network jitter; on interrupt the browser
    # is told to drop it.
    PLAYBACK_LEAD_SECONDS = 0.5
    SLICE_SAMPLES = 1600  # 0.1 s at 16 kHz

    def __init__(self):
        self.active_socket: WebSocket | None = None
        self.sender_task: asyncio.Task | None = None
        self.stt_task: asyncio.Task | None = None
        self.llm_task: asyncio.Task | None = None
        self.lock = asyncio.Lock()
        self.service_manager: Optional["ServiceManager"] = None

    async def handle_connection(self, websocket: WebSocket):
        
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
            
            # 2. Kill zombie task
            if self.sender_task and not self.sender_task.done():
                self.sender_task.cancel()
                try:
                    await self.sender_task
                except asyncio.CancelledError: pass
                logger.warning("Killed zombie sender task.")
            
            if self.stt_task and not self.stt_task.done():
                self.stt_task.cancel()
                try:
                    await self.stt_task
                except asyncio.CancelledError: pass
            
            if self.llm_task and not self.llm_task.done():
                self.llm_task.cancel()
                try:
                    await self.llm_task
                except asyncio.CancelledError: pass

            # 3. Purge Stale Audio & Data
            queues.clear_all_queues()
            queues.generation += 1  # anything still being generated belongs to the last call
            queues.speaking_until = 0.0

            # 4. Register New
            self.active_socket = websocket
            queues.on_interrupt = lambda: self._clear_browser_audio(websocket)
            self.sender_task = asyncio.create_task(self._outbound_loop(websocket))
            self.stt_task = asyncio.create_task(self._stt_loop(websocket))
            self.llm_task = asyncio.create_task(self._llm_loop(websocket))
            logger.debug("Client Connected.")

        # --- INBOUND LOOP ---
        try:
            while True:
                message = await websocket.receive_text()
                await self._process_incoming_message(message)
                
        except WebSocketDisconnect:
            logger.debug("Client Disconnected")
        except Exception as e:
            logger.error(f"WebSocket Error: {e}")
        finally:
            async with self.lock:
                if self.active_socket == websocket:
                    if self.sender_task: self.sender_task.cancel()
                    self.active_socket = None
                    queues.on_interrupt = None
                    queues.speaking_until = 0.0
                    queues.clear_all_queues()

    async def _process_incoming_message(self, message: str):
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

    async def _clear_browser_audio(self, websocket: WebSocket) -> None:
        """Tell the browser to stop agent audio it has already been sent."""
        if websocket.client_state.name != "CONNECTED":
            return
        try:
            await websocket.send_json({"event": "clear"})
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

    async def _stt_loop(self, websocket: WebSocket):
        """Send STT results to the client."""
        try:
            while True:
                text: str = await queues.stt_output.get()
                if websocket.client_state.name == "CONNECTED":
                    await websocket.send_json({
                        "event": "stt",
                        "text": text
                    })
                queues.stt_output.task_done()
        except asyncio.CancelledError:
            pass
        except Exception as e:
            logger.error(f"STT Send Error: {e}")

    async def _llm_loop(self, websocket: WebSocket):
        """Send LLM responses to the client."""
        try:
            while True:
                text: str = await queues.llm_output.get()
                if websocket.client_state.name == "CONNECTED":
                    await websocket.send_json({
                        "event": "llm",
                        "text": text
                    })
                queues.llm_output.task_done()
        except asyncio.CancelledError:
            pass
        except Exception as e:
            logger.error(f"LLM Send Error: {e}")

    async def shutdown(self) -> None:
        """Gracefully stop any active connection and background tasks."""
        async with self.lock:
            if self.sender_task and not self.sender_task.done():
                self.sender_task.cancel()
                try:
                    await self.sender_task
                except asyncio.CancelledError:
                    pass
                self.sender_task = None
            
            if self.stt_task and not self.stt_task.done():
                self.stt_task.cancel()
                try:
                    await self.stt_task
                except asyncio.CancelledError:
                    pass
                self.stt_task = None
            
            if self.llm_task and not self.llm_task.done():
                self.llm_task.cancel()
                try:
                    await self.llm_task
                except asyncio.CancelledError:
                    pass
                self.llm_task = None

            if self.active_socket is not None:
                try:
                    await self.active_socket.close(code=1001, reason="Server shutdown")
                except Exception:
                    pass
                self.active_socket = None

            queues.on_interrupt = None
            queues.clear_all_queues()