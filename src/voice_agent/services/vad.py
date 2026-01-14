import asyncio
import os
import torch
import numpy as np
from typing import Any
from voice_agent.services.base import BaseService
from voice_agent.config import settings
from voice_agent.core.queue_manager import AudioChunk, queues

class VADService(BaseService):
    def __init__(self, input_queue: asyncio.Queue, output_queue: asyncio.Queue):
        super().__init__(name="VAD")
        self.input_queue = input_queue
        self.output_queue = output_queue
        
        # Accumulators
        self.speech_buffer = []      # Holds confirmed speech frames for STT
        self.raw_buffer = np.array([], dtype=np.float32) # Holds incoming raw audio bytes
        
        # Load Model
        project_root = os.getcwd()
        local_hub_dir = os.path.join(project_root, "models", "hub")
        torch.hub.set_dir(local_hub_dir)
        
        result: Any = torch.hub.load(
            repo_or_dir='snakers4/silero-vad',
            model='silero_vad',
            force_reload=False,
            onnx=False,
            trust_repo=True
        )
        self.model, utils = result
        
        self.threshold = 0.5
        # Silero VAD Window Size (512 for 16k, 256 for 8k)
        self.window_size = 512 if settings.SAMPLE_RATE == 16000 else 256

    async def process(self):
        self.logger.info(f"VAD Active. Window Size: {self.window_size}")
        
        while self.is_running:
            chunk: AudioChunk = await self.input_queue.get()
            
            # 1. Add new data to the raw buffer
            self.raw_buffer = np.concatenate((self.raw_buffer, chunk.data))
            
            # 2. Process in chunks of 'window_size' (e.g. 512)
            while len(self.raw_buffer) >= self.window_size:
                # Extract exactly 512 samples
                window = self.raw_buffer[:self.window_size]
                self.raw_buffer = self.raw_buffer[self.window_size:]
                
                # Run Model
                audio_tensor = torch.from_numpy(window)
                with torch.no_grad():
                    speech_prob = self.model(audio_tensor, settings.SAMPLE_RATE).item()
                
                # --- SPEECH LOGIC (Per Window) ---
                if speech_prob > self.threshold:
                    # A. Barge-In Check
                    if queues.is_agent_speaking:
                        self.logger.info(f"Interrupt! (Prob: {speech_prob:.2f})")
                        queues.interrupt_signal.set()
                        queues.clear_audio_output()
                        queues.is_agent_speaking = False
                    
                    # B. Collect Speech
                    self.speech_buffer.append(window)
                    
                else:
                    # C. Silence Detected -> Flush Speech Buffer
                    if len(self.speech_buffer) > 0:
                        full_speech = np.concatenate(self.speech_buffer)
                        duration = len(full_speech) / settings.SAMPLE_RATE
                        
                        # Minimum speech duration (0.3s) to avoid clicks
                        if duration > 0.3:
                            # self.logger.info(f"Sent Speech: {duration:.2f}s")
                            await self.output_queue.put(AudioChunk(
                                data=full_speech,
                                sample_rate=settings.SAMPLE_RATE
                            ))
                        
                        self.speech_buffer = []

            self.input_queue.task_done()