from abc import ABC, abstractmethod
from voice_agent.services.base import BaseService

class STTInterface(BaseService, ABC):
    """Both Whisper (Local) and Google (Cloud) must follow this."""
    pass

class LLMInterface(BaseService, ABC):
    """Both Ollama (Local) and OpenRouter (Cloud) must follow this."""
    pass

class TTSInterface(BaseService, ABC):
    """Both Kokoro (Local) and Deepgram (Cloud) must follow this."""
    pass