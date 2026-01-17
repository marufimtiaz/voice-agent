import asyncio
from dataclasses import dataclass, field
import numpy as np

@dataclass
class AudioChunk:
    data: np.ndarray
    sample_rate: int

@dataclass
class QueueManager:
    # 1. Raw Audio from Mic -> VAD
    audio_input: asyncio.Queue = field(default_factory=asyncio.Queue)
    
    # 2. Speech Segments -> Whisper
    transcribe: asyncio.Queue = field(default_factory=asyncio.Queue)
    
    # 3. Text from Whisper -> LLM
    llm_input: asyncio.Queue = field(default_factory=asyncio.Queue)
    
    # 4. Sentences from LLM -> TTS
    tts_input: asyncio.Queue = field(default_factory=asyncio.Queue)
    
    # 5. Raw Audio from TTS -> Speakers
    audio_output: asyncio.Queue = field(default_factory=asyncio.Queue)

    # 6. STT results for UI
    stt_output: asyncio.Queue = field(default_factory=asyncio.Queue)
    
    # 7. LLM responses for UI
    llm_output: asyncio.Queue = field(default_factory=asyncio.Queue)

    is_agent_speaking: bool = False

    interrupt_signal: asyncio.Event = field(default_factory=asyncio.Event)
    
    def clear_audio_output(self):
        """Empty the speaker queue instantly."""
        while not self.audio_output.empty():
            try:
                self.audio_output.get_nowait()
                self.audio_output.task_done()
            except asyncio.QueueEmpty:
                break

    def clear_all_queues(self):
        """Clear all queues to reset the pipeline."""
        for queue in [self.audio_input, self.transcribe, self.llm_input, 
                     self.tts_input, self.audio_output, self.stt_output, self.llm_output]:
            while not queue.empty():
                try:
                    queue.get_nowait()
                    queue.task_done()
                except asyncio.QueueEmpty:
                    break

queues = QueueManager()