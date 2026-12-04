"""Phase 5A closure: an operational failure observed before a Cancel must survive it.

Through the supported HTTP API (FastAPI TestClient, real token): start a ``legacy16`` experiment, terminate the REAL
native firmware host (``medt_fw_host`` child process), wait until ``/api/integrated/status`` reports the failure, then
submit an authenticated Cancel. Runs against the checkout it is executed from (``PYTHONPATH=backend``), so it shows the
defect at ``781a140`` and the correction afterwards.

    PYTHONPATH=backend python scripts/repro_phase5a_closure.py [case ...]
"""
from __future__ import annotations

import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

import psutil  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from medt_sim.api import create_app  # noqa: E402
from medt_sim.comms.runtime import CommsEngine  # noqa: E402
from medt_sim.engine import Engine  # noqa: E402
from medt_sim.integration import IntegrationCoordinator  # noqa: E402

TOKEN = "c" * 32
HDR = {"X-MEDT-Token": TOKEN}
RESULTS: list[tuple[str, bool]] = []


def report(case, ok, evidence):
    RESULTS.append((case, ok))
    print(f"[{'PASS' if ok else 'FAIL'}] {case}: {evidence}", flush=True)


def wait(pred, timeout=60.0):
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        v = pred()
        if v:
            return v
        time.sleep(0.05)
    raise TimeoutError("condition not reached")


def kill_native_host() -> int:
    procs = [p for p in psutil.Process().children(recursive=True) if "medt_fw_host" in p.name()]
    for p in procs:
        p.kill()
    return len(procs)


class Lab:
    def __init__(self):
        self.e, self.c = Engine(), CommsEngine(join_timeout_s=2.0)
        self.ic = IntegrationCoordinator(self.e, self.c)
        self.app = create_app(self.e, serve_frontend=False, token=TOKEN, comms=self.c, integration=self.ic,
                              results_dir=Path(tempfile.mkdtemp(prefix="medt-closure-")))
        self.cm = TestClient(self.app)
        self.cl = self.cm.__enter__()
        self.runner = self.app.state.experiments

    def phase(self):
        a = self.cl.get("/api/experiments").json()["active"]
        return a["phase"] if a else None

    def run(self, spec) -> str:
        r = self.cl.post("/api/experiments/run", headers=HDR, json={"runs": [spec]})
        assert r.status_code == 200, r.text
        return r.json()["queued"][0]

    def failed_status(self):
        st = self.cl.get("/api/integrated/status").json()
        return st if "native firmware host failed" in str(st.get("error")) else None

    def result(self, eid):
        wait(lambda: self.runner.active_id is None and self.runner.owner is None and self.runner.store.get(eid), 90)
        return self.cl.get(f"/api/experiments/{eid}").json()

    def close(self):
        self.runner._test_hooks.clear()
        self.cm.__exit__(None, None, None)
        self.ic.shutdown()
        self.c.shutdown()
        self.e.shutdown()


LEGACY = {"profile": "legacy16", "warmup_s": 5.0, "measure_s": 2.0}


def summary(r):
    return (f"status={r['status']} reason={r.get('reason')!r} operational_failure={r.get('operational_failure')} "
            f"cancellation={r.get('cancellation')} cleanup.stopped={r['cleanup']['stopped']} "
            f"config_restored={r['cleanup']['config_restored']}")


def case_warmup_failure_then_cancel():
    lab = Lab()
    try:
        eid = lab.run({"name": "warm-fail-cancel", **LEGACY})
        wait(lambda: lab.phase() == "warmup")
        n = kill_native_host()
        st = wait(lab.failed_status, 20)
        ack = lab.cl.post("/api/experiments/cancel", headers=HDR).json()
        r = lab.result(eid)
        ok = (n == 1 and ack["cancelled_active"] == eid and r["status"] == "failed"
              and "native firmware host failed" in (r.get("reason") or "")
              and (r.get("cancellation") or {}).get("acknowledged") is True and r["cleanup"]["stopped"]
              and r["cleanup"]["config_restored"] is True)
        report("warm-up native failure, then Cancel", ok,
               f"killed={n} | integrated status error={st.get('error')!r} | cancel ack={ack['cancelled_active']} | "
               + summary(r))
    finally:
        lab.close()


def case_warmup_failure_no_cancel():
    lab = Lab()
    try:
        eid = lab.run({"name": "warm-fail", **LEGACY})
        wait(lambda: lab.phase() == "warmup")
        kill_native_host()
        wait(lab.failed_status, 20)
        r = lab.result(eid)
        ok = r["status"] == "failed" and "native firmware host failed" in (r.get("reason") or "") \
            and "cancellation" not in r
        report("warm-up native failure, no Cancel", ok, summary(r))
    finally:
        lab.close()


def case_measurement_failure_then_cancel():
    lab = Lab()
    try:
        eid = lab.run({"name": "meas-fail-cancel", "profile": "legacy16", "warmup_s": 0.5, "measure_s": 30.0})
        wait(lambda: lab.phase() == "measuring")
        hold = {"go": False, "in": False}

        def tick(el):  # deterministic: the runner is parked inside a measurement tick (after its state check)
            if not hold["go"]:
                hold["in"] = True
                wait(lambda: hold["go"], 30)
        lab.runner._test_hooks["measuring_tick"] = tick
        wait(lambda: hold["in"])
        kill_native_host()
        wait(lab.failed_status, 20)
        ack = lab.cl.post("/api/experiments/cancel", headers=HDR).json()
        hold["go"] = True
        r = lab.result(eid)
        ok = (ack["cancelled_active"] == eid and r["status"] != "cancelled"
              and "native firmware host failed" in (r.get("reason") or "")
              and (r.get("cancellation") or {}).get("acknowledged") is True)
        report("measurement native failure, then Cancel", ok, summary(r))
    finally:
        lab.close()


def case_healthy_warmup_cancel():
    lab = Lab()
    try:
        eid = lab.run({"name": "healthy-cancel", **LEGACY})
        wait(lambda: lab.phase() == "warmup")
        lab.cl.post("/api/experiments/cancel", headers=HDR)
        r = lab.result(eid)
        ok = r["status"] == "cancelled" and not r.get("operational_failure") and r["cleanup"]["config_restored"]
        report("healthy warm-up Cancel", ok, summary(r))
    finally:
        lab.close()


CASES = {"warmup_fail_cancel": case_warmup_failure_then_cancel, "warmup_fail": case_warmup_failure_no_cancel,
         "measure_fail_cancel": case_measurement_failure_then_cancel, "healthy_cancel": case_healthy_warmup_cancel}

if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    for name in sys.argv[1:] or list(CASES):
        try:
            CASES[name]()
        except Exception as e:
            report(name, False, f"case raised {type(e).__name__}: {e}")
        print(f"   medt_fw_host processes left: {kill_native_host()}", flush=True)
    print(f"\n{sum(ok for _, ok in RESULTS)} of {len(RESULTS)} PASS")
    os._exit(0)
