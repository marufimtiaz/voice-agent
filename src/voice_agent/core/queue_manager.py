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

    is_agent_speaking: bool = False

queues = QueueManager()