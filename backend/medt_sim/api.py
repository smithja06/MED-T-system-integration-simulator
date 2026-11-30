"""Local FastAPI backend (simulator-specific).

Binds to 127.0.0.1 by default. TrustedHostMiddleware rejects requests whose
Host header is not localhost (DNS-rebinding protection). There is no
filesystem access beyond listing video files inside the media directory.
"""
from __future__ import annotations

import asyncio
import contextlib
from pathlib import Path
from typing import Any, Optional

from fastapi import Body, FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import ValidationError
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import __version__, extensions
from .contracts import SCHEMA_MODELS, EngineStatus, PerformanceSnapshot, SimulatorConfig
from .engine import Engine
from .sources import SourceError, list_media, media_dir, probe_webcams

FRONTEND_DIST = Path(__file__).resolve().parents[2] / "frontend" / "dist"
ALLOWED_HOSTS = ["127.0.0.1", "localhost", "testserver", "[::1]"]


def _err(status: int, error: str, detail: Any = None) -> JSONResponse:
    return JSONResponse(status_code=status, content={"error": error, "detail": detail})


def _validation_detail(e: ValidationError) -> list[dict]:
    return [{"loc": list(x["loc"]), "msg": x["msg"], "type": x["type"]} for x in e.errors()]


def create_app(engine: Optional[Engine] = None, serve_frontend: bool = True) -> FastAPI:
    owned = engine is None
    engine = engine or Engine()

    @contextlib.asynccontextmanager
    async def lifespan(app: FastAPI):
        yield
        if owned:
            await asyncio.to_thread(engine.shutdown)

    app = FastAPI(title="MED-T System Integration Simulator", version=__version__, lifespan=lifespan)
    app.state.engine = engine
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=ALLOWED_HOSTS)

    @app.exception_handler(RequestValidationError)
    async def _req_validation(_: Request, exc: RequestValidationError):
        return _err(422, "invalid_request", [{"loc": list(e["loc"]), "msg": e["msg"]} for e in exc.errors()])

    # ------------------------------------------------------------ status
    @app.get("/api/health")
    def health():
        return {"ok": True, "version": __version__, "state": engine.state}

    @app.get("/api/status", response_model=EngineStatus)
    def status():
        return engine.status()

    @app.get("/api/telemetry", response_model=PerformanceSnapshot)
    def telemetry():
        return engine.performance()

    @app.get("/api/schema")
    def schema():
        return {m.__name__: m.model_json_schema() for m in SCHEMA_MODELS}

    # ----------------------------------------------------------- sources
    @app.get("/api/sources")
    def sources():
        return {
            "synthetic_scenes": ["uniform", "static_shapes", "translating_object", "global_translation"],
            "video_files": list_media(),
            "media_dir_configured": media_dir().is_dir(),
            "webcam": {"probe_endpoint": "/api/sources/webcams/probe", "note": "Probing opens each camera briefly."},
            "combined_strategies": extensions.available(),
        }

    @app.post("/api/sources/webcams/probe")
    async def probe(max_index: int = 3):
        if not 0 <= max_index <= 8:
            return _err(422, "invalid_request", "max_index must be 0..8")
        if engine.state in ("running", "paused") and engine.config.source.kind == "webcam":
            return _err(409, "busy", "stop the webcam session before probing")
        return {"cameras": await asyncio.to_thread(probe_webcams, max_index)}

    # ------------------------------------------------------------ config
    @app.get("/api/config", response_model=SimulatorConfig)
    def get_config():
        return engine.config

    @app.patch("/api/config")
    async def patch_config(patch: dict = Body(...)):
        patch.pop("revision", None)
        try:
            new = await asyncio.to_thread(engine.update_config, patch)
        except ValidationError as e:
            return _err(422, "invalid_config", _validation_detail(e))
        except (ValueError, SourceError) as e:
            return _err(422, "invalid_config", str(e))
        except Exception as e:  # source failed to (re)open
            return _err(409, "apply_failed", str(e))
        return new.model_dump()

    # ----------------------------------------------------------- control
    async def _control(fn):
        try:
            await asyncio.to_thread(fn)
        except SourceError as e:
            return _err(409, "source_unavailable", str(e))
        except RuntimeError as e:
            return _err(409, "invalid_state", str(e))
        return engine.status().model_dump()

    @app.post("/api/control/start")
    async def start():
        return await _control(engine.start)

    @app.post("/api/control/stop")
    async def stop():
        return await _control(engine.stop)

    @app.post("/api/control/pause")
    async def pause():
        return await _control(engine.pause)

    @app.post("/api/control/resume")
    async def resume():
        return await _control(engine.resume)

    @app.post("/api/control/restart")
    async def restart():
        return await _control(engine.restart)

    # --------------------------------------------------------- websocket
    @app.websocket("/ws/live")
    async def live(ws: WebSocket):
        host = (ws.headers.get("host") or "").rsplit(":", 1)[0]
        if host not in ALLOWED_HOSTS:
            await ws.close(code=1008)
            return
        await ws.accept()
        last_seq = -1

        async def drain():  # detect client close without blocking the sender
            with contextlib.suppress(WebSocketDisconnect, RuntimeError):
                while True:
                    await ws.receive_text()

        reader = asyncio.create_task(drain())
        try:
            while not reader.done():
                seq, text = engine.latest_message()
                if seq != last_seq and text:
                    last_seq = seq
                    await ws.send_text(text)  # a slow client only delays its own loop
                else:
                    await asyncio.sleep(0.02)
        except (WebSocketDisconnect, RuntimeError):
            pass
        finally:
            reader.cancel()

    # ---------------------------------------------------------- frontend
    if serve_frontend and FRONTEND_DIST.is_dir():
        app.mount("/assets", StaticFiles(directory=FRONTEND_DIST / "assets"), name="assets")

        @app.get("/{path:path}", include_in_schema=False)
        def spa(path: str):
            if path.startswith(("api/", "ws/")):
                raise HTTPException(404)
            return FileResponse(FRONTEND_DIST / "index.html")

    return app
