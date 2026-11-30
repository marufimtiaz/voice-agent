import os
from pathlib import Path

from fastapi import FastAPI, WebSocket
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse
from contextlib import asynccontextmanager

# Import the new separated modules
from voice_agent.core.lifecycle import ServiceManager
from voice_agent.api.websocket import ConnectionManager
from voice_agent.api.schedule import router as schedule_router

# Initialize Managers
service_manager = ServiceManager()
connection_manager = ConnectionManager()
connection_manager.service_manager = service_manager

@asynccontextmanager
async def lifespan(app: FastAPI):
    # 1. Start Brain
    await service_manager.start_services()
    yield
    # 2. Stop Brain
    await connection_manager.shutdown()
    await service_manager.stop_services()

app = FastAPI(lifespan=lifespan)

app.include_router(schedule_router)

# Mount Static Files (Frontend). Resolved from this file, not the working
# directory, so the server can be started from anywhere.
STATIC_DIR = Path(__file__).parent / "static"
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

@app.get("/")
async def get_phone_ui():
    return FileResponse(STATIC_DIR / "index.html")

# WebSocket Route
@app.websocket("/media-stream")
async def handle_media_stream(websocket: WebSocket):
    await connection_manager.handle_connection(websocket)


def run() -> None:
    """Entry point for the `voice-agent` command: serve the app with uvicorn.

    HOST and PORT come from the environment and default to 127.0.0.1:8000.
    """
    import uvicorn

    uvicorn.run(
        "voice_agent.main:app",
        host=os.environ.get("HOST", "127.0.0.1"),
        port=int(os.environ.get("PORT", "8000")),
    )
