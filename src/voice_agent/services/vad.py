import asyncio
import os
import torch
import numpy as np
from typing import Any
from voice_agent.services.base import BaseService
from voice_agent.config import settings
from voice_agent.core.queue_manager import AudioChunk , queues

class VADService(BaseService):
    def __init__(self, input_queue: asyncio.Queue, output_queue: asyncio.Queue):
        super().__init__(name="VAD")
        self.input_queue = input_queue
        self.output_queue = output_queue
        
        self.vad_buffer = []
        self.speech_buffer = []
        
        # --- LOCAL MODEL SETUP ---
        # 1. Define where you want the model to live inside your project
        #    This creates: voice_agent/models/hub/snakers4_silero-vad_master/...
        project_root = os.getcwd()
        local_hub_dir = os.path.join(project_root, "models", "hub")
        os.makedirs(local_hub_dir, exist_ok=True)
        
        # 2. Tell PyTorch to use this folder
        torch.hub.set_dir(local_hub_dir)
        
        # 3. Load the model
        #    We explicitly type 'result' as Any to silence Pylance
        self.logger.info(f"Loading VAD model to: {local_hub_dir}")
        
        result: Any = torch.hub.load(
            repo_or_dir='snakers4/silero-vad',
            model='silero_vad',
            force_reload=False, # Set True if you ever need to redownload
            onnx=False,
            trust_repo=True
        )
        
        # 4. Unpack safely
        self.model, utils = result
        (self.get_speech_timestamps, _, self.read_audio, _, _) = utils
        
        self.threshold = 0.3  # Adjust sensitivity as needed 

    async def process(self):
        self.logger.info("VAD Model Loaded. Listening for silence...")
        
        while self.is_running:
            chunk: AudioChunk = await self.input_queue.get()

            
            # --- DYNAMIC THRESHOLD LOGIC ---
            if queues.is_agent_speaking:
                # Agent is talking: Be strict. Only loud/clear interruptions pass.
                # You might need to tune this value (0.8 to 0.95)
                current_threshold = 0.8 
            else:
                # Agent is silent: Be sensitive.
                current_threshold = self.threshold
            # -------------------------------

            audio_tensor = torch.from_numpy(chunk.data.copy())
            
            with torch.no_grad():
                speech_prob = self.model(audio_tensor, settings.SAMPLE_RATE).item()
            
            # 1. DEBUG: Calculate Volume Level
            # Print it only if it's somewhat loud (to avoid spamming 0.0000 logs)
            if speech_prob > 0.1 and speech_prob < current_threshold:
                self.logger.debug(f"Sound too low | Volume: {speech_prob:.4f} | Current Threshold: {current_threshold}")

            # Use the dynamic variable 'current_threshold'
            if speech_prob > current_threshold:
                # INTERRUPTION DETECTED (or regular speech)
                self.logger.debug(f"Speech Detected | Volume: {speech_prob:.4f} | Current Threshold: {current_threshold}")
                
                # --- SAFETY CHECK ---
                # If the agent started speaking while this chunk was in the queue, DROP IT.
                if queues.is_agent_speaking:
                    self.logger.info("Barge-In Detected! User interrupted.")
                    self.speech_buffer = [] # Clear any partial sentence
                    self.input_queue.task_done()
                    continue
                
                self.speech_buffer.append(chunk.data)
            else:
                if len(self.speech_buffer) > 0:
                    full_speech = np.concatenate(self.speech_buffer)
                    duration = len(full_speech) / settings.SAMPLE_RATE
                    
                    if duration > 0.2: # slightly lowered threshold for responsiveness
                        self.logger.info(f"Detected Speech: {duration:.2f}s | Volume: {speech_prob:.4f}")
                        await self.output_queue.put(AudioChunk(
                            data=full_speech,
                            sample_rate=settings.SAMPLE_RATE
                        ))
                    
                    self.speech_buffer = []
            
            self.input_queue.task_done()