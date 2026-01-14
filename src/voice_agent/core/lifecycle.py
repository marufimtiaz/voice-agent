import asyncio
from voice_agent.core.logger import get_logger  # <--- Use your logger
from voice_agent.core.queue_manager import queues
from voice_agent.services.vad import VADService
from voice_agent.services.local.stt import STTService
from voice_agent.services.cloud.llm import CloudLLMService
from voice_agent.services.local.tts import TTSService

logger = get_logger("Lifecycle")

class ServiceManager:
    def __init__(self):
        self.tasks = []

    async def start_services(self):
        logger.info("Starting AI Services...")
        
        # Reset Queues
        queues.clear_audio_output()
        queues.interrupt_signal.clear()
        
        # Instantiate
        vad = VADService(queues.audio_input, queues.transcribe)
        stt = STTService(queues.transcribe, queues.llm_input)
        llm = CloudLLMService(queues.llm_input, queues.tts_input)
        tts = TTSService(queues.tts_input, queues.audio_output)
        
        # Start Background Tasks
        self.tasks = [
            asyncio.create_task(vad.start(), name="VAD"),
            asyncio.create_task(stt.start(), name="STT"),
            asyncio.create_task(llm.start(), name="LLM"),
            asyncio.create_task(tts.start(), name="TTS"),
        ]

    async def stop_services(self):
        logger.info("Shutting down AI Services...")
        queues.interrupt_signal.set()
        for task in self.tasks:
            task.cancel()
        
        # Wait for them to finish cleanly
        if self.tasks:
            await asyncio.gather(*self.tasks, return_exceptions=True)