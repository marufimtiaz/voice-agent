from pathlib import Path
from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parents[2]
DEFAULT_DB_PATH = BASE_DIR / "hospital.db"

class Settings(BaseSettings):

    MODE: str = "LOCAL"           # "LOCAL" or "CLOUD" (Brain)
    IO_MODE: str = "WEBSOCKET"    # "DEVICE" (Mic/Speaker) or "WEBSOCKET" (Phone/Twilio)

    OPENROUTER_API_KEY: str = "" # Default to empty string
    OPENROUTER_MODEL: str = "openai/gpt-oss-120b"
    # A caller won't wait out the SDK defaults (10 minutes, 2 retries): give up
    # quickly and say sorry instead. The read timeout is per streamed chunk.
    LLM_CONNECT_TIMEOUT_SECONDS: float = 5.0
    LLM_READ_TIMEOUT_SECONDS: float = 15.0
    LLM_MAX_RETRIES: int = 1

    # Audio Settings
    SAMPLE_RATE: int = 16000  # 16kHz is standard for Whisper/VAD
    OUTPUT_SAMPLE_RATE: int = 24000  # 24kHz for better TTS quality
    CHANNELS: int = 1
    BLOCK_SIZE: int = 512     # Number of frames per buffer
    
    # AI Settings
    OLLAMA_URL: str = "http://localhost:11434"
    OLLAMA_MODEL: str = "gpt-oss:20b-cloud"
    WHISPER_MODEL: str = "base.en"
    
    # Paths
    KOKORO_MODEL_PATH: str = "models/kokoro/kokoro-v1.0.onnx"
    KOKORO_VOICES_PATH: str = "models/kokoro/voices-v1.0.bin"
    
    # DB
    DATABASE_URL: str = f"sqlite+aiosqlite:///{DEFAULT_DB_PATH.as_posix()}"
    SEED_DB: bool = True

    # The line (/media-stream)
    # Pages on other sites may open it too: comma-separated origins, e.g.
    # "https://kiosk.example.com". The app's own page (same host) always may.
    ALLOWED_ORIGINS: str = ""
    # Hang up on a client that has sent no audio for this long. The page streams
    # mic frames all the time, silence included, so a caller who pauses is safe.
    CALL_IDLE_TIMEOUT_SECONDS: float = 60.0

    # Live transcript: show the caller's words in the typing box while they speak.
    # The VAD offers a snapshot of the utterance every PARTIAL_INTERVAL_SECONDS of
    # new audio; only the final whole-utterance transcript is ever acted on.
    LIVE_TRANSCRIPT: bool = True
    PARTIAL_INTERVAL_SECONDS: float = 0.5

    model_config = SettingsConfigDict(env_file=".env")

settings = Settings()