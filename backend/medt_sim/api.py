"""Local FastAPI backend (simulator-specific). Phase 2.1 security model (API-01, API-02).

Threat model: a malicious web page open in the same browser as the simulator, or another local process.
Controls:

1. Loopback-only binding (enforced in ``__main__``) and a Host allow-list (DNS-rebinding protection).
2. Exact browser-origin allow-list: ``http://127.0.0.1:<port>`` and ``http://localhost:<port>`` of this server,
   plus development origins passed explicitly (``--dev-origin`` / ``MEDT_SIM_DEV_ORIGINS``). No CORS headers are
   ever sent, so cross-origin pages cannot read responses or pass a preflight for custom headers.
3. A per-process random control token (``secrets.token_urlsafe(32)``), generated at startup and never logged or
   stored. It is required (``X-MEDT-Token``) on every state-changing request (POST/PATCH/PUT/DELETE) and on
   WebSockets without a browser Origin. Browsers obtain it from ``GET /api/session-token``. That route only
   answers requests whose Origin is allowed, or which carry ``Sec-Fetch-Site: same-origin`` and no foreign Origin.
4. State-changing requests that carry an Origin header must use an allowed origin. A missing Origin is NOT
   treated as trusted: the token is still required.
5. WebSocket ``/ws/live``: an Origin header must be allowed; a request with no Origin needs the token header.
   A foreign Origin is rejected before any data is sent.

Non-browser clients (scripts): start the server with ``MEDT_SIM_TOKEN=<secret>`` in the environment to choose
the token, then send it as ``X-MEDT-Token``. Prefer running the engine in-process (``scripts/benchmark.py``).

Limitations: this relies on standard browser Origin / Sec-Fetch-* behaviour (Chromium, Firefox, Safari).
A local process running as the same user can still read process memory or the environment; that is out of
scope for a localhost engineering tool.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import secrets
from pathlib import Path
from typing import Any, Iterable, Optional

from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import ValidationError
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import __version__, extensions
from .contracts import SCHEMA_MODELS, EngineStatus, PerformanceSnapshot, SimulatorConfig
from .comms.runtime import (CommsAccountingOutstanding, CommsBusy, CommsEngine, CommsStartRollbackIncomplete,
                            CommsStopTimeout, CommsUnavailable, CommsWorkerStartFailed)
from .comms.native_host import NativeHostError
from .engine import Engine, EngineBusy, StopTimeout
from .perf.experiments import ExperimentBusy, ExperimentRunner, ResultStore, compare as compare_experiments, export_csv
from .perf.constrained import ConstrainedStore, compare as compare_constrained, export_csv as constrained_csv
from .perf.frames import FrameLogError, FrameRuns
from .perf.launch import LaunchBusy, LaunchDisabled, LaunchManager
from .perf.live import EventBus, LiveMetrics
from .perf.resources import ResourceMonitor
from .integration import (ExperimentActive, IntegratedSessionActive, IntegrationBusy, IntegrationCoordinator,
                          IntegrationStopIncomplete)
from .sources import SourceError, list_media, media_dir, probe_webcams
from .vision.geometry import GeometryError
from .hardware.manager import HardwareBusy, HardwareManager
from .hardware.transport import TransportError, list_ports

log = logging.getLogger("medt_sim.api")

FRONTEND_DIST = Path(__file__).resolve().parents[2] / "frontend" / "dist"
ALLOWED_HOSTS = ["127.0.0.1", "localhost", "[::1]", "testserver"]
TOKEN_HEADER = "x-medt-token"
MAX_BODY_BYTES = 64 * 1024
MAX_IMPORT_BYTES = 16 * 1024 * 1024  # Phase 5B: only POST /api/constrained/import (token required like every POST)
DEFAULT_MAX_SUBSCRIBERS = 6  # Phase 4B: one dashboard tab uses three streams (live, comms, integrated)
UNSAFE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}


def _err(status: int, error: str, detail: Any = None) -> JSONResponse:
    return JSONResponse(status_code=status, content={"error": error, "detail": detail})


def _validation_detail(e: ValidationError) -> list[dict]:
    return [{"loc": list(x["loc"]), "msg": x["msg"], "type": x["type"]} for x in e.errors()]


class BodyTooLarge(Exception):
    pass


async def read_body_bounded(request: Request, limit: int = MAX_BODY_BYTES) -> bytes:
    """API-02: consume the body chunk by chunk and stop as soon as it exceeds ``limit``.

    Buffering is bounded by limit + one transport chunk, including chunked bodies without Content-Length.
    """
    buf = bytearray()
    async for chunk in request.stream():
        buf += chunk
        if len(buf) > limit:
            raise BodyTooLarge()
    return bytes(buf)


def default_origins(port: int) -> list[str]:
    return [f"http://127.0.0.1:{port}", f"http://localhost:{port}"]


def create_app(engine: Optional[Engine] = None, serve_frontend: bool = True, *, port: int = 8765,
               dev_origins: Iterable[str] = (), token: Optional[str] = None,
               max_subscribers: int = DEFAULT_MAX_SUBSCRIBERS, comms: Optional[CommsEngine] = None,
               integration: Optional[IntegrationCoordinator] = None,
               results_dir: Optional[Path] = None, constrained_dir: Optional[Path] = None,
               hardware_dir: Optional[Path] = None, hardware_config: Optional[dict] = None,
               allow_container_launch: Optional[bool] = None, launcher: Optional[Path] = None) -> FastAPI:
    owned = engine is None
    engine = engine or Engine()
    comms_owned = comms is None
    comms = comms or CommsEngine()
    integration_owned = integration is None
    integration = integration or IntegrationCoordinator(engine, comms)
    env_dev = [o.strip() for o in os.environ.get("MEDT_SIM_DEV_ORIGINS", "").split(",") if o.strip()]
    allowed_origins = set(default_origins(port)) | set(dev_origins) | set(env_dev)
    control_token = token or os.environ.get("MEDT_SIM_TOKEN") or secrets.token_urlsafe(32)
    probe_lock = asyncio.Lock()
    subscribers = {"n": 0}
    # Phase 5A: performance instrumentation. One event bus fans engine and coordinator events out to the live
    # metrics and to a running experiment (an engine sink installed by the caller keeps receiving events).
    bus = engine.event_sink if isinstance(engine.event_sink, EventBus) else EventBus()
    if engine.event_sink is not None and engine.event_sink is not bus:
        bus.add(engine.event_sink)
    engine.event_sink = bus
    integration.event_sink = bus
    monitor = ResourceMonitor()
    runner_box: dict = {}
    live_metrics = LiveMetrics(engine, comms, integration, bus, ResourceMonitor(),
                       runner_ref=lambda: runner_box["r"].active_id if "r" in runner_box else None)
    runner = ExperimentRunner(engine, comms, integration, bus, ResultStore(results_dir), monitor, live_metrics)
    runner_box["r"] = runner
    # Phase 6A: the active hardware configuration (idle-boundary activation, Mode A OpenCV threads, provenance)
    hardware = HardwareManager(engine, comms, integration, runner_ref=lambda: runner, store_dir=hardware_dir)
    runner.hardware = hardware
    if hardware_config is not None:
        hardware.activate(hardware_config, source="process start")

    @contextlib.asynccontextmanager
    async def lifespan(app: FastAPI):
        live_metrics.start()
        yield
        await asyncio.to_thread(hardware.shutdown)  # physical transport released before anything else
        await asyncio.to_thread(launches.shutdown)  # ADR-0017: the launcher stops and removes its container
        await asyncio.to_thread(runner.shutdown)  # first: an experiment stops the integrated session it owns
        live_metrics.stop()
        if integration_owned:  # first: it stops the vision and comms sessions it owns through their lifecycles
            await asyncio.to_thread(integration.shutdown)
        if owned:
            await asyncio.to_thread(engine.shutdown)
        if comms_owned:
            await asyncio.to_thread(comms.shutdown)

    app = FastAPI(title="MED-T System Integration Simulator", version=__version__, lifespan=lifespan)
    app.state.engine = engine
    app.state.comms = comms
    app.state.integration = integration
    app.state.experiments = runner
    app.state.hardware = hardware
    constrained = ConstrainedStore(constrained_dir)
    app.state.constrained = constrained
    # ADR-0017: dashboard-started constrained runs (off unless enabled; never inside a container)
    if allow_container_launch is None:
        allow_container_launch = os.environ.get("MEDT_SIM_ALLOW_CONTAINER_LAUNCH") == "1"
    launches = LaunchManager(integration, hardware, constrained.dir, enabled=allow_container_launch,
                             in_container=os.environ.get("MEDT_SIM_CONTAINER") == "1",
                             **({"launcher": launcher} if launcher is not None else {}))
    app.state.launches = launches
    frame_runs = FrameRuns()
    app.state.live_metrics = live_metrics
    app.state.allowed_origins = allowed_origins
    app.state.control_token = control_token  # in memory only; never logged

    @app.middleware("http")
    async def guard(request: Request, call_next):
        origin = request.headers.get("origin")
        if origin is not None and origin not in allowed_origins:
            return _err(403, "forbidden_origin", "this origin may not use the simulator API")
        if request.method in UNSAFE_METHODS and request.url.path.startswith("/api/"):
            if not secrets.compare_digest(request.headers.get(TOKEN_HEADER, ""), control_token):
                return _err(403, "missing_or_invalid_token", "state-changing requests require the control token")
            size = request.headers.get("content-length")
            limit = MAX_IMPORT_BYTES if request.url.path == "/api/constrained/import" else MAX_BODY_BYTES
            if size is not None and (not size.isdigit() or int(size) > limit):
                return _err(413, "request_too_large", f"maximum request body is {limit} bytes")
        return await call_next(request)

    app.add_middleware(TrustedHostMiddleware, allowed_hosts=ALLOWED_HOSTS)

    @app.exception_handler(RequestValidationError)
    async def _req_validation(_: Request, exc: RequestValidationError):
        return _err(422, "invalid_request", [{"loc": list(e["loc"]), "msg": e["msg"]} for e in exc.errors()])

    # Phase 4B.1: every standalone state-changing engine operation runs through ``integration.standalone`` (or
    # ``route_vision_config``): the ownership check and the mutation are one critical section under the
    # coordinator's operation gate, which integrated Start/Stop/Restart also hold. A standalone operation therefore
    # completes before integrated ownership is acquired, or is refused (409 integrated_session_active) / routed.
    # Observational routes and WebSockets never take the gate.

    # ------------------------------------------------------------ auth
    @app.get("/api/session-token")
    def session_token(request: Request):
        origin = request.headers.get("origin")
        site = request.headers.get("sec-fetch-site")
        if (origin is not None and origin in allowed_origins) or (origin is None and site == "same-origin"):
            return JSONResponse({"token": control_token}, headers={"Cache-Control": "no-store"})
        return _err(403, "forbidden", "token is only issued to the simulator's own pages")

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
        s = engine.session
        if s is not None and s.state in ("running", "paused") and s.config.source.kind == "webcam":
            return _err(409, "busy", "stop the webcam session before probing")
        if probe_lock.locked():
            return _err(409, "busy", "a camera probe is already running")
        async with probe_lock:
            return {"cameras": await asyncio.to_thread(probe_webcams, max_index)}

    # ------------------------------------------------------------ config
    @app.get("/api/config", response_model=SimulatorConfig)
    def get_config():
        return engine.config

    async def _guarded(fn, *args):
        try:
            return await asyncio.to_thread(fn, *args), None
        except ValidationError as e:
            return None, _err(422, "invalid_config", _validation_detail(e))
        except GeometryError as e:
            return None, _err(422, "invalid_geometry", str(e))
        except SourceError as e:
            return None, _err(409, "source_unavailable", str(e))
        except EngineBusy as e:
            return None, _err(409, "engine_busy", str(e))
        except ExperimentActive as e:
            return None, _err(409, "experiment_active", str(e))
        except ExperimentBusy as e:
            return None, _err(409, "experiment_busy", str(e))
        except IntegratedSessionActive as e:
            return None, _err(409, "integrated_session_active", str(e))
        except IntegrationBusy as e:
            return None, _err(409, "integration_busy", str(e))
        except IntegrationStopIncomplete as e:
            return None, _err(500, "stop_incomplete", str(e))
        except CommsAccountingOutstanding as e:  # Phase 3.10: released, but delivery events not yet accounted
            return None, _err(409, "accounting_outstanding", str(e))
        except CommsStartRollbackIncomplete as e:
            return None, _err(500, "start_rollback_incomplete", str(e))
        except (StopTimeout, CommsStopTimeout) as e:
            return None, _err(500, "stop_timeout", str(e))
        except CommsUnavailable as e:
            return None, _err(409, "native_unavailable", str(e))
        except CommsBusy as e:
            return None, _err(409, "comms_busy", str(e))
        except CommsWorkerStartFailed as e:
            return None, _err(503, "worker_start_failed", str(e))
        except NativeHostError as e:
            return None, _err(502, "native_host_failed", str(e))
        except HardwareBusy as e:
            return None, _err(409, "hardware_busy", str(e))
        except TransportError as e:
            return None, _err(409, "transport_failed", str(e))
        except FileNotFoundError as e:
            return None, _err(404, "not_found", str(e))
        except ValueError as e:
            return None, _err(422, "invalid_config", str(e))
        except RuntimeError as e:
            return None, _err(409, "invalid_state", str(e))
        except Exception:  # API-02: details stay in the local log
            log.exception("unexpected error in %s", getattr(fn, "__name__", fn))
            return None, _err(500, "internal_error", "unexpected error; see the server log")

    @app.patch("/api/config")
    async def patch_config(request: Request):
        try:
            body = await read_body_bounded(request)
        except BodyTooLarge:
            return _err(413, "request_too_large", f"maximum request body is {MAX_BODY_BYTES} bytes")
        try:
            import json
            patch = json.loads(body)
        except Exception:
            return _err(422, "invalid_request", "body must be a JSON object")
        if not isinstance(patch, dict):
            return _err(422, "invalid_request", "body must be a JSON object")
        patch.pop("revision", None)
        new, err = await _guarded(integration.route_vision_config, patch)  # integrated session or standalone
        return err or new.model_dump()

    # ----------------------------------------------------------- control
    async def _control(fn):
        _, err = await _guarded(integration.standalone, fn)
        return err or engine.status().model_dump()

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

    # ------------------------------------------------------------ comms (Phase 3)
    @app.get("/api/comms/status")
    def comms_status():
        return comms.snapshot()

    @app.get("/api/comms/config")
    def comms_config():
        return comms.config.model_dump()

    @app.patch("/api/comms/config")
    async def comms_patch(request: Request):
        try:
            body = await read_body_bounded(request)
        except BodyTooLarge:
            return _err(413, "request_too_large", f"maximum request body is {MAX_BODY_BYTES} bytes")
        try:
            import json as _json
            patch = _json.loads(body)
        except Exception:
            return _err(422, "invalid_request", "body must be a JSON object")
        if not isinstance(patch, dict):
            return _err(422, "invalid_request", "body must be a JSON object")
        patch.pop("revision", None)
        new, err = await _guarded(integration.standalone, comms.update_config, patch)
        return err or new.model_dump()

    async def _comms_control(fn, *args):
        res, err = await _guarded(integration.standalone, fn, *args)
        return err or comms.snapshot()

    @app.post("/api/comms/start")
    async def comms_start():
        return await _comms_control(comms.start)

    @app.post("/api/comms/stop")
    async def comms_stop():
        return await _comms_control(comms.stop)

    @app.post("/api/comms/continuous")
    async def comms_continuous(on: bool):
        return await _comms_control(comms.set_continuous, on)

    @app.post("/api/comms/send")
    async def comms_send():
        rec, err = await _guarded(integration.standalone, comms.send_once)
        return err or rec

    @app.post("/api/comms/advance")
    async def comms_advance():
        res, err = await _guarded(integration.standalone, comms.advance_once)
        return err or res

    @app.get("/api/comms/packets/{session_id}/{seq}")
    def comms_packet(session_id: str, seq: int):
        if len(session_id) > 64 or not session_id.isalnum():
            return _err(422, "invalid_request", "bad session id")
        rec = comms.packet(session_id, seq)
        return rec if rec is not None else _err(404, "not_found", "packet not in bounded history")

    async def _subscribe(ws: WebSocket, latest):
        host = (ws.headers.get("host") or "").rsplit(":", 1)[0]
        origin = ws.headers.get("origin")
        if host not in ALLOWED_HOSTS:
            await ws.close(code=1008)
            return
        if origin is not None:
            if origin not in allowed_origins:
                await ws.close(code=1008)
                return
        elif not secrets.compare_digest(ws.headers.get(TOKEN_HEADER, ""), control_token):
            await ws.close(code=1008)
            return
        if subscribers["n"] >= max_subscribers:
            await ws.close(code=1013)
            return
        subscribers["n"] += 1
        try:
            await ws.accept()
            last_seq = -1

            async def drain():
                with contextlib.suppress(WebSocketDisconnect, RuntimeError):
                    while True:
                        await ws.receive_text()

            reader = asyncio.create_task(drain())
            try:
                while not reader.done():
                    seq, text = latest()
                    if seq != last_seq and text:
                        last_seq = seq
                        await ws.send_text(text)
                    else:
                        await asyncio.sleep(0.02)
            except (WebSocketDisconnect, RuntimeError):
                pass
            finally:
                reader.cancel()
        finally:
            subscribers["n"] -= 1

    @app.websocket("/ws/comms")
    async def comms_ws(ws: WebSocket):
        await _subscribe(ws, comms.latest_message)

    # ------------------------------------------------------------ integrated (Phase 4B)
    @app.get("/api/integrated/status")
    def integrated_status():
        return integration.snapshot()

    @app.get("/api/integrated/config")
    def integrated_config():
        return integration.config.model_dump()

    @app.patch("/api/integrated/config")
    async def integrated_patch(request: Request):
        try:
            body = await read_body_bounded(request)
        except BodyTooLarge:
            return _err(413, "request_too_large", f"maximum request body is {MAX_BODY_BYTES} bytes")
        try:
            import json as _json
            patch = _json.loads(body)
        except Exception:
            return _err(422, "invalid_request", "body must be a JSON object")
        if not isinstance(patch, dict):
            return _err(422, "invalid_request", "body must be a JSON object")
        patch.pop("revision", None)
        new, err = await _guarded(integration.update_config, patch)
        return err or new.model_dump()

    async def _integrated_control(fn):
        _, err = await _guarded(fn)
        return err or integration.snapshot()

    @app.post("/api/integrated/start")
    async def integrated_start():
        return await _integrated_control(integration.start)

    @app.post("/api/integrated/stop")
    async def integrated_stop():
        return await _integrated_control(integration.stop)

    @app.post("/api/integrated/restart")
    async def integrated_restart():
        return await _integrated_control(integration.restart)

    @app.post("/api/integrated/pause")
    async def integrated_pause():
        return await _integrated_control(integration.pause)

    @app.post("/api/integrated/resume")
    async def integrated_resume():
        return await _integrated_control(integration.resume)

    @app.websocket("/ws/integrated")
    async def integrated_ws(ws: WebSocket):
        await _subscribe(ws, integration.latest_message)

    # ------------------------------------------------------------ hardware configuration (Phase 6A)
    async def _json_body(request: Request):
        try:
            body = await read_body_bounded(request)
        except BodyTooLarge:
            return None, _err(413, "request_too_large", f"maximum request body is {MAX_BODY_BYTES} bytes")
        try:
            import json as _json
            data = _json.loads(body) if body else {}
        except Exception:
            return None, _err(422, "invalid_request", "body must be JSON")
        if not isinstance(data, dict):
            return None, _err(422, "invalid_request", "body must be a JSON object")
        return data, None

    @app.get("/api/hardware")
    async def hardware_status():
        return await asyncio.to_thread(hardware.status)

    @app.get("/api/hardware/registry")
    def hardware_registry():
        return hardware.registry()

    @app.post("/api/hardware/validate")
    async def hardware_validate(request: Request):
        data, err = await _json_body(request)
        if err:
            return err
        res, err = await _guarded(hardware.validate, data)
        return err or res

    @app.put("/api/hardware/active")
    async def hardware_activate(request: Request):
        data, err = await _json_body(request)
        if err:
            return err
        res, err = await _guarded(hardware.activate, data)
        return err or res

    @app.get("/api/hardware/saved")
    def hardware_saved():
        return {"saved": hardware.saved()}

    @app.post("/api/hardware/saved")
    async def hardware_save(request: Request):
        data, err = await _json_body(request)
        if err:
            return err
        res, err = await _guarded(hardware.save, data)
        return err or res

    @app.get("/api/hardware/saved/{name}")
    async def hardware_load(name: str):
        res, err = await _guarded(hardware.load, name)
        return err or res

    @app.delete("/api/hardware/saved/{name}")
    async def hardware_delete(name: str):
        res, err = await _guarded(hardware.delete, name)
        return err or {"deleted": res}

    @app.get("/api/hardware/serial/ports")
    async def hardware_ports():
        return {"ports": await asyncio.to_thread(list_ports),
                "note": "Listed only: nothing is opened or sent until you connect and arm."}

    @app.post("/api/hardware/transport/{action}")
    async def hardware_transport(action: str, request: Request):
        data, err = await _json_body(request)
        if err:
            return err
        ack = data.get("output_shutdown_verified") if isinstance(data, dict) else None
        if action == "arm" and ack is not None and type(ack) is not bool:  # Phase 6A.1: never coerced ("false")
            return _err(422, "invalid_request", "output_shutdown_verified must be the JSON boolean true or false")
        fns = {"connect": hardware.connect, "disarm": hardware.disarm, "disconnect": hardware.disconnect,
               "arm": lambda: hardware.arm(ack)}
        if action not in fns:
            return _err(404, "not_found", f"unknown transport action {action!r}")
        res, err = await _guarded(fns[action])
        return err or res

    @app.post("/api/hardware/pca9685")
    async def hardware_pca(request: Request):
        data, err = await _json_body(request)
        if err:
            return err
        res, err = await _guarded(lambda: integration.pca_control(
            str(data.get("action")), data.get("controller"), data.get("value"), int(data.get("count", 1))))
        return err or res

    # ------------------------------------------------------------ performance laboratory (Phase 5A)
    # Observation routes never take the operation gate. Experiment runs start/stop the integrated session through
    # the coordinator (gated, experiment-owned); these routes only queue or cancel them.
    @app.get("/api/perf/live")
    async def perf_live():
        return await asyncio.to_thread(live_metrics.snapshot)

    @app.get("/api/experiments")
    def experiments_status():
        return {**runner.status(), "history": runner.store.summaries()}

    @app.post("/api/experiments/run")
    async def experiments_run(request: Request):
        try:
            body = await read_body_bounded(request)
        except BodyTooLarge:
            return _err(413, "request_too_large", f"maximum request body is {MAX_BODY_BYTES} bytes")
        try:
            import json as _json
            data = _json.loads(body)
        except Exception:
            return _err(422, "invalid_request", "body must be JSON")
        runs = data.get("runs") if isinstance(data, dict) else None
        if not isinstance(runs, list) or not all(isinstance(x, dict) for x in runs):
            return _err(422, "invalid_request", "body must be {\"runs\": [experiment spec, ...]}")
        ids, err = await _guarded(runner.enqueue, runs)
        return err or {"queued": ids, **runner.status()}

    @app.post("/api/experiments/cancel")
    async def experiments_cancel():
        res, err = await _guarded(runner.cancel)
        return err or res

    @app.get("/api/experiments/compare")
    def experiments_compare(ids: str):
        rs = [runner.store.get(i) for i in ids.split(",") if i]
        if any(r is None for r in rs):
            return _err(404, "not_found", "unknown experiment id")
        try:
            return compare_experiments(rs)
        except ValueError as e:
            return _err(422, "invalid_request", str(e))

    @app.get("/api/experiments/export.csv")
    def experiments_csv(ids: str, table: str = "summary"):
        rs = [runner.store.get(i) for i in ids.split(",") if i]
        if not rs or any(r is None for r in rs):
            return _err(404, "not_found", "unknown experiment id")
        try:
            text = export_csv(rs, table)
        except ValueError as e:
            return _err(422, "invalid_request", str(e))
        return Response(text, media_type="text/csv",
                        headers={"Content-Disposition": f'attachment; filename="experiments-{table}.csv"'})

    @app.get("/api/experiments/{exp_id}")
    def experiment_get(exp_id: str):
        r = runner.store.get(exp_id)
        return r if r is not None else _err(404, "not_found", "unknown experiment id")

    @app.get("/api/experiments/{exp_id}/export.json")
    def experiment_json(exp_id: str):
        r = runner.store.get(exp_id)
        if r is None:
            return _err(404, "not_found", "unknown experiment id")
        return JSONResponse(r, headers={"Content-Disposition": f'attachment; filename="{exp_id}.json"'})

    @app.delete("/api/experiments/{exp_id}")
    def experiment_delete(exp_id: str):
        if runner.active_id == exp_id:
            return _err(409, "experiment_active", "cancel the running experiment first")
        return {"deleted": runner.store.delete(exp_id)}

    # ---------------------------------------------- constrained runs (Phase 5B; read/import only, no Docker control)
    @app.get("/api/constrained")
    def constrained_list():
        return {"directory_configured": constrained.dir.is_dir(), "runs": constrained.summaries()}

    @app.get("/api/constrained/compare")
    def constrained_compare(ids: str):
        rs = [constrained.get(i) for i in ids.split(",") if i]
        if not rs or any(r is None for r in rs):
            return _err(404, "not_found", "unknown constrained run id")
        return compare_constrained(rs)

    @app.get("/api/constrained/export.csv")
    def constrained_export(ids: str):
        rs = [constrained.get(i) for i in ids.split(",") if i]
        if not rs or any(r is None for r in rs):
            return _err(404, "not_found", "unknown constrained run id")
        return Response(constrained_csv(rs), media_type="text/csv",
                        headers={"Content-Disposition": 'attachment; filename="constrained-runs.csv"'})

    @app.delete("/api/constrained/{run_id}")
    def constrained_delete(run_id: str):
        """Delete a saved run (record, frames and logs). Token required like every DELETE. The run being launched
        (or any run, while a launch has not yet reported its id) cannot be deleted."""
        active, rid = launches.active_run()
        if active and (rid is None or rid == run_id):
            return _err(409, "run_active", "this run is still in progress: wait for it to finish or cancel it")
        d = constrained.run_dir(run_id)
        try:
            ok = constrained.delete(run_id)
            if ok and d is not None:
                frame_runs.forget(d)
        except (ValueError, OSError) as e:
            return _err(409, "delete_failed", str(e)[:300])
        return {"deleted": run_id} if ok else _err(404, "not_found", "unknown constrained run id")

    @app.post("/api/constrained/import")
    async def constrained_import(request: Request):
        try:
            body = await read_body_bounded(request, limit=MAX_IMPORT_BYTES)
        except BodyTooLarge:
            return _err(413, "request_too_large", "maximum record size is 16 MiB")
        try:
            return await asyncio.to_thread(constrained.import_record, body)
        except (ValueError, OSError) as e:
            return _err(422, "invalid_request", str(e)[:300])

    # ---------------------------------------------- ADR-0017: launching (embedded workload) and per-frame review
    @app.get("/api/constrained/launch")
    def launch_status():
        return {**launches.snapshot(), "options": launches.options()}

    @app.get("/api/constrained/launch/preflight")
    async def launch_preflight():
        if launches.disabled_reason():
            return _err(409, "launch_disabled", launches.disabled_reason())
        return await asyncio.to_thread(launches.preflight)

    @app.post("/api/constrained/launch")
    async def launch_start(request: Request):
        try:
            body = await request.json()
        except ValueError:
            return _err(422, "invalid_request", "body must be JSON")
        try:
            snap = await asyncio.to_thread(launches.launch, body if isinstance(body, dict) else {})
            return JSONResponse({**snap, "options": launches.options()}, status_code=202)
        except LaunchDisabled as e:
            return _err(409, "launch_disabled", str(e))
        except ValidationError as e:
            return _err(422, "invalid_request", _validation_detail(e))
        except (LaunchBusy, ExperimentActive, IntegrationBusy) as e:
            return _err(409, "launch_busy", str(e))
        except (FileNotFoundError, ValueError) as e:
            return _err(422, "invalid_request", str(e)[:300])
        except OSError as e:
            return _err(500, "launch_failed", str(e)[:300])

    @app.post("/api/constrained/launch/cancel")
    def launch_cancel():
        try:
            return {**launches.cancel(), "options": launches.options()}
        except LaunchBusy as e:
            return _err(409, "not_running", str(e))

    def _frame_run(run_id: str):
        d = constrained.run_dir(run_id)
        if d is None:
            return None, _err(404, "not_found", "unknown constrained run id")
        try:
            return frame_runs.get(d, constrained.get(run_id) or {}), None
        except FrameLogError as e:
            return None, _err(404, "no_frame_log", str(e))
        except (OSError, ValueError, EOFError) as e:
            return None, _err(422, "frame_log_unreadable", str(e)[:300])

    @app.get("/api/constrained/{run_id}/frames")
    async def frames_summary(run_id: str):
        run, err = await asyncio.to_thread(_frame_run, run_id)
        return err if err is not None else await asyncio.to_thread(run.summary)

    @app.get("/api/constrained/{run_id}/frames/{index}")
    async def frames_detail(run_id: str, index: int):
        run, err = await asyncio.to_thread(_frame_run, run_id)
        if err is not None:
            return err
        try:
            return run.detail(index)
        except IndexError:
            return _err(404, "not_found", "frame index out of range")

    @app.get("/api/constrained/{run_id}/frames/{index}/image")
    async def frames_image(run_id: str, index: int):
        run, err = await asyncio.to_thread(_frame_run, run_id)
        if err is not None:
            return err
        try:
            jpg, info = await asyncio.to_thread(run.image, index)
        except IndexError:
            return _err(404, "not_found", "frame index out of range")
        headers = {"X-Frame-Verified": info["verified"], "X-Frame-Note": info["note"][:200],
                   "Cache-Control": "no-store"}
        if jpg is None:
            return _err(409, "frame_unavailable", info)
        return Response(jpg, media_type="image/jpeg", headers=headers)

    @app.get("/api/constrained/{run_id}")
    def constrained_get(run_id: str):
        r = constrained.get(run_id)
        return r if r is not None else _err(404, "not_found", "unknown constrained run id")

    # --------------------------------------------------------- websocket
    @app.websocket("/ws/live")
    async def live(ws: WebSocket):
        host = (ws.headers.get("host") or "").rsplit(":", 1)[0]
        origin = ws.headers.get("origin")
        if host not in ALLOWED_HOSTS:
            await ws.close(code=1008)
            return
        if origin is not None:
            if origin not in allowed_origins:
                await ws.close(code=1008)  # foreign page: nothing is sent
                return
        elif not secrets.compare_digest(ws.headers.get(TOKEN_HEADER, ""), control_token):
            await ws.close(code=1008)  # non-browser client without the token
            return
        if subscribers["n"] >= max_subscribers:
            await ws.close(code=1013)  # try again later
            return
        subscribers["n"] += 1
        try:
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
        finally:
            subscribers["n"] -= 1

    # ------------------------------------------------- test-only fault hooks
    if os.environ.get("MEDT_SIM_ENABLE_TEST_HOOKS") == "1":  # never set by normal launches; token-protected
        real_encode = engine._encode_preview
        fault = {"on": False}

        def faulty_encode(out, vis):
            if fault["on"]:
                raise RuntimeError("injected publisher fault (test hook)")
            return real_encode(out, vis)

        engine._encode_preview = faulty_encode
        log.warning("MEDT_SIM_ENABLE_TEST_HOOKS=1: test fault endpoint /api/test/publisher-fault is enabled")

        @app.post("/api/test/publisher-fault")
        async def publisher_fault(on: bool):
            fault["on"] = on
            return {"publisher_fault": on}

    # ---------------------------------------------------------- frontend
    if serve_frontend and FRONTEND_DIST.is_dir():
        app.mount("/assets", StaticFiles(directory=FRONTEND_DIST / "assets"), name="assets")

        @app.get("/{path:path}", include_in_schema=False)
        def spa(path: str):
            if path.startswith(("api/", "ws/")):
                raise HTTPException(404)
            return FileResponse(FRONTEND_DIST / "index.html")

    return app
