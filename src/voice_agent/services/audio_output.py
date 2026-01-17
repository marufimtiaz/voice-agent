import asyncio
import sounddevice as sd

from voice_agent.services.base import BaseService
from voice_agent.core.queue_manager import AudioChunk, queues
from voice_agent.utils.audio import resample_audio 
from voice_agent.config import settings

class AudioOutputService(BaseService):
    def __init__(self, input_queue: asyncio.Queue):
        super().__init__(name="AudioOutput")
        self.input_queue = input_queue
        # Default device output rate (usually 44100 or 48000)
        self.output_sample_rate = settings.OUTPUT_SAMPLE_RATE
    async def process(self):
        stream = sd.OutputStream(
            samplerate=self.output_sample_rate,
            channels=1,
            dtype='float32'
        )
        
        with stream:
            self.logger.debug(f"Speaker Active ({self.output_sample_rate}Hz)")
            while self.is_running:
                try:
                    # 1. Wait for data (with timeout so we can check is_running)
                    chunk: AudioChunk = await asyncio.wait_for(
                        self.input_queue.get(), 
                        timeout=0.5
                    )
                except asyncio.TimeoutError:
                    continue

                if len(chunk.data) > 0:
                    queues.is_agent_speaking = True
                    
                    # Resample if needed
                    if chunk.sample_rate != self.output_sample_rate:
                        audio_data = resample_audio(chunk.data, chunk.sample_rate, self.output_sample_rate)
                    else:
                        audio_data = chunk.data

                    # ---MICRO-CHUNKING ---
                    # Instead of stream.write(all_data), we send small blocks.
                    # 2048 frames @ 24kHz is about 0.08 seconds of audio.
                    block_size = 2048
                    
                    try:
                        for i in range(0, len(audio_data), block_size):
                            # CHECK FOR INTERRUPT
                            if queues.interrupt_signal.is_set():
                                self.logger.debug("Playback Interrupted")
                                stream.stop() # Stop hardware immediately
                                queues.interrupt_signal.clear() # Reset signal
                                break # Break the inner loop (stop current sentence)
                                
                            await asyncio.sleep(0)
                            
                            # Write the slice
                            slice_data = audio_data[i : i + block_size]
                            stream.write(slice_data)
                    except asyncio.CancelledError:
                        # If we get cancelled mid-sentence, stop immediately
                        self.logger.debug("Speaker Interrupted (Shutdown)")
                        stream.stop()
                        raise # Re-raise to let the task die
                        
                    queues.is_agent_speaking = False
                
                self.input_queue.task_done()