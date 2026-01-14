import asyncio
from asyncio import Task
import json
import base64
import numpy as np
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse
from contextlib import asynccontextmanager
from voice_agent.core.logger import get_logger

from voice_agent.config import settings
from voice_agent.core.queue_manager import queues, AudioChunk
from voice_agent.utils.audio import resample_audio 
# ... Service imports (VAD, STT, LLM, TTS) ...
from voice_agent.services.vad import VADService
from voice_agent.services.local.stt import STTService
from voice_agent.services.cloud.llm import CloudLLMService
from voice_agent.services.local.tts import TTSService

logger = get_logger("Main")
# Global reference to ensure we only have ONE active outbound task
active_sender_task: Task | None = None

@asynccontextmanager
async def lifespan(app: FastAPI):
    # Start Services (Brain)
    logger.info("Starting AI Services...")
    
    # Initialize Queues fresh
    queues.clear_audio_output()
    queues.interrupt_signal.clear()
    
    vad_svc = VADService(queues.audio_input, queues.transcribe)
    stt_svc = STTService(queues.transcribe, queues.llm_input)
    llm_svc = CloudLLMService(queues.llm_input, queues.tts_input)
    tts_svc = TTSService(queues.tts_input, queues.audio_output)
    
    tasks = [
        asyncio.create_task(vad_svc.start(), name="VAD"),
        asyncio.create_task(stt_svc.start(), name="STT"),
        asyncio.create_task(llm_svc.start(), name="LLM"),
        asyncio.create_task(tts_svc.start(), name="TTS"),
    ]
    
    yield
    
    logger.info("Shutting down...")
    queues.interrupt_signal.set()
    for task in tasks: task.cancel()

app = FastAPI(lifespan=lifespan)
app.mount("/static", StaticFiles(directory="src/voice_agent/static"), name="static")

@app.get("/")
async def get_phone_ui():
    return FileResponse("src/voice_agent/static/index.html")

@app.websocket("/media-stream")
async def handle_media_stream(websocket: WebSocket):
    global active_sender_task
    
    await websocket.accept()
    logger.info("Client Connected")

    # --- CLEANUP PHASE (The Fix) ---
    # 1. Kill any zombie sender tasks from previous calls
    if active_sender_task and not active_sender_task.done():
        logger.warning("Killing zombie sender task...")
        active_sender_task.cancel()
        try:
            await active_sender_task
        except asyncio.CancelledError:
            pass

    # 2. PURGE all Queues (Fixes "Stale Audio")
    # We remove any leftover audio from the previous conversation
    logger.info("Purging stale audio buffers...")
    queues.clear_audio_output()
    # (Optional: Clear input too if you want to ignore what they said while connecting)
    while not queues.audio_input.empty(): queues.audio_input.get_nowait()
    
    # 3. Reset Signals
    queues.interrupt_signal.clear()
    queues.is_agent_speaking = False
    # -------------------------------
    
    # Start new sender task
    active_sender_task = asyncio.create_task(send_audio_outbound(websocket))
    
    try:
        while True:
            message = await websocket.receive_text()
            data = json.loads(message)
            event_type = data.get("event")

            if event_type == "media":
                payload = data["media"]["payload"]
                audio_bytes = base64.b64decode(payload)
                # Convert Int16 -> Float32
                audio_np = np.frombuffer(audio_bytes, dtype=np.int16).astype(np.float32) / 32768.0
                
                await queues.audio_input.put(AudioChunk(
                    data=audio_np,
                    sample_rate=settings.SAMPLE_RATE
                ))
                
            elif event_type == "start":
                logger.info(f"Stream Started: {data.get('streamSid')}")

    except WebSocketDisconnect:
        logger.info("Client Disconnected")
    except Exception as e:
        logger.error(f"WebSocket Error: {e}")
    finally:
        # Cleanup when this specific client leaves
        if active_sender_task:
            active_sender_task.cancel()
        
        # Double scrub to prevent TTS from filling queue while we are disconnected
        queues.clear_audio_output()
        queues.interrupt_signal.set() # Stop the services from generating more

async def send_audio_outbound(websocket: WebSocket):
    try:
        while True:
            # Wait for audio
            chunk: AudioChunk = await queues.audio_output.get()
            
            # Re-check interrupt BEFORE processing (saves CPU)
            if queues.interrupt_signal.is_set():
                queues.audio_output.task_done()
                continue

            # Resample 24k -> 16k
            if chunk.sample_rate != settings.SAMPLE_RATE:
                audio_data = resample_audio(chunk.data, chunk.sample_rate, settings.SAMPLE_RATE)
            else:
                audio_data = chunk.data

            # Convert to Int16
            audio_int16 = (audio_data * 32767).astype(np.int16)

            # Stream in 0.2s chunks (Fixes Latency)
            # 16000Hz * 0.2s = 3200 samples
            chunk_size = 3200 
            
            for i in range(0, len(audio_int16), chunk_size):
                # Check interrupt MID-PACKET (Fixes "Jumbled" overlap)
                if queues.interrupt_signal.is_set():
                    break
                
                # Check if websocket is still open before sending
                if websocket.client_state.name != "CONNECTED":
                    break

                slice_data = audio_int16[i : i + chunk_size]
                payload = base64.b64encode(slice_data.tobytes()).decode('utf-8')
                
                await websocket.send_text(json.dumps({
                    "event": "media",
                    "media": {"payload": payload}
                }))
                
                # Critical: Yield to event loop so other tasks can run
                await asyncio.sleep(0)
            
            queues.audio_output.task_done()
            
    except asyncio.CancelledError:
        pass # Normal shutdown
    except Exception as e:
        logger.error(f"Outbound Error: {e}")