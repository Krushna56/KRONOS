"""
AI Clone — FastAPI Application Entry Point
Phase 3: Social Agents
"""

import sys
import io
import os

# ── Fix: allow running this file directly (e.g. VS Code play button) ──
# Adds the project root (parent of the 'app' folder) to sys.path so that
# `from app.xxx import ...` works whether launched via uvicorn OR directly.
_project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _project_root not in sys.path:
    sys.path.insert(0, _project_root)

# Force UTF-8 stdout and stderr on Windows.
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
elif hasattr(sys.stdout, "buffer"):
    sys.stdout = io.TextIOWrapper(
        sys.stdout.buffer,
        encoding="utf-8",
        errors="replace",
    )

if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
elif hasattr(sys.stderr, "buffer"):
    sys.stderr = io.TextIOWrapper(
        sys.stderr.buffer,
        encoding="utf-8",
        errors="replace",
    )

from pathlib import Path
import asyncio

from contextlib import asynccontextmanager
from fastapi import FastAPI, WebSocket
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse

from app.core.config import settings
from app.core.logger import logger

# Routers
from app.api.routes import health, auth, chat, jobs, memory
from app.api.routes.message_routes import router as message_router
from app.api.routes.social_routes import router as social_router
from app.api.routes.draft_routes import router as draft_router
from app.api.routes.telephony_routes import router as telephony_router
from app.api.routes.robot_routes import router as robot_router
from app.api.routes.calendar_routes import router as calendar_router
from app.api.routes.whatsapp_routes import router as whatsapp_router
from app.api.routes.connections_routes import router as connections_router
from app.api.websocket import ws_routes

# WebSocket connection manager
from app.websocket.manager import manager as ws_manager

# Agent framework
from app.core.dependencies import manager as agent_manager
from app.agents.platforms.discord.agent import DiscordAgent
from app.agents.platforms.gmail.agent import GmailAgent
from app.agents.platforms.linkedin.agent import LinkedInAgent

# Background AI runtime
from app.tasks.runtime import ai_runtime


agent_manager.add(DiscordAgent("discord"))
agent_manager.add(GmailAgent("gmail"))
agent_manager.add(LinkedInAgent("linkedin"))


@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("KRONOS starting up — connecting social agents...")
    runtime_task = asyncio.create_task(ai_runtime())

    await agent_manager.connect_all()
    logger.info("Agent connection sequence completed.")

    from app.services.whatsapp_service import SESSION_DIR, whatsapp_manager
    if SESSION_DIR.exists():
        whatsapp_manager.start_auto_reply()

    async def _boot_notify():
        try:
            await asyncio.sleep(2)
            from app.api.routes.connections_routes import build_briefing_text
            from app.services.notification_service import send_mobile_notification

            remote_url = None
            if getattr(settings, "REMOTE_ACCESS_ON_BOOT", False):
                try:
                    # pyrefly: ignore[missing-import]
                    from pyngrok import ngrok
                    for t in ngrok.get_tunnels():
                        ngrok.disconnect(t.public_url)
                    remote_url = ngrok.connect(8000, "http").public_url
                    logger.info(f"🌐  [Boot] Remote Mobile Control URL: {remote_url}")
                except Exception as ne:
                    logger.warning(f"[Boot] Remote ngrok tunnel skipped: {ne}")

            data = await build_briefing_text()
            msg = data["briefing"][:450]
            if remote_url:
                msg = f"Remote URL: {remote_url}\n\n" + msg
            await send_mobile_notification(
                title="KRONOS Online & Briefing",
                message=msg,
                tags="robot,white_check_mark",
                click_url=remote_url,
            )
        except Exception as be:
            logger.warning(f"[Boot] Startup briefing skipped: {be}")

    boot_task = asyncio.create_task(_boot_notify(), name="kronos_boot_briefing")

    yield

    logger.info("KRONOS shutting down — disconnecting agents...")
    boot_task.cancel()
    whatsapp_manager.stop_auto_reply()
    await whatsapp_manager.close_browser()
    runtime_task.cancel()
    try:
        await runtime_task
    except asyncio.CancelledError:
        logger.info("Background AI runtime stopped.")

    await agent_manager.disconnect_all()
    logger.info("All agents disconnected.")


app = FastAPI(
    title=settings.APP_NAME,
    description="Modular agentic personal AI backend",
    version="3.0.0",
    lifespan=lifespan,
    docs_url="/docs",
    redoc_url="/redoc",
)

allowed_origins = [
    origin.strip()
    for origin in settings.CORS_ORIGINS.split(",")
    if origin.strip()
]
if "*" in allowed_origins:
    raise RuntimeError("CORS_ORIGINS cannot contain '*' when credentials are enabled.")

app.add_middleware(
    CORSMiddleware,
    allow_origins=allowed_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(health.router, prefix="/api/health", tags=["Health"])
app.include_router(auth.router, prefix="/api/auth", tags=["Auth"])
app.include_router(chat.router, tags=["Chat"])
app.include_router(memory.router)
app.include_router(jobs.router, prefix="/api/jobs", tags=["Jobs"])
app.include_router(ws_routes.router, tags=["WebSockets"])
app.include_router(message_router)
app.include_router(social_router)
app.include_router(draft_router)
app.include_router(telephony_router)
app.include_router(robot_router)
app.include_router(calendar_router)
app.include_router(whatsapp_router)
app.include_router(connections_router)


@app.get("/manifest.json", tags=["Dashboard"])
async def web_app_manifest():
    """Serve PWA manifest so KRONOS opens cleanly as a standalone desktop/mobile app."""
    return {
        "name": "KRONOS // AI Clone Control",
        "short_name": "KRONOS",
        "start_url": "/",
        "display": "standalone",
        "background_color": "#060810",
        "theme_color": "#00f0ff",
    }


@app.get("/dashboard", response_class=HTMLResponse, tags=["Dashboard"])
@app.get("/", response_class=HTMLResponse, tags=["Dashboard"])
async def dashboard_view():
    """Serve the KRONOS mission-control dashboard."""
    dashboard_path = Path(__file__).resolve().parent / "templates" / "dashboard.html"
    return FileResponse(dashboard_path)


@app.get("/call", response_class=HTMLResponse, tags=["Telephony"])
async def web_call_view():
    """Serve the free browser-based AI Voice Call page (no Twilio required)."""
    call_path = Path(__file__).resolve().parent / "templates" / "call.html"
    return FileResponse(call_path)


@app.get("/api/status", tags=["Root"])
async def root_endpoint():
    """Return application metadata."""
    return {
        "application": settings.APP_NAME,
        "environment": settings.APP_ENV,
        "version": "3.0.0",
        "status": "online",
        "docs_url": "/docs",
        "phase": "Phase 3 — Social Agents & Voice Clone",
    }


@app.get("/agents/health", tags=["Agents"])
async def get_agents_health():
    """Return health status for registered social agents."""
    return await agent_manager.health()


@app.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket):
    """Primary WebSocket endpoint for real-time communication."""
    await ws_manager.connect(websocket)
    try:
        while True:
            data = await websocket.receive_text()
            await ws_manager.send_message(f"AI received: {data}", websocket)
    except Exception:
        ws_manager.disconnect(websocket)


logger.info(f"FastAPI application '{settings.APP_NAME}' initialized in '{settings.APP_ENV}' mode.")


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("app.main:app", host="127.0.0.1", port=8000, reload=True)
