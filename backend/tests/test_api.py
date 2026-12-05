"""FastAPI / WebSocket tests, including the Phase 2.1 security model (API-01, API-02)."""
import json
import socket
import threading
import time

import pytest
import uvicorn
from fastapi.testclient import TestClient

from medt_sim.__main__ import is_loopback, main
from medt_sim.api import MAX_BODY_BYTES, create_app
from medt_sim.engine import Engine

from conftest import wait_for

TOKEN = "test-token-not-secret"
ORIGIN = "http://127.0.0.1:8765"
H = {"X-MEDT-Token": TOKEN, "Origin": ORIGIN}


@pytest.fixture
def client():
    engine = Engine()
    app = create_app(engine, serve_frontend=False, token=TOKEN)
    with TestClient(app, base_url="http://127.0.0.1:8765") as c:
        c.engine = engine
        yield c
    engine.shutdown()


def test_health_status_sources(client):
    assert client.get("/api/health").json()["ok"] is True
    s = client.get("/api/status").json()
    assert s["state"] == "idle" and s["workers_alive"] == 0
    src = client.get("/api/sources").json()
    assert "global_translation" in src["synthetic_scenes"] and src["combined_strategies"] == ["none"]


def test_config_patch_validation_errors(client):
    r = client.patch("/api/config", json={"grid": {"mode": "5x5"}}, headers=H)
    assert r.status_code == 422 and r.json()["error"] == "invalid_config"
    assert any("grid" in d["loc"] for d in r.json()["detail"])
    assert client.patch("/api/config", json={"edge": {"canny_low": 300, "canny_high": 100}}, headers=H).status_code == 422
    assert client.patch("/api/config", json={"source": {"video": {"file": "..\\\\..\\\\x.mp4"}}}, headers=H).status_code == 422
    r = client.patch("/api/config", json={"grid": {"mode": "4x4"}}, headers=H)
    assert r.status_code == 200 and r.json()["grid"]["mode"] == "4x4"
    assert client.get("/api/config").json()["revision"] == r.json()["revision"]


def test_control_flow_and_invalid_state(client):
    assert client.post("/api/control/pause", headers=H).status_code == 409
    r = client.post("/api/control/start", headers=H)
    assert r.status_code == 200 and r.json()["state"] == "running"
    assert client.post("/api/control/start", headers=H).status_code == 409
    assert client.post("/api/control/pause", headers=H).json()["state"] == "paused"
    assert client.post("/api/control/resume", headers=H).json()["state"] == "running"
    assert client.post("/api/control/restart", headers=H).status_code == 200
    assert client.post("/api/control/stop", headers=H).json()["state"] == "idle"


def test_geometry_error_is_422(client):
    r = client.patch("/api/config", json={"source": {"synthetic": {"width": 1920, "height": 64}}}, headers=H)
    assert r.status_code == 200  # idle: accepted, validated at start
    r = client.post("/api/control/start", headers=H)
    assert r.status_code == 422 and r.json()["error"] == "invalid_geometry"


def test_telemetry_and_schema(client):
    client.post("/api/control/start", headers=H)
    assert wait_for(lambda: client.engine.processed > 10, 5)
    t = client.get("/api/telemetry").json()
    assert t["provenance"]["measurement_class"] == "desktop_measured"
    assert t["accounting"]["completed"] > 0 and t["throughput"]["nominal_window_s"] == 2.0
    schema = client.get("/api/schema").json()
    assert {"SimulatorConfig", "FeatureFrame", "LiveMessage", "PublisherError"} <= set(schema)


# ------------------------------------------------------------------------------------- API-01
def test_invalid_host_denied(client):
    assert client.get("/api/health", headers={"host": "evil.example"}).status_code == 400


def test_foreign_http_origin_denied(client):
    r = client.post("/api/control/start", headers={"X-MEDT-Token": TOKEN, "Origin": "http://evil.example"})
    assert r.status_code == 403 and r.json()["error"] == "forbidden_origin"
    assert client.get("/api/status", headers={"Origin": "http://evil.example"}).status_code == 403
    assert client.engine.state == "idle"


@pytest.mark.parametrize("path", ["/api/control/start", "/api/control/stop", "/api/control/restart",
                                  "/api/sources/webcams/probe"])
@pytest.mark.parametrize("headers", [{}, {"Origin": ORIGIN}, {"X-MEDT-Token": "wrong", "Origin": ORIGIN},
                                     {"X-MEDT-Token": "wrong"}])
def test_missing_or_invalid_token_denied(client, path, headers):
    r = client.post(path, headers=headers)
    assert r.status_code == 403 and r.json()["error"] == "missing_or_invalid_token"


def test_config_change_requires_token(client):
    r = client.patch("/api/config", json={"grid": {"mode": "4x4"}}, headers={"Origin": ORIGIN})
    assert r.status_code == 403 and client.engine.config.grid.mode == "6x4"


def test_token_issued_only_to_own_pages(client):
    assert client.get("/api/session-token", headers={"Origin": ORIGIN}).json()["token"] == TOKEN
    assert client.get("/api/session-token", headers={"Sec-Fetch-Site": "same-origin"}).json()["token"] == TOKEN
    assert client.get("/api/session-token").status_code == 403  # no browser evidence
    assert client.get("/api/session-token", headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
    assert client.get("/api/session-token", headers={"Origin": "http://evil.example",
                                                     "Sec-Fetch-Site": "same-origin"}).status_code == 403
    r = client.get("/api/session-token", headers={"Origin": ORIGIN})
    assert "no-store" in r.headers["cache-control"] and "access-control-allow-origin" not in r.headers


def test_dev_origin_only_when_enabled():
    e = Engine()
    try:
        plain = TestClient(create_app(e, serve_frontend=False, token=TOKEN), base_url="http://127.0.0.1:8765")
        dev = TestClient(create_app(e, serve_frontend=False, token=TOKEN, dev_origins=["http://127.0.0.1:5173"]),
                         base_url="http://127.0.0.1:5173")
        vite = {"Origin": "http://127.0.0.1:5173", "X-MEDT-Token": TOKEN}
        assert plain.post("/api/control/stop", headers=vite).status_code == 403
        assert dev.post("/api/control/stop", headers=vite).status_code == 200
        assert dev.get("/api/session-token", headers={"Origin": "http://127.0.0.1:5173"}).status_code == 200
    finally:
        e.shutdown()


def test_websocket_foreign_origin_denied_and_own_origin_allowed(client):
    from starlette.websockets import WebSocketDisconnect
    client.post("/api/control/start", headers=H)
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/ws/live", headers={"Origin": "http://evil.example"}) as ws:
            ws.receive_text()
    with pytest.raises(WebSocketDisconnect):  # no Origin and no token
        with client.websocket_connect("/ws/live") as ws:
            ws.receive_text()
    with client.websocket_connect("/ws/live", headers={"X-MEDT-Token": TOKEN}) as ws:  # script with token
        assert json.loads(ws.receive_text())["type"] == "live"
    with client.websocket_connect("/ws/live", headers={"Origin": ORIGIN}) as ws:
        msg = None
        for _ in range(50):
            m = json.loads(ws.receive_text())
            if m.get("features"):
                msg = m
                break
    assert msg["freshness"] == "live" and len(msg["features"]["patches"]) == 24
    assert {"original", "gray", "edges"} <= set(msg["images"])
    assert msg["features"]["session_id"] == msg["status"]["session_id"]


def test_stopped_previews_not_distributed(client):
    client.post("/api/control/start", headers=H)
    assert wait_for(lambda: client.engine.processed > 3, 5)
    client.post("/api/control/stop", headers=H)
    time.sleep(0.6)
    with client.websocket_connect("/ws/live", headers={"Origin": ORIGIN}) as ws:
        m = json.loads(ws.receive_text())
    assert m["freshness"] == "none" and m["features"] is None and m["images"] == {}


def test_non_loopback_bind_refused(capsys):
    assert not is_loopback("0.0.0.0") and not is_loopback("192.168.1.5") and is_loopback("127.0.0.1")
    assert main(["--host", "0.0.0.0"]) == 2
    assert "refusing" in capsys.readouterr().err


# ------------------------------------------------------------------------------------- API-02
def test_request_body_limit(client):
    big = {"x": "a" * (MAX_BODY_BYTES + 10)}
    r = client.patch("/api/config", content=json.dumps(big), headers={**H, "Content-Type": "application/json"})
    assert r.status_code == 413


def test_internal_errors_not_exposed(client, monkeypatch):
    def boom():
        raise KeyError("C:\\secret\\path")

    monkeypatch.setattr(client.engine, "start", boom)
    r = client.post("/api/control/start", headers=H)
    assert r.status_code == 500 and "secret" not in r.text


def test_concurrent_probe_rejected(client, monkeypatch):
    import medt_sim.api as api_mod
    gate = threading.Event()
    monkeypatch.setattr(api_mod, "probe_webcams", lambda n: (gate.wait(5), [])[1])
    results = []
    t = threading.Thread(target=lambda: results.append(client.post("/api/sources/webcams/probe", headers=H).status_code))
    t.start()
    time.sleep(0.3)
    r2 = client.post("/api/sources/webcams/probe", headers=H)
    gate.set()
    t.join(5)
    assert r2.status_code == 409 and results == [200]


def test_subscriber_limit():
    e = Engine()
    try:
        app = create_app(e, serve_frontend=False, token=TOKEN, max_subscribers=1)
        from starlette.websockets import WebSocketDisconnect
        with TestClient(app, base_url="http://127.0.0.1:8765") as c:
            with c.websocket_connect("/ws/live", headers={"Origin": ORIGIN}) as ws1:
                ws1.receive_text()
                with pytest.raises(WebSocketDisconnect):
                    with c.websocket_connect("/ws/live", headers={"Origin": ORIGIN}) as ws2:
                        ws2.receive_text()
    finally:
        e.shutdown()


def test_media_listing_matches_opening(client, media):
    (media / "notes.txt").write_text("x")
    (media / "fake.mp4").mkdir()
    names = client.get("/api/sources").json()["video_files"]
    assert names == ["synthetic_clip.avi"]
    for n in names:
        assert client.patch("/api/config", json={"source": {"kind": "video", "video": {"file": n}}}, headers=H).status_code == 200


def test_symlink_outside_media_rejected(client, media, tmp_path):
    outside = tmp_path / "outside.mp4"
    outside.write_bytes(b"0")
    link = media / "link.mp4"
    try:
        link.symlink_to(outside)
    except OSError:
        pytest.skip("symlink creation not permitted on this platform/account")
    assert "link.mp4" not in client.get("/api/sources").json()["video_files"]
    r = client.patch("/api/config", json={"source": {"kind": "video", "video": {"file": "link.mp4"}}}, headers=H)
    assert r.status_code == 409


# ------------------------------------------------------------------------------- slow client
def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.mark.timing
def test_slow_websocket_client_does_not_block_processing():
    """A client that never reads must not slow processing or starve other clients."""
    from websockets.sync.client import connect

    engine = Engine()
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(create_app(engine, serve_frontend=False, port=port, token=TOKEN),
                                           host="127.0.0.1", port=port, log_level="warning"))
    th = threading.Thread(target=server.run, daemon=True)
    th.start()
    origin = f"http://127.0.0.1:{port}"
    try:
        assert wait_for(lambda: server.started, 10)
        engine.update_config({"visualization": {"preview_fps": 30}})
        engine.start()
        assert wait_for(lambda: engine.processed > 10, 5)
        with connect(f"ws://127.0.0.1:{port}/ws/live", max_size=None, origin=origin):  # never reads
            time.sleep(1.0)
            p0, t0 = engine.processed, time.monotonic()
            with connect(f"ws://127.0.0.1:{port}/ws/live", max_size=None, origin=origin) as fast:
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


def test_test_fault_hook_absent_unless_explicitly_enabled(client, monkeypatch):
    """Phase 2.4: /api/test/publisher-fault exists only with MEDT_SIM_ENABLE_TEST_HOOKS=1 and still needs the token."""
    assert client.post("/api/test/publisher-fault?on=true", headers=H).status_code in (404, 405)
    monkeypatch.setenv("MEDT_SIM_ENABLE_TEST_HOOKS", "1")
    e = Engine()
    try:
        with TestClient(create_app(e, serve_frontend=False, token=TOKEN), base_url="http://127.0.0.1:8765") as c:
            assert c.post("/api/test/publisher-fault?on=true", headers={"Origin": ORIGIN}).status_code == 403
            assert c.post("/api/test/publisher-fault?on=false", headers=H).status_code == 200
    finally:
        e.shutdown()
