import asyncio
import os
import time
import soundfile as sf
import numpy as np
from kokoro_onnx import Kokoro

from voice_agent.services.base import BaseService
from voice_agent.config import settings
from voice_agent.core.queue_manager import AudioChunk, queues

class TTSService(BaseService):
    def __init__(self, input_queue: asyncio.Queue, output_queue: asyncio.Queue):
        super().__init__(name="TTS")
        self.input_queue = input_queue
        self.output_queue = output_queue
        
        # --- PATH SETUP ---
        project_root = os.getcwd()
        # Hardcoded fallback for safety if you didn't update config.py
        model_rel = getattr(settings, "KOKORO_MODEL_PATH", "models/kokoro/kokoro-v1.0.onnx")
        voices_rel = getattr(settings, "KOKORO_VOICES_PATH", "models/kokoro/voices-v1.0.bin")
        
        model_path = os.path.join(project_root, model_rel)
        voices_path = os.path.join(project_root, voices_rel)
        
        # Validation
        if not os.path.exists(model_path):
            self.logger.error(f"Missing Model: {model_path}")
            raise FileNotFoundError(f"Download kokoro-v1.0.onnx to {model_path}")
            
        if not os.path.exists(voices_path):
            self.logger.error(f"Missing Voices: {voices_path}")
            raise FileNotFoundError(f"Download voices-v1.0.bin to {voices_path}")

        # Load Kokoro (v1.0 supports the .bin file automatically)
        self.logger.debug("Loading Kokoro v1.0...")
        self.kokoro = Kokoro(model_path, voices_path)
        
        # v1.0 Voice Names: 'af_sarah', 'af_bella', 'am_adam', etc.
        self.voice_id = "af_sarah" 
        self.logger.debug(f"TTS Service Ready. Voice: {self.voice_id}")

    async def process(self):
        loop = asyncio.get_running_loop()
        
        while self.is_running:
            text = await self.input_queue.get()
            
            if len(text) < 2:
                self.input_queue.task_done()
                continue
            self.logger.debug(f"TTS Input: {text[:120]}")
            # If the caller interrupts while this is synthesising, the audio is stale.
            generation = queues.generation
                
            # Run generation in thread. While it runs the live transcript holds off
            # (it would compete for the CPU and could delay the final transcript).
            start_time = time.perf_counter()
            queues.tts_synthesizing += 1
            try:
                audio, sample_rate = await loop.run_in_executor(None, self._generate, text)
            finally:
                queues.tts_synthesizing -= 1
            duration_ms = (time.perf_counter() - start_time) * 1000
            
            if audio is not None:
                chunk = AudioChunk(data=audio, sample_rate=sample_rate, generation=generation)
                
                await self.output_queue.put(chunk)
                self.logger.debug(f"TTS Generated ({duration_ms:.1f} ms, {len(audio)} samples)")
            else:
                self.logger.error(f"TTS Generation Failed ({duration_ms:.1f} ms)")
            
            self.input_queue.task_done()

    def _generate(self, text: str):
        try:
            samples, sample_rate = self.kokoro.create(
                text, 
                voice=self.voice_id, 
                speed=1.0, 
                lang="en-us"
            )
            return samples, sample_rate
        except Exception as e:
            self.logger.error(f"TTS Error: {e}")
            return None, 0