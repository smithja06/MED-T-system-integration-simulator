"""Phase 3 runtime integration: session-owned comms, native subprocess lifecycle, traces, faults, API security."""
import json
import threading
import time

import pytest
from fastapi.testclient import TestClient

from medt_sim.api import create_app
from medt_sim.comms import native_host, runtime as rt
from medt_sim.comms.runtime import CommsEngine, CommsStopTimeout, CommsUnavailable
from medt_sim.engine import Engine

from conftest import wait_for

TOKEN = "t"
ORIGIN = "http://127.0.0.1:8765"
H = {"X-MEDT-Token": TOKEN, "Origin": ORIGIN}


def native_or_skip():
    exe, why = native_host.find_executable()
    if exe is None:
        pytest.skip(f"native host unavailable: {why}")


@pytest.fixture
def ce():
    e = CommsEngine(join_timeout_s=0.5, ipc_timeout_s=1.0)
    yield e
    e._test_hooks.clear()
    try:
        e.shutdown()
    except Exception:
        pass


# ---------------------------------------------------------------------------------- ownership
def test_native_session_owns_and_retires_its_subprocess(ce):
    native_or_skip()
    s = ce.start()
    proc = s.host.proc
    assert proc.poll() is None and ce.send_once()["result"] == "accepted"
    ce.stop()
    assert proc.poll() is not None and ce.session is None and s.host.exit_info == "quit"
    s2 = ce.start()  # replacement never inherits the old process
    assert s2.id != s.id and s2.host.proc.pid != proc.pid and s2.host.proc.poll() is None
    ce.stop()


def test_packet_identity_and_wire_id_wrap(ce):
    native_or_skip()
    s = ce.start()
    s.wire_id = 65534
    recs = [ce.send_once() for _ in range(4)]
    assert [r["wire_frame_id"] for r in recs] == [65534, 65535, 0, 1]
    assert [r["packet_seq"] for r in recs] == [0, 1, 2, 3]  # host sequence never wraps or repeats
    assert all(r["result"] == "accepted" and r["session_id"] == s.id for r in recs)
    ce.stop()
    s2 = ce.start()
    r = ce.send_once()
    assert r["wire_frame_id"] == 0 and r["session_id"] == s2.id  # same wire id, different identity
    assert ce.packet(s.id, 2)["wire_frame_id"] == 0 and ce.packet(s2.id, 0)["session_id"] == s2.id


def test_trace_record_contents_and_time_domains(ce):
    native_or_skip()
    ce.update_config({"pattern": "single", "patch": 1, "state": 10})
    ce.start()
    r = ce.send_once()
    assert r["source_type"] == "pattern:single" and r["source_frame"] is None  # no fabricated camera origin
    assert r["raw_hex"].startswith("01") and len(bytes.fromhex(r["wire_hex"])) == 15 and r["crc"] == bytes.fromhex(r["raw_hex"])[-1]
    assert r["vt_tx_start_us"] == 0 and r["vt_rx_complete_us"] == pytest.approx(1302.083, abs=0.01)
    assert r["serialization_us"] == pytest.approx(1302.083, abs=0.01)
    assert r["reason_basis"] == "firmware_observed"
    assert r["stage"] == "applied" and r["vt_delivered_us"] == 1303 and r["receiver_time_basis"] == "firmware_consumed_by_window_end"
    assert r["vt_applied_us"] >= r["vt_rx_complete_us"] and r["ipc_ms"] > 0 and r["host_enqueue_ns"] >= 0
    out = ce.snapshot()["output"]
    assert out["last_applied_seq"] == 0 and max(range(16), key=lambda i: out["led_on"][i]) == 4  # transpose: p=1 -> LED(1,0)


def test_stop_during_continuous_transmission(ce):
    native_or_skip()
    s = ce.start()
    ce.set_continuous(True)
    w = s.workers[0]
    assert wait_for(lambda: s.counts["generated"] >= 5, 5)
    ce.stop()
    assert not w.alive and not s.workers and not s.host.alive and ce.session is None


def test_stop_while_worker_blocked_before_ipc_retires_truthfully(ce):
    native_or_skip()
    s = ce.start()
    gate, reached = threading.Event(), threading.Event()

    def hook():
        reached.set()
        gate.wait(10)

    ce.set_continuous(True)
    w = s.workers[0]
    ce._test_hooks["comms_before_ipc"] = hook
    assert reached.wait(5)
    with pytest.raises(CommsStopTimeout):
        ce.stop()
    # Phase 3.2: the native host is NOT closed underneath a live worker (it may be about to do IPC)
    assert ce.session is s and s.state == "retiring" and s.host.alive and w.alive
    with pytest.raises(CommsStopTimeout):
        ce.start()  # no replacement while retiring
    ce._test_hooks.clear()
    gate.set()  # worker resumes, completes its IPC against the still-open host, sees its token and exits
    w.thread.join(5)
    assert not w.alive
    ce.stop()
    assert ce.session is None and not s.host.alive and s.host.proc.poll() is not None


def test_unexpected_native_exit_is_reported_not_hidden(ce):
    native_or_skip()
    s = ce.start()
    ce.send_once()
    s.host.proc.kill()
    s.host.proc.wait(5)
    s.host.readers["stdout"].thread.join(5)  # the reader sees EOF
    # Phase 3.9: an unexpected EOF fails the host and halts the session AT ONCE (it is never advertised as healthy
    # until a later request happens to notice); the earlier, genuinely completed packet keeps its outcome
    assert s.state == "error" and "native firmware host failed" in s.error and s.host.failed
    with pytest.raises(RuntimeError, match="no running comms session"):
        ce.send_once()
    assert s.history[-1]["result"] == "accepted" and len(s.history) == 1
    ce.stop()
    assert ce.session is None


def test_native_unavailable_reported_and_experimental_still_works(ce, monkeypatch):
    monkeypatch.setattr(rt, "find_executable", lambda: (None, "native firmware host not built"))
    with pytest.raises(CommsUnavailable):
        ce.start()
    assert ce.snapshot()["state"] == "error"
    ce.update_config({"profile": "experimental24"})
    s = ce.start()
    assert s.host is None and ce.send_once()["result"] == "accepted"


def test_faults_produce_testable_outcomes_and_preserve_state(ce):
    native_or_skip()
    ce.update_config({"pattern": "fill", "state": 10})
    s = ce.start()
    ce.send_once()
    good = ce.snapshot()["output"]["depth"]
    ce.stop()
    ce.update_config({"uart": {"corrupt_probability": 1.0, "seed": 4}, "pattern": "fill", "state": 0})
    s = ce.start()
    ce.send_once()  # first corrupt frame
    recs = [ce.send_once() for _ in range(6)]
    assert all(r["result"] in ("rejected", "incomplete") for r in recs) and all(r["fault"] == "corrupt" for r in recs)
    assert any(r["reason_basis"] == "host_inferred" for r in recs)
    ce.stop()
    ce.update_config({"uart": {"corrupt_probability": 0.0, "drop_probability": 1.0}})
    ce.start()
    r = ce.send_once()
    assert r["result"] == "dropped" and r["transmitted_hex"] == ""
    assert good == [100] * 16


def test_experimental_profile_isolated_and_labelled(ce):
    ce.update_config({"profile": "experimental24", "pattern": "checkerboard"})
    s = ce.start()
    r = ce.send_once()
    snap = ce.snapshot()
    assert s.host is None and r["patch_count"] == 24 and r["wire_bytes"] == 19
    assert snap["session"]["label"].startswith("Experimental 24-patch compatibility receiver")
    assert snap["output"]["states"] == r["states"] and "No motor model in this workspace" in snap["output"]["output_note"]
    with pytest.raises(RuntimeError, match="stop the comms session"):
        ce.update_config({"profile": "legacy16"})  # receiver modes cannot be swapped under a live session


def test_bounded_history_and_counters(ce):
    ce.update_config({"profile": "experimental24"})
    s = ce.start()
    for _ in range(rt.HISTORY + 25):
        ce.send_once()
    assert len(s.history) == rt.HISTORY and s.counts["generated"] == rt.HISTORY + 25
    assert s.counts["accepted"] == rt.HISTORY + 25 and s.counts["bytes_delivered"] == 19 * (rt.HISTORY + 25)


def test_obsolete_publication_rejected_and_stop_clears_output(ce):
    ce.update_config({"profile": "experimental24"})
    s = ce.start()
    ce.send_once()
    real = ce.snapshot
    armed = {"on": True}

    def snapshot_then_invalidate(sess=None, history=40):
        snap = real(sess, history)
        if armed["on"]:
            armed["on"] = False
            ce._invalidate()  # a lifecycle transition lands between snapshot and commit
        return snap

    ce.snapshot = snapshot_then_invalidate
    seq_before = ce.latest_message()[0]
    assert ce.publish_once() is False  # obsolete attempt discarded at commit
    assert ce.latest_message()[0] == seq_before + 1  # only the invalidation committed
    ce.snapshot = real
    assert ce.publish_once() is True
    ce.stop()
    m = json.loads(ce.latest_message()[1])
    assert m["session"]["id"] == s.id and m["state"] == "idle" and m["output"] is None  # no stale output as current


def test_manual_comms_without_camera():
    vision = Engine()
    ce = CommsEngine()
    try:
        ce.update_config({"profile": "experimental24", "pattern": "manual", "manual_states": [0, 1, 2, 4, 5, 6, 8, 9] * 3})
        ce.start()
        r = ce.send_once()
        assert vision.state == "idle" and r["result"] == "accepted" and r["source_type"] == "manual"
    finally:
        ce.shutdown()
        vision.shutdown()


# ------------------------------------------------------------------------------------- API
@pytest.fixture
def client():
    e = Engine()
    c = CommsEngine()
    app = create_app(e, serve_frontend=False, token=TOKEN, comms=c)
    with TestClient(app, base_url="http://127.0.0.1:8765") as tc:
        tc.comms = c
        yield tc
    c.shutdown()
    e.shutdown()


@pytest.mark.parametrize("path", ["/api/comms/start", "/api/comms/stop", "/api/comms/send", "/api/comms/advance",
                                  "/api/comms/continuous?on=true"])
def test_comms_routes_require_token(client, path):
    assert client.post(path, headers={"Origin": ORIGIN}).status_code == 403
    assert client.post(path, headers={"X-MEDT-Token": TOKEN, "Origin": "http://evil.example"}).status_code == 403


def test_comms_api_flow_and_validation(client):
    assert client.patch("/api/comms/config", json={"profile": "experimental24", "manual_states": [0] * 16,
                                                   "pattern": "manual"}, headers=H).status_code == 422
    assert client.patch("/api/comms/config", json={"uart": {"baud": 10}}, headers=H).status_code == 422
    assert client.patch("/api/comms/config", json={"profile": "experimental24"}, headers=H).status_code == 200
    assert client.post("/api/comms/send", headers=H).status_code == 409  # no session
    assert client.post("/api/comms/start", headers=H).json()["state"] == "running"
    r = client.post("/api/comms/send", headers=H).json()
    assert r["result"] == "accepted"
    sid = r["session_id"]
    assert client.get(f"/api/comms/packets/{sid}/0").json()["wire_hex"] == r["wire_hex"]
    assert client.get("/api/comms/packets/../../x/0").status_code in (404, 422)
    assert client.post("/api/comms/stop", headers=H).json()["state"] == "idle"


def test_comms_websocket_origin_policy(client):
    from starlette.websockets import WebSocketDisconnect
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/ws/comms", headers={"Origin": "http://evil.example"}) as ws:
            ws.receive_text()
    with client.websocket_connect("/ws/comms", headers={"Origin": ORIGIN}) as ws:
        m = json.loads(ws.receive_text())
    assert m["type"] == "comms" and "native" in m
