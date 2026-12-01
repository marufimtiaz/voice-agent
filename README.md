# Voice Agent

A real-time hospital receptionist voice agent built with FastAPI. It listens in the browser, detects speech, transcribes it locally, sends the text to either Ollama or OpenRouter, speaks the response with Kokoro, and stores appointment data in SQLite.

The agent can check doctor availability, list doctors and schedules, book appointments, list a patient's appointments, and cancel or reschedule appointments.

## How it works

```text
Browser microphone
    -> WebSocket (/media-stream)
    -> Silero VAD
    -> faster-whisper STT
    -> Ollama or OpenRouter LLM
    -> appointment tools + SQLite
    -> Kokoro TTS
    -> WebSocket audio + conversation transcript
```

Speech recognition, voice activity detection, and speech synthesis always run locally. `MODE` only selects whether the LLM uses Ollama (`LOCAL`) or OpenRouter (`CLOUD`).

## Requirements

- Python 3.13 (the version is pinned in `.python-version`)
- [uv](https://docs.astral.sh/uv/getting-started/installation/)
- Kokoro v1.0 model and voice files
- For local LLM mode: [Ollama](https://ollama.com/) and a tool-capable chat model
- A browser with microphone access; microphone capture requires `localhost` or HTTPS
- Internet access on the first run so Silero VAD and faster-whisper can download their model files

Some platforms also need the system packages for PortAudio and eSpeak NG to install or run the audio dependencies. Package names vary by operating system.

## Setup

1. Install the Python dependencies:

   ```bash
   uv sync --frozen
   ```

2. Download `kokoro-v1.0.onnx` and `voices-v1.0.bin` from the [Kokoro ONNX v1.0 release](https://github.com/thewh1teagle/kokoro-onnx/releases/tag/model-files-v1.0), then place them here:

   ```text
   models/
   `-- kokoro/
       |-- kokoro-v1.0.onnx
       `-- voices-v1.0.bin
   ```

3. Create a `.env` file. For the default local mode:

   ```dotenv
   MODE=LOCAL
   OLLAMA_MODEL=gpt-oss:20b-cloud
   ```

   Make sure Ollama is running and the configured model is available. For example, to use the fully local 20B model instead:

   ```bash
   ollama pull gpt-oss:20b
   ```

   ```dotenv
   MODE=LOCAL
   OLLAMA_MODEL=gpt-oss:20b
   ```

   To use OpenRouter for the LLM:

   ```dotenv
   MODE=CLOUD
   OPENROUTER_API_KEY=your_api_key
   OPENROUTER_MODEL=openai/gpt-oss-120b
   ```

## Run the browser app

Start the FastAPI development server from the repository root:

```bash
uv run fastapi dev src/voice_agent/main.py
```

Open <http://127.0.0.1:8000>, allow microphone access, and press **Start call**.

The call page is a single screen for the St. Brigid's front desk:

- **Call monitor.** Two live waveforms, one for the caller (green) and one for the agent (blue), drawn from the real microphone and playback audio. Beside them are readouts of measured timings: time to transcribe, time to answer, and time to stop when the caller cuts the agent off. A fourth readout, **echo removed**, belongs to the echo canceller switch below.
- **Echo canceller switch.** On laptop or phone speakers the microphone also picks up the agent's own voice, which the server would otherwise hear as the caller talking over it. The switch picks what removes that echo, and can be flipped before or during a call:
  - **Our echo canceller** (the default) is the project's own adaptive filter and residual-echo suppressor (`static/js/dsp.js`), run in the capture worklet against the audio the page is playing. The browser's built-in echo cancellation is turned off in this mode so the two don't fight. The **echo removed** readout shows how many dB of echo the filter takes out of the microphone signal while the agent talks (its echo return loss enhancement, measured before the suppressor). It climbs over the first few seconds of agent speech as the filter learns the room, and shows a dash when there is nothing to measure: before the agent speaks, about a second after it stops, and while the caller talks over it.
  - **Browser's echo canceller** uses the browser's built-in one instead. The browser doesn't say how much echo it removes, so the readout shows a dash.

  Try the browser's if the agent keeps cutting itself off while you are quiet, or the readout stays at a few dB. Go back to ours if the browser's muffles or cuts off your voice when you talk over the agent. With headphones there is little echo and either works.
- **Typing box.** Your words appear here as you speak, as live text that firms up while you talk. What the agent acts on is the final transcript, sent when you pause; the live text is only a preview, and it turns itself off for the call if the machine is too slow to keep up. Set `LIVE_TRANSCRIPT=false` to switch it off.
- **Conversation.** The transcript as it happens, with tool calls such as availability checks shown inline.
- **Appointment book.** The day's schedule in 15-minute slots for each doctor. Slots the agent is checking are highlighted, and a slot booked during the call shows as "booked now". The page only ever receives the caller's own appointment details; other patients' details are never sent to the browser.

Errors are shown in the page rather than in dialogs.

Only one WebSocket call can be active at a time. Additional connections are closed with a `Line Busy` response.

For a production-style server, run:

```bash
uv run uvicorn voice_agent.main:app --host 0.0.0.0 --port 8000
```

If the app is exposed outside the local machine, serve it over HTTPS so browsers permit microphone access.

iPhone Safari only allows the microphone on HTTPS pages, so a plain `http://` address on your LAN will not work. Either run uvicorn with a local certificate (for example one made with [mkcert](https://github.com/FiloSottile/mkcert)):

```fish
uv run uvicorn voice_agent.main:app --host 0.0.0.0 --port 8443 --ssl-keyfile key.pem --ssl-certfile cert.pem
```

or put the app behind an HTTPS tunnel.

## Tests

```fish
uv run pytest -q
node --test tests/js/
```

The JavaScript tests use only Node's built-in test runner; there are no Node dependencies to install.

`scripts/synthetic_call.py` is an end-to-end check against a running server. It voices two caller lines with Kokoro, streams them over the WebSocket, interrupts the first answer, and exits non-zero if the events the browser relies on do not all arrive. It makes real LLM calls, so with `MODE=CLOUD` it costs a few cents of OpenRouter usage.

```fish
uv run uvicorn voice_agent.main:app --port 8799   # in one terminal
uv run python scripts/synthetic_call.py --port 8799   # in another
```

## Run the text-only CLI

The CLI exercises the local Ollama agent and appointment tools without loading VAD, Whisper, or Kokoro:

```bash
uv run python scripts/cli_chat.py
```

Enter `db` to inspect booked appointments and `quit` or `exit` to stop. The CLI always uses `LocalLLMService`, regardless of `MODE`.

## Configuration

Settings are loaded from `.env` by `src/voice_agent/config.py`.

| Variable | Default | Purpose |
| --- | --- | --- |
| `MODE` | `LOCAL` | Selects `LOCAL` (Ollama) or `CLOUD` (OpenRouter) for the LLM. |
| `OLLAMA_MODEL` | `gpt-oss:20b-cloud` | Ollama model used in local mode. |
| `OPENROUTER_API_KEY` | empty | OpenRouter API key required in cloud mode. |
| `OPENROUTER_MODEL` | `openai/gpt-oss-120b` | OpenRouter model used in cloud mode. |
| `WHISPER_MODEL` | `base.en` | faster-whisper model name. |
| `KOKORO_MODEL_PATH` | `models/kokoro/kokoro-v1.0.onnx` | Path to the Kokoro ONNX model. |
| `KOKORO_VOICES_PATH` | `models/kokoro/voices-v1.0.bin` | Path to the Kokoro voices file. |
| `DATABASE_URL` | `sqlite+aiosqlite:///.../hospital.db` | SQLAlchemy-compatible async database URL. |
| `SEED_DB` | `true` | Seeds the default doctors and schedules when the database is empty. |
| `SAMPLE_RATE` | `16000` | Input and WebSocket output sample rate. Keep this at 16 kHz unless the browser client is updated too. |
| `OUTPUT_SAMPLE_RATE` | `24000` | Configured device-output rate; WebSocket output is resampled to `SAMPLE_RATE`. |
| `CHANNELS` | `1` | Audio channel count for device input. |
| `BLOCK_SIZE` | `512` | Audio input frames per buffer. |
| `LIVE_TRANSCRIPT` | `true` | Shows the caller's words in the typing box while they speak. Only a preview: the agent acts on the final transcript, which is no later than without it. |
| `PARTIAL_INTERVAL_SECONDS` | `0.5` | How often, while the caller speaks, the live transcript is refreshed. |

`IO_MODE` and `OLLAMA_URL` are currently defined in settings but are not wired into the active browser or CLI runtime paths.

## Data and downloaded models

On startup, the app creates `hospital.db` and, by default, seeds three doctors with weekly schedules. The database, `.env`, and downloaded model directories are ignored by Git.

The first voice run downloads and caches:

- Silero VAD under `models/hub/`
- faster-whisper under `models/whisper/`

Delete `hospital.db` to start with a fresh database. It will be recreated and seeded on the next startup while `SEED_DB=true`.

## Project layout

```text
src/voice_agent/
|-- api/websocket.py       # Browser audio and transcript WebSocket
|-- core/                  # Lifecycle, queues, database, models, and seed data
|-- services/
|   |-- cloud/llm.py       # OpenRouter LLM
|   |-- local/             # Ollama LLM, faster-whisper STT, and Kokoro TTS
|   |-- tools.py           # Appointment tool schemas and implementations
|   `-- vad.py             # Silero voice activity detection and interruption
|-- static/                # Call page: index.html, app.css, js/ (ES modules, no build step)
`-- main.py                # FastAPI application

scripts/cli_chat.py        # Text-only local agent runner
scripts/synthetic_call.py  # End-to-end check against a running server
tests/js/                  # Browser module tests (node --test)
```
