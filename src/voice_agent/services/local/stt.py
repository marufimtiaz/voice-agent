import asyncio
import os
import time
import numpy as np
from typing import Any, Optional, Callable, Awaitable
from faster_whisper import WhisperModel

from voice_agent.services.base import BaseService
from voice_agent.config import settings
from voice_agent.core.queue_manager import AudioChunk, queues
from voice_agent.services.local.whisper_gate import WhisperGate

class STTService(BaseService):
    def __init__(
        self, 
        input_queue: asyncio.Queue, 
        output_queue: asyncio.Queue,
        ui_callback: Optional[Callable[[str, int], Awaitable[None]]] = None,
        model: Any = None,
        gate: Optional[WhisperGate] = None,
    ):
        super().__init__(name="STT")
        self.input_queue = input_queue
        self.output_queue = output_queue
        self.ui_callback = ui_callback
        # Shared with the live-preview pass, so this final always goes first.
        self.gate = gate
        
        # --- CONFIGURATION ---
        # "tiny.en" is fastest (instant). "base.en" is smarter but slower.
        # "small.en" is the smartest you can run on CPU reasonably.
        self.model_size = settings.WHISPER_MODEL # e.g., "base.en"
        
        if model is None:
            # Define where to save the model locally
            project_root = os.getcwd()
            model_dir = os.path.join(project_root, "models", "whisper")
            os.makedirs(model_dir, exist_ok=True)

            self.logger.debug(f"Loading Whisper model '{self.model_size}'...")

            # Load the model
            # device="auto" checks for CUDA (NVIDIA) -> CPU
            # compute_type="int8" is best for CPU speed
            model = WhisperModel(
                self.model_size,
                device="auto",
                compute_type="int8",
                download_root=model_dir
            )
            self.logger.debug("Whisper Model Loaded.")
        self.model = model

    async def process(self):
        loop = asyncio.get_running_loop()
        
        while self.is_running:
            # Get speech audio from VAD
            chunk: AudioChunk = await self.input_queue.get()
            if chunk.call_id != queues.call_id:
                self.logger.debug("Skipping speech from a call that has ended.")
                self.input_queue.task_done()
                continue
            start_time = time.perf_counter()
            
            # Run transcription in a separate thread to avoid blocking the event loop
            # This is critical for keeping audio input smooth
            if self.gate:
                async with self.gate.final():
                    text = await loop.run_in_executor(None, self._transcribe, chunk.data)
            else:
                text = await loop.run_in_executor(None, self._transcribe, chunk.data)
            duration_ms = (time.perf_counter() - start_time) * 1000
            
            if chunk.call_id != queues.call_id:
                # The caller hung up (and maybe the next one connected) while Whisper
                # was busy: these are the last caller's words, not this one's.
                self.logger.debug("Dropping a transcript from a call that has ended.")
            elif text:
                # The words themselves can hold the caller's name and phone number,
                # so they only go to the debug log.
                self.logger.info(f"STT Result ({duration_ms:.1f} ms, {len(text)} chars)")
                self.logger.debug(f"STT text: {text!r}")
                await self.output_queue.put(text)
                queues.emit({"event": "timing", "stage": "stt", "ms": round(duration_ms)})
                if self.ui_callback:
                    await self.ui_callback(text, chunk.utterance)
            else:
                self.logger.debug(f"STT Empty ({duration_ms:.1f} ms)")
                # Nothing was said after all: the page drops its live draft.
                queues.emit({"event": "partial", "utterance": chunk.utterance, "done": True})
            
            self.input_queue.task_done()

    def _transcribe(self, audio_data: np.ndarray) -> str:
        """
        Blocking function that runs inside the thread executor.
        """
        # Faster-Whisper expects audio as a float32 NumPy array (which we have)
        # beam_size=1 is "Greedy Decode" -> Faster, slightly less accurate.
        # beam_size=5 is standard -> Slower, more accurate.
        segments, info = self.model.transcribe(
            audio_data, 
            beam_size=1, 
            language="en",
            vad_filter=False # We already did VAD!
        )
        
        # Combine all segments into one string
        full_text = " ".join([segment.text for segment in segments]).strip()
        return full_text