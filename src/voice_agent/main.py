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

# Mount Static Files (Frontend)
app.mount("/static", StaticFiles(directory="src/voice_agent/static"), name="static")

@app.get("/")
async def get_phone_ui():
    return FileResponse("src/voice_agent/static/index.html")

# WebSocket Route
@app.websocket("/media-stream")
async def handle_media_stream(websocket: WebSocket):
    await connection_manager.handle_connection(websocket)