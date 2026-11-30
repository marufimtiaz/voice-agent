"""scripts/synthetic_call.py finds the Kokoro model where the app does."""
import importlib.util
from pathlib import Path

import pytest

from voice_agent.config import settings

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "synthetic_call.py"


@pytest.fixture
def synthetic_call():
    spec = importlib.util.spec_from_file_location("synthetic_call", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Loaded(Exception):
    """Stops the script once it has asked for the model, before it connects."""


async def test_uses_the_configured_kokoro_paths(synthetic_call, monkeypatch):
    # e.g. KOKORO_MODEL_PATH / KOKORO_VOICES_PATH set in .env
    monkeypatch.setattr(settings, "KOKORO_MODEL_PATH", "/elsewhere/kokoro.onnx")
    monkeypatch.setattr(settings, "KOKORO_VOICES_PATH", "/elsewhere/voices.bin")
    asked_for = []

    def fake_kokoro(model_path, voices_path):
        asked_for.append((model_path, voices_path))
        raise Loaded

    monkeypatch.setattr(synthetic_call, "Kokoro", fake_kokoro)

    with pytest.raises(Loaded):
        await synthetic_call.run(port=0, interrupt_after=1.5, timeout=1.0)

    assert asked_for == [("/elsewhere/kokoro.onnx", "/elsewhere/voices.bin")]
