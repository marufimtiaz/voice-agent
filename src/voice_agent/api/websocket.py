import asyncio
import json
import base64
from typing import Optional, TYPE_CHECKING
import numpy as np
from fastapi import WebSocket, WebSocketDisconnect
from voice_agent.core.logger import get_logger  # <--- Use your logger

from voice_agent.config import settings
from voice_agent.core.queue_manager import queues, AudioChunk
from voice_agent.utils.audio import resample_audio

logger = get_logger("ConnectionManager")

if TYPE_CHECKING:
    from voice_agent.core.lifecycle import ServiceManager

class ConnectionManager:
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
            queues.interrupt_signal.clear()
            queues.is_agent_speaking = False

            # 4. Register New
            self.active_socket = websocket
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

    async def _outbound_loop(self, websocket: WebSocket):
        try:
            while True:
                chunk: AudioChunk = await queues.audio_output.get()
                
                if queues.interrupt_signal.is_set():
                    logger.debug("Outbound audio interrupted; clearing signal and dropping chunk.")
                    queues.interrupt_signal.clear()
                    queues.audio_output.task_done()
                    continue

                queues.is_agent_speaking = True
                
                # Resample
                if chunk.sample_rate != settings.SAMPLE_RATE:
                    audio_data = resample_audio(chunk.data, chunk.sample_rate, settings.SAMPLE_RATE)
                else:
                    audio_data = chunk.data

                # Stream Slices
                audio_int16 = (audio_data * 32767).astype(np.int16)
                chunk_size = 3200 
                
                for i in range(0, len(audio_int16), chunk_size):
                    if queues.interrupt_signal.is_set(): break
                    if websocket.client_state.name != "CONNECTED": break

                    slice_data = audio_int16[i : i + chunk_size]
                    payload = base64.b64encode(slice_data.tobytes()).decode('utf-8')
                    
                    await websocket.send_text(json.dumps({
                        "event": "media",
                        "media": {"payload": payload}
                    }))
                    await asyncio.sleep(0)
                
                queues.is_agent_speaking = False
                queues.audio_output.task_done()
                
        except asyncio.CancelledError:
            pass
        except Exception as e:
            logger.error(f"Outbound Stream Error: {e}")
            queues.is_agent_speaking = False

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

            queues.clear_all_queues()