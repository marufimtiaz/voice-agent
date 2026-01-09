import asyncio
import sounddevice as sd
import numpy as np

from voice_agent.config import Settings
from voice_agent.services.base import BaseService
from voice_agent.utils.audio import resample_audio
from voice_agent.core.queue_manager import AudioChunk, queues

class AudioOutputService(BaseService):
    def __init__(self, input_queue: asyncio.Queue):
        super().__init__(name="AudioOutput")
        self.input_queue = input_queue
        settings = Settings()
        self.output_sample_rate = settings.OUTPUT_SAMPLE_RATE  # Target rate for Kokoro

    async def process(self):
        stream = sd.OutputStream(
            samplerate=self.output_sample_rate,
            channels=1,
            dtype='float32'
        )
        
        with stream:
            self.logger.info(f"Speaker Active ({self.output_sample_rate}Hz)")
            while self.is_running:
                chunk: AudioChunk = await self.input_queue.get()
                
                if len(chunk.data) > 0:
                    # 1. TELL THE SYSTEM: "I AM SPEAKING"
                    queues.is_agent_speaking = True
                    
                    # ... (resampling logic) ...
                    if chunk.sample_rate != self.output_sample_rate:
                        audio_data = resample_audio(chunk.data, chunk.sample_rate, self.output_sample_rate)
                    else:
                        audio_data = chunk.data

                    stream.write(audio_data)
                    
                    # 2. FINISHED SPEAKING
                    queues.is_agent_speaking = False
                
                self.input_queue.task_done()