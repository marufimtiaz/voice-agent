import asyncio
import sounddevice as sd
import numpy as np

from voice_agent.services.base import BaseService
from voice_agent.config import settings
from voice_agent.core.queue_manager import AudioChunk, queues

class AudioInputService(BaseService):
    def __init__(self, output_queue: asyncio.Queue):
        super().__init__(name="AudioInput")
        self.output_queue = output_queue
        self.loop = None  # Reference to the event loop

    def _callback(self, indata, frames, time, status):
        """
        This runs in a separate thread managed by sounddevice.
        We must use loop.call_soon_threadsafe to put data into the async queue.
        """
        # If the bot is talking, we pretend the mic is dead.
        if queues.is_agent_speaking:
            return
        # --------------------------
        
        if status:
            self.logger.warning(f"Audio Input Status: {status}")
        
        # Make a copy of the array to avoid buffer issues
        audio_data = indata.copy()

        # Create our data object
        chunk = AudioChunk(
            data=audio_data.flatten(),  # Flatten to 1D array
            sample_rate=settings.SAMPLE_RATE
        )
        
        # Push to queue safely
        if self.loop and self.is_running:
            self.loop.call_soon_threadsafe(
                self.output_queue.put_nowait, 
                chunk
            )

    async def process(self):
        self.loop = asyncio.get_running_loop()
        
        # Open the microphone stream
        try:
            with sd.InputStream(
                samplerate=settings.SAMPLE_RATE,
                channels=settings.CHANNELS,
                dtype='float32',
                blocksize=settings.BLOCK_SIZE,
                callback=self._callback
            ):
                self.logger.debug(f"Microphone Active ({settings.SAMPLE_RATE}Hz)")
                
                # Keep the service alive while streaming
                while self.is_running:
                    await asyncio.sleep(0.1)
                    
        except Exception as e:
            self.logger.error(f"Failed to open microphone: {e}")
            raise e