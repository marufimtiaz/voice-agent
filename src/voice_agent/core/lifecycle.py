import asyncio
from voice_agent.core.logger import get_logger
from voice_agent.config import settings
from voice_agent.core.queue_manager import queues
from voice_agent.core.database import init_db, async_engine
from voice_agent.core.seed import seed_doctors

# Service Imports
from voice_agent.services.vad import VADService
from voice_agent.services.local.stt import STTService
from voice_agent.services.local.tts import TTSService

# LLM Imports (Both Options)
from voice_agent.services.cloud.llm import CloudLLMService
from voice_agent.services.local.llm import LocalLLMService

logger = get_logger("Lifecycle")

class ServiceManager:
    def __init__(self):
        self.tasks = []
        self.llm = None

    async def start_services(self):
        logger.debug(f"Starting AI Services (Mode: {settings.MODE})...")
        
        # 0. Init DB
        await init_db()
        if settings.SEED_DB:
            await seed_doctors()
        
        # Reset Queues
        queues.clear_audio_output()
        queues.interrupt_signal.clear()
        
        # 1. Instantiate VAD & STT
        vad = VADService(queues.audio_input, queues.transcribe)
        stt = STTService(queues.transcribe, queues.llm_input)
        
        # 2. Select LLM based on Config
        if settings.MODE == "LOCAL":
            logger.debug("Brain: Local (Ollama)")
            self.llm = LocalLLMService(queues.llm_input, queues.tts_input)
        else:
            logger.debug("Brain: Cloud (OpenRouter)")
            self.llm = CloudLLMService(queues.llm_input, queues.tts_input)

        # 3. Instantiate TTS
        tts = TTSService(queues.tts_input, queues.audio_output)
        
        # 4. Start Background Tasks
        self.tasks = [
            asyncio.create_task(vad.start(), name="VAD"),
            asyncio.create_task(stt.start(), name="STT"),
            asyncio.create_task(self.llm.start(), name="LLM"),
            asyncio.create_task(tts.start(), name="TTS"),
        ]

    async def reset_agent_memory(self):
        """Called when a new call starts to clear history."""
        if self.llm and hasattr(self.llm, "reset_state"):
            self.llm.reset_state()

    async def stop_services(self):
        logger.debug("Shutting down AI Services...")
        queues.interrupt_signal.set()
        for task in self.tasks:
            task.cancel()
        
        if self.tasks:
            await asyncio.gather(*self.tasks, return_exceptions=True)

        await async_engine.dispose()