import asyncio
import os
import time
import torch
import numpy as np
from typing import Any, Optional
from voice_agent.services.base import BaseService
from voice_agent.config import settings
from voice_agent.core.queue_manager import AudioChunk, Snapshot, UtteranceEnd, queues

class VADService(BaseService):
    # Speech over the agent must last this long to cut it off, so a cough or an
    # "mm-hm" doesn't.
    BARGE_IN_SECONDS = 0.25
    # No live-transcript snapshots past this much utterance audio: re-transcribing
    # it all every half second would cost too much.
    PARTIAL_MAX_SECONDS = 25
    # How long to wait before deciding the user is finished: 0.6 s is a good balance
    # for conversational pacing. The live transcript's hard limit on a pass is this.
    SILENCE_THRESHOLD_SECONDS = 0.6

    def __init__(self, input_queue: asyncio.Queue, output_queue: asyncio.Queue, model: Any = None):
        super().__init__(name="VAD")
        self.input_queue = input_queue
        self.output_queue = output_queue
        
        # Accumulators
        self.speech_buffer = []      
        self.raw_buffer = np.array([], dtype=np.float32) 
        
        # --- Silence Logic ---
        self.silence_threshold_seconds = self.SILENCE_THRESHOLD_SECONDS
        self.current_silence_windows = 0
        self.speech_windows = 0              # speech windows in the current segment
        self.started_over_agent = False      # segment began while the agent was talking
        self.over_agent_onset: Optional[float] = None  # monotonic time of the first speech heard over the agent
        self.barged_in = False               # this segment has interrupted the agent
        self.utterance = 0                   # number of the current/last utterance; never reset
        self.samples_since_snapshot = 0      # utterance audio added since the last snapshot
        self.call_id = queues.call_id        # the call the state above belongs to
        
        if model is None:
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
            model, _utils = result
        self.model = model
        self.threshold = 0.5
        
        # Window Calculation
        self.window_size = self.window_size_samples()

        # How many silent windows equal 0.6 seconds
        # Window Duration = 512 / 16000 = 0.032s (32ms)
        # Limit = int(0.6 / 0.032) = 18 windows
        window_duration = self.window_size / settings.SAMPLE_RATE
        self.max_silence_windows = self.max_silence_windows_for(self.silence_threshold_seconds)
        self.barge_in_windows = max(1, round(self.BARGE_IN_SECONDS / window_duration))

    @staticmethod
    def window_size_samples() -> int:
        return 512 if settings.SAMPLE_RATE == 16000 else 256

    @classmethod
    def max_silence_windows_for(cls, silence_seconds: float) -> int:
        return int(silence_seconds / (cls.window_size_samples() / settings.SAMPLE_RATE))

    @classmethod
    def end_of_turn_budget_seconds(cls) -> float:
        """Real time between the first silent window (which clears the preview
        snapshot slot) and the final being queued, after max_silence_windows
        windows: 18 windows x 0.032 s = 0.576 s, a little under the 0.6 s setting."""
        window_duration = cls.window_size_samples() / settings.SAMPLE_RATE
        return cls.max_silence_windows_for(cls.SILENCE_THRESHOLD_SECONDS) * window_duration

    def reset(self) -> None:
        """Forget everything heard so far, for a new call.

        Without this, the last words of a caller who hung up mid-sentence stay in
        the buffer, and the next caller's first silence would finish the segment
        and send them to STT as the new caller's turn."""
        self.speech_buffer = []
        self.raw_buffer = np.array([], dtype=np.float32)
        self.current_silence_windows = 0
        self.speech_windows = 0
        self.started_over_agent = False
        self.over_agent_onset = None
        self.barged_in = False
        self.samples_since_snapshot = 0
        # Silero keeps context from earlier windows; it mustn't carry over either.
        if hasattr(self.model, "reset_states"):
            self.model.reset_states()
        self.call_id = queues.call_id

    async def process(self):
        self.logger.debug(f"VAD Active. Pause Limit: {self.silence_threshold_seconds}s")
        
        while self.is_running:
            chunk: AudioChunk = await self.input_queue.get()
            start_time = time.perf_counter()

            # A call has ended (or a new one started) since the last audio:
            # whatever was half-heard belongs to that call, not this one.
            if queues.call_id != self.call_id:
                self.reset()
            
            # 1. Add to raw buffer
            self.raw_buffer = np.concatenate((self.raw_buffer, chunk.data))
            
            # 2. Process windows
            while len(self.raw_buffer) >= self.window_size:
                window = self.raw_buffer[:self.window_size]
                self.raw_buffer = self.raw_buffer[self.window_size:]
                
                audio_tensor = torch.from_numpy(window)
                with torch.no_grad():
                    speech_prob = self.model(audio_tensor, settings.SAMPLE_RATE).item()
                
                # --- SPEECH DETECTED ---
                if speech_prob > self.threshold:
                    # Reset silence counter because user is talking
                    self.current_silence_windows = 0
                    if not self.speech_buffer:
                        self.started_over_agent = queues.is_agent_speaking
                        self.utterance += 1
                    self.speech_windows += 1
                    now = time.monotonic()
                    if queues.is_agent_speaking and self.over_agent_onset is None:
                        self.over_agent_onset = now

                    # Barge-in: the caller has kept talking over the agent.
                    if (self.over_agent_onset is not None and queues.is_agent_speaking
                            and self.speech_windows >= self.barge_in_windows):
                        self.logger.debug(f"⚡ Interrupt! (Prob: {speech_prob:.2f})")
                        self.barged_in = True
                        await queues.interrupt(round((now - self.over_agent_onset) * 1000))

                    self.speech_buffer.append(window)
                    self.samples_since_snapshot += len(window)
                    self._maybe_snapshot()
                    
                # --- SILENCE DETECTED ---
                else:
                    # Only start counting silence if we have already collected some speech.
                    # (Ignores ambient noise before the user starts talking)
                    if len(self.speech_buffer) > 0:
                        self.current_silence_windows += 1
                        if self.current_silence_windows == 1:
                            # This pause may end the turn: no transcript pass may
                            # start late into it and hold up the final.
                            queues.partial_audio.clear()
                        
                        # We append the silence to the buffer too!
                        # This creates a natural "pause" in the recording sent to STT.
                        self.speech_buffer.append(window)
                        self.samples_since_snapshot += len(window)

                        # CHECK: Have we been silent too long?
                        if self.current_silence_windows > self.max_silence_windows:
                            # Yes, user is done.
                            
                            # Optional: Trim the trailing silence off the end so STT processes faster
                            # We slice off the last 'max_silence_windows' frames
                            cutoff = len(self.speech_buffer) - self.current_silence_windows
                            final_speech = np.concatenate(self.speech_buffer[:cutoff])
                            
                            duration = len(final_speech) / settings.SAMPLE_RATE
                            # Short sound made while the agent talked (and it still is): not a turn.
                            # A quick "yes" overlapping the agent's last words still counts.
                            backchannel = (self.started_over_agent and queues.is_agent_speaking
                                           and self.speech_windows < self.barge_in_windows)
                            final = False
                            if backchannel:
                                self.logger.debug(f"Ignoring {duration:.2f}s of sound over the agent.")
                            elif duration > 0.2: # Min duration filter
                                await self.output_queue.put(AudioChunk(
                                    data=final_speech,
                                    sample_rate=settings.SAMPLE_RATE,
                                    call_id=self.call_id,
                                    utterance=self.utterance,
                                ))
                                final = True
                                elapsed_ms = (time.perf_counter() - start_time) * 1000
                                self.logger.debug(f"VAD Segment ({duration:.2f}s, {elapsed_ms:.1f} ms)")
                            queues.utterance_ends.put_nowait(UtteranceEnd(
                                call_id=self.call_id, utterance=self.utterance, final=final))
                            
                            # Reset
                            self.speech_buffer = []
                            self.current_silence_windows = 0
                            self.speech_windows = 0
                            self.started_over_agent = False
                            self.over_agent_onset = None
                            self.barged_in = False
                            self.samples_since_snapshot = 0

            self.input_queue.task_done()

    def _maybe_snapshot(self) -> None:
        """Offer the live transcript a copy of the utterance so far, every
        PARTIAL_INTERVAL_SECONDS of new audio, once the utterance is a real turn."""
        if not settings.LIVE_TRANSCRIPT:
            return
        if self.samples_since_snapshot < settings.PARTIAL_INTERVAL_SECONDS * settings.SAMPLE_RATE:
            return
        # Speech that began over the agent may be a backchannel ("mm-hm"): wait until
        # it barges in, or until the agent has finished on its own.
        if self.started_over_agent and queues.is_agent_speaking and not self.barged_in:
            return
        buffered = len(self.speech_buffer) * self.window_size
        if buffered > self.PARTIAL_MAX_SECONDS * settings.SAMPLE_RATE:
            return
        queues.partial_audio.put(Snapshot(
            audio=np.concatenate(self.speech_buffer),
            call_id=self.call_id,
            utterance=self.utterance,
        ))
        self.samples_since_snapshot = 0
