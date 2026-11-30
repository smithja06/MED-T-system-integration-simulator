"""FastAPI / WebSocket tests."""
import json
import socket
import threading
import time

import pytest
import uvicorn
from fastapi.testclient import TestClient

from medt_sim.api import create_app
from medt_sim.engine import Engine

from conftest import wait_for


@pytest.fixture
def client():
    engine = Engine()
    app = create_app(engine, serve_frontend=False)
    with TestClient(app) as c:
        c.engine = engine
        yield c
    engine.shutdown()


def test_health_status_sources(client):
    assert client.get("/api/health").json()["ok"] is True
    s = client.get("/api/status").json()
    assert s["state"] == "idle"
    src = client.get("/api/sources").json()
    assert "global_translation" in src["synthetic_scenes"] and src["combined_strategies"] == ["none"]


def test_config_patch_validation_errors(client):
    r = client.patch("/api/config", json={"grid": {"mode": "5x5"}})
    assert r.status_code == 422 and r.json()["error"] == "invalid_config"
    assert any("grid" in d["loc"] for d in r.json()["detail"])
    r = client.patch("/api/config", json={"edge": {"canny_low": 300, "canny_high": 100}})
    assert r.status_code == 422
    r = client.patch("/api/config", json={"source": {"video": {"file": "..\\..\\x.mp4"}}})
    assert r.status_code == 422
    r = client.patch("/api/config", json={"grid": {"mode": "4x4"}})
    assert r.status_code == 200 and r.json()["grid"]["mode"] == "4x4"
    assert client.get("/api/config").json()["revision"] == r.json()["revision"]


def test_control_flow_and_invalid_state(client):
    assert client.post("/api/control/pause").status_code == 409
    r = client.post("/api/control/start")
    assert r.status_code == 200 and r.json()["state"] == "running"
    assert client.post("/api/control/start").status_code == 409
    assert client.post("/api/control/pause").json()["state"] == "paused"
    assert client.post("/api/control/resume").json()["state"] == "running"
    assert client.post("/api/control/restart").status_code == 200
    assert client.post("/api/control/stop").json()["state"] == "idle"


def test_telemetry_and_schema(client):
    client.post("/api/control/start")
    assert wait_for(lambda: client.engine.processed > 10, 5)
    t = client.get("/api/telemetry").json()
    assert t["provenance"]["measurement_class"] == "desktop_measured"
    assert t["processed_frames"] > 0
    schema = client.get("/api/schema").json()
    assert {"SimulatorConfig", "FeatureFrame", "LiveMessage"} <= set(schema)


def test_untrusted_host_rejected(client):
    assert client.get("/api/health", headers={"host": "evil.example"}).status_code == 400


def test_websocket_live_messages(client):
    client.post("/api/control/start")
    with client.websocket_connect("/ws/live") as ws:
        msg = None
        for _ in range(50):
            m = json.loads(ws.receive_text())
            if m.get("features"):
                msg = m
                break
        assert msg is not None
    assert msg["type"] == "live" and len(msg["features"]["patches"]) == 24
    assert {"original", "gray", "edges"} <= set(msg["images"])
    assert msg["performance"]["provenance"]["measurement_class"] == "desktop_measured"


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_slow_websocket_client_does_not_block_processing():
    """A client that never reads must not slow processing or starve other clients."""
    from websockets.sync.client import connect

    engine = Engine()
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(create_app(engine, serve_frontend=False), host="127.0.0.1",
                                           port=port, log_level="warning"))
    th = threading.Thread(target=server.run, daemon=True)
    th.start()
    try:
        assert wait_for(lambda: server.started, 10)
        engine.update_config({"visualization": {"preview_fps": 30}})
        engine.start()
        assert wait_for(lambda: engine.processed > 10, 5)
        with connect(f"ws://127.0.0.1:{port}/ws/live", max_size=None):  # never reads
            time.sleep(1.0)
            p0, t0 = engine.processed, time.monotonic()
            with connect(f"ws://127.0.0.1:{port}/ws/live", max_size=None) as fast:
                got = 0
                end = time.monotonic() + 3.0
                while time.monotonic() < end:
                    json.loads(fast.recv(timeout=2))
                    got += 1
            rate = (engine.processed - p0) / (time.monotonic() - t0)
            assert rate > 20, f"processing slowed to {rate:.1f} FPS"
            assert got > 20, "second client starved"
    finally:
        engine.shutdown()
        server.should_exit = True
        th.join(10)
