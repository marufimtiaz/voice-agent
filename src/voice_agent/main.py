import asyncio
from contextlib import asynccontextmanager
from fastapi import FastAPI

# Correct absolute imports based on your package structure
from voice_agent.core.logger import get_logger
from voice_agent.core.queue_manager import queues

# Service Imports
from voice_agent.services.audio_input import AudioInputService
from voice_agent.services.vad import VADService
from voice_agent.services.local.stt import STTService
from voice_agent.services.local.llm import LLMService as LocalLLM
from voice_agent.services.cloud.llm import CloudLLMService
from voice_agent.services.local.tts import TTSService
from voice_agent.services.audio_output import AudioOutputService

from voice_agent.config import settings
logger = get_logger("Main")

@asynccontextmanager
async def lifespan(app: FastAPI):
    """
    Lifespan context manager for managing application startup and shutdown.
    This replaces the old @app.on_event("startup") patterns.
    """
    logger.info("Initializing Voice Agent services...")

    # Initialize all worker services with their respective queues
    # Note: We pass the specific queues they need to read/write to
    input_svc = AudioInputService(queues.audio_input)
    vad_svc = VADService(queues.audio_input, queues.transcribe)
    stt_svc = STTService(queues.transcribe, queues.llm_input)
    tts_svc = TTSService(queues.tts_input, queues.audio_output)
    output_svc = AudioOutputService(queues.audio_output)

    # 2. DECIDE: Local Brain or Cloud Brain?
    if settings.MODE == "CLOUD":
        logger.info(f"Booting CLOUD Brain ({settings.OPENROUTER_MODEL})...")
        llm_svc = CloudLLMService(queues.llm_input, queues.tts_input)
    else:
        logger.info("Booting LOCAL Brain (Ollama)...")
        llm_svc = LocalLLM(queues.llm_input, queues.tts_input)

    # Schedule them to run in the background
    # We keep references to the tasks so we can cancel them later
    service_tasks = [
        asyncio.create_task(input_svc.start(), name="Input Service"),
        asyncio.create_task(vad_svc.start(), name="VAD Service"),
        asyncio.create_task(stt_svc.start(), name="STT Service"),
        asyncio.create_task(llm_svc.start(), name="LLM Service"),
        asyncio.create_task(tts_svc.start(), name="TTS Service"),
        asyncio.create_task(output_svc.start(), name="Output Service"),
    ]

    logger.info("All services started. Voice Agent is ready.")
    
    yield  # The application runs here

    # --- Shutdown Phase ---
    logger.info("Shutting down services...")
    
    # Gracefully stop services (if they have a stop method)
    # await input_svc.stop() 
    
    # Cancel all asyncio loops
    for task in service_tasks:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
            
    logger.info("Shutdown complete.")

# Initialize the app with the lifespan
app = FastAPI(title="Local Voice Agent", lifespan=lifespan)

@app.get("/health")
async def health_check():
    """Simple endpoint to verify the server is running."""
    return {
        "status": "running", 
        "queues": {
            "audio_in": queues.audio_input.qsize(),
            "transcribe": queues.transcribe.qsize(),
            "llm_in": queues.llm_input.qsize(),
            "tts_in": queues.tts_input.qsize(),
            "audio_out": queues.audio_output.qsize()
        }
    }