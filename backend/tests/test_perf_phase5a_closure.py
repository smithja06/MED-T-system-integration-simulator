"""Phase 5A closure: an operational failure observed before a Cancel is never erased by it.

Uses the REAL native firmware host (legacy16 profile): the ``medt_fw_host`` child process is killed, the integrated
session reports the native EOF failure, then Cancel is submitted. Barriers are deterministic (runner hooks).
"""
import psutil
import pytest
from fastapi.testclient import TestClient

from medt_sim.api import create_app
from medt_sim.comms.runtime import CommsEngine
from medt_sim.engine import Engine
from medt_sim.integration import IntegrationCoordinator
from test_perf_phase5a1 import rig, wait  # noqa: F401  (shared fixture: asserts sessions retired, owner released)

NATIVE = "native firmware host failed"
TOKEN = "z" * 32
HDR = {"X-MEDT-Token": TOKEN}


def _kill_native() -> int:
    procs = [p for p in psutil.Process().children(recursive=True) if "medt_fw_host" in p.name()]
    for p in procs:
        p.kill()
    return len(procs)


def _native_left() -> int:
    return sum(1 for p in psutil.Process().children(recursive=True) if "medt_fw_host" in p.name())


def _phase(r):
    a = r.runner.status()["active"]
    return a["phase"] if a else None


def _result(r, eid):
    wait(lambda: r.idle() and r.runner.store.get(eid), 90)
    return r.runner.store.get(eid)


def _failed(r):
    s = r.ic.session
    return s is not None and NATIVE in str(s.error)


@pytest.fixture
def native_rig(rig):
    yield rig
    assert _native_left() == 0


def test_warmup_native_failure_then_cancel_stays_failed(native_rig):
    r = native_rig
    before = r.workstation()
    (eid,) = r.runner.enqueue([{"name": "wf", "profile": "legacy16", "warmup_s": 5.0, "measure_s": 2.0}])
    wait(lambda: _phase(r) == "warmup")
    assert _kill_native() == 1
    wait(lambda: _failed(r), 20)
    ack = r.runner.cancel()
    res = _result(r, eid)
    assert ack["cancelled_active"] == eid
    assert res["status"] == "failed" and NATIVE in res["reason"] and res["measurement"] is None
    assert res["operational_failure"]["phase"] == "warm-up" and NATIVE in res["operational_failure"]["error"]
    assert res["cancellation"] == {"acknowledged": True, "phase": "warmup", "status_without_cancellation": "failed",
                                   "failure_preserved": True}
    assert res["cleanup"]["stopped"] is True and res["cleanup"]["config_restored"] is True
    assert r.workstation() == before


def test_warmup_native_failure_without_cancel_fails(native_rig):
    r = native_rig
    (eid,) = r.runner.enqueue([{"name": "wf2", "profile": "legacy16", "warmup_s": 2.0, "measure_s": 2.0}])
    wait(lambda: _phase(r) == "warmup")
    _kill_native()
    res = _result(r, eid)
    assert res["status"] == "failed" and NATIVE in res["reason"] and "cancellation" not in res
    assert res["operational_failure"]["phase"] == "warm-up"


def test_measurement_native_failure_then_cancel_keeps_the_failure(native_rig):
    r = native_rig
    hold = {"go": False, "in": False}

    def tick(el):  # parked inside a measurement tick, after the tick's own state check
        if not hold["go"]:
            hold["in"] = True
            wait(lambda: hold["go"], 30)
    r.runner._test_hooks["measuring_tick"] = tick
    (eid,) = r.runner.enqueue([{"name": "mf", "profile": "legacy16", "warmup_s": 0.5, "measure_s": 30.0}])
    wait(lambda: hold["in"])
    _kill_native()
    wait(lambda: _failed(r), 20)
    ack = r.runner.cancel()
    hold["go"] = True
    res = _result(r, eid)
    assert ack["cancelled_active"] == eid
    # the classification it has without a Cancel (measurement-phase failure: incomplete), never "cancelled"
    assert res["status"] == "incomplete" and NATIVE in res["reason"]
    assert res["operational_failure"]["phase"] == "measurement"
    assert res["cancellation"]["failure_preserved"] is True and res["measurement"] is not None
    assert res["cleanup"]["config_restored"] is True


def test_failure_is_preserved_at_terminal_commitment(native_rig):
    r = native_rig
    acks = []
    r.runner._test_hooks["before_commit"] = lambda *a: acks.append(r.runner.cancel())
    (eid,) = r.runner.enqueue([{"name": "cf", "profile": "legacy16", "warmup_s": 2.0, "measure_s": 2.0}])
    wait(lambda: _phase(r) == "warmup")
    _kill_native()
    res = _result(r, eid)
    assert acks[0]["cancelled_active"] == eid
    assert res["status"] == "failed" and NATIVE in res["reason"]
    assert res["cancellation"]["acknowledged"] is True and res["cancellation"]["failure_preserved"] is True


def test_healthy_native_cancellations_remain_cancelled(native_rig):
    r = native_rig
    # warm-up
    (eid,) = r.runner.enqueue([{"name": "hw", "profile": "legacy16", "warmup_s": 5.0, "measure_s": 2.0}])
    wait(lambda: _phase(r) == "warmup")
    r.runner.cancel()
    res = _result(r, eid)
    assert res["status"] == "cancelled" and "operational_failure" not in res
    # teardown: the expected effects of stopping the native host are not a failure
    orig = r.ic.stop
    acks = []

    def stop(*a, **k):
        if not acks:
            acks.append(r.runner.cancel())
        return orig(*a, **k)
    r.ic.stop = stop
    (eid,) = r.runner.enqueue([{"name": "ht", "profile": "legacy16", "warmup_s": 0.5, "measure_s": 1.0}])
    res = _result(r, eid)
    r.ic.stop = orig
    assert acks[0]["cancelled_active"] == eid
    assert res["status"] == "cancelled" and "operational_failure" not in res
    assert res["cancellation"]["status_without_cancellation"] == "completed"
    assert res["cleanup"]["stopped"] is True and res["cleanup"]["config_restored"] is True


def test_api_warmup_failure_then_authenticated_cancel(tmp_path):
    e, c = Engine(), CommsEngine(join_timeout_s=2.0)
    ic = IntegrationCoordinator(e, c)
    app = create_app(e, serve_frontend=False, token=TOKEN, comms=c, integration=ic, results_dir=tmp_path / "res")
    with TestClient(app) as cl:
        runner = app.state.experiments
        eid = cl.post("/api/experiments/run", headers=HDR, json={"runs": [
            {"name": "api", "profile": "legacy16", "warmup_s": 5.0, "measure_s": 2.0}]}).json()["queued"][0]
        wait(lambda: (cl.get("/api/experiments").json()["active"] or {}).get("phase") == "warmup")
        _kill_native()
        wait(lambda: NATIVE in str(cl.get("/api/integrated/status").json().get("error")), 20)
        assert cl.post("/api/experiments/cancel").status_code in (401, 403)  # authentication still required
        ack = cl.post("/api/experiments/cancel", headers=HDR).json()
        wait(lambda: runner.active_id is None and runner.owner is None and runner.store.get(eid), 60)
        res = cl.get(f"/api/experiments/{eid}").json()
        assert ack["cancelled_active"] == eid and res["status"] == "failed" and NATIVE in res["reason"]
        hist = {h["id"]: h["status"] for h in cl.get("/api/experiments").json()["history"]}
        assert hist[eid] == "failed"
        assert ",failed," in cl.get(f"/api/experiments/export.csv?ids={eid}&table=summary").text.splitlines()[1]
    ic.shutdown()
    assert c.shutdown()["retired"]
    e.shutdown()
    assert _native_left() == 0
