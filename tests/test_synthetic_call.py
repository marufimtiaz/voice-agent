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


# --- The latency comparison must compare partials on against partials off ---------

def test_partials_check_passes_when_on_sent_partials_every_line_and_off_none(synthetic_call):
    checks = synthetic_call.partials_check(on=[3, 4, 2], off=[0, 0, 0])

    assert checks and all(checks.values())


def test_partials_check_fails_when_on_sent_no_partials(synthetic_call):
    checks = synthetic_call.partials_check(on=[0, 0, 0], off=[0, 0, 0])

    assert not all(checks.values())


def test_partials_check_fails_when_partials_stopped_part_way(synthetic_call):
    # A slow pass turns partials off for the rest of the call: the later lines then
    # compare off against off.
    checks = synthetic_call.partials_check(on=[3, 0, 0], off=[0, 0, 0])

    assert not all(checks.values())


def test_partials_check_fails_when_off_sent_partials(synthetic_call):
    checks = synthetic_call.partials_check(on=[3, 4, 2], off=[0, 1, 0])

    assert not all(checks.values())


def test_compare_latency_needs_port_off(synthetic_call, monkeypatch):
    monkeypatch.setattr(synthetic_call.sys, "argv",
                        ["synthetic_call.py", "--port", "8799", "--compare-latency"])

    with pytest.raises(SystemExit) as exit_:
        synthetic_call.main()

    assert exit_.value.code == 2  # argparse's usage error, before any model loads
