import asyncio
import numpy as np
from voice_agent.core.logger import get_logger
from voice_agent.config import settings
from voice_agent.core.queue_manager import queues
from voice_agent.core.database import init_db, async_engine
from voice_agent.core.seed import seed_doctors

# Service Imports
from voice_agent.services.vad import VADService
from voice_agent.services.local.stt import STTService
from voice_agent.services.local.partial_stt import PartialSTTService, transcribe
from voice_agent.services.local.whisper_gate import WhisperGate
from voice_agent.services.local.tts import TTSService

# LLM Imports (Both Options)
from voice_agent.services.cloud.llm import CloudLLMService
from voice_agent.services.local.llm import LocalLLMService

logger = get_logger("Lifecycle")

class ServiceManager:
    def __init__(self):
        self.tasks = []
        self.llm = None
        self.ui_enabled = True  # Flag to enable/disable UI callbacks

    async def start_services(self):
        logger.debug(f"Starting AI Services (Mode: {settings.MODE})...")
        
        # 0. Init DB
        await init_db()
        if settings.SEED_DB:
            await seed_doctors()
        
        # Reset Queues
        queues.clear_all_queues()
        
        # UI Callbacks (optional, can be disabled)
        stt_ui_callback = self._make_stt_callback() if self.ui_enabled else None
        llm_ui_callback = self._make_llm_callback() if self.ui_enabled else None
        
        # 1. Instantiate VAD & STT
        vad = VADService(queues.audio_input, queues.transcribe)
        # One Whisper model, shared by the final transcript and the live preview;
        # the gate makes the final go first.
        gate = WhisperGate()
        stt = STTService(queues.transcribe, queues.llm_input, ui_callback=stt_ui_callback,
                         gate=gate)
        partial_stt = None
        if settings.LIVE_TRANSCRIPT:
            await self._warm_up(stt.model)
            partial_stt = PartialSTTService(model=stt.model, gate=gate)
        
        # 2. Select LLM based on Config
        if settings.MODE == "LOCAL":
            logger.debug("Brain: Local (Ollama)")
            self.llm = LocalLLMService(queues.llm_input, queues.tts_input, ui_callback=llm_ui_callback)
        else:
            logger.debug("Brain: Cloud (OpenRouter)")
            self.llm = CloudLLMService(queues.llm_input, queues.tts_input, ui_callback=llm_ui_callback)

        # 3. Instantiate TTS
        tts = TTSService(queues.tts_input, queues.audio_output)
        
        # 4. Start Background Tasks
        self.tasks = [
            asyncio.create_task(vad.start(), name="VAD"),
            asyncio.create_task(stt.start(), name="STT"),
            asyncio.create_task(self.llm.start(), name="LLM"),
            asyncio.create_task(tts.start(), name="TTS"),
        ]
        if partial_stt:
            self.tasks.append(asyncio.create_task(partial_stt.start(), name="PartialSTT"))

    async def _warm_up(self, model):
        """One throwaway pass over 1 s of silence, so the first real pass isn't a slow
        cold (CUDA) start that turns the live transcript off for the first call."""
        silence = np.zeros(settings.SAMPLE_RATE, dtype=np.float32)
        try:
            await asyncio.get_running_loop().run_in_executor(None, transcribe, model, silence)
        except Exception as e:
            logger.warning(f"Whisper warm-up failed: {e}")

    def _make_stt_callback(self):
        """Create callback for STT results to UI."""
        async def callback(text: str, utterance: int):
            queues.emit({"event": "stt", "text": text, "utterance": utterance})
        return callback
    
    def _make_llm_callback(self):
        """Create callback for LLM responses to UI."""
        async def callback(text: str):
            queues.emit({"event": "llm", "text": text})
        return callback

    async def reset_agent_memory(self):
        """Called when a new call starts to clear history."""
        if self.llm and hasattr(self.llm, "reset_state"):
            self.llm.reset_state()

    async def stop_services(self):
        logger.debug("Shutting down AI Services...")
        queues.generation += 1  # drop anything still in flight
        for task in self.tasks:
            task.cancel()
        
        if self.tasks:
            await asyncio.gather(*self.tasks, return_exceptions=True)

        await async_engine.dispose()