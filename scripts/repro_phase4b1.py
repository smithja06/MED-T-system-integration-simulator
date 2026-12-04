"""Phase 4B.1 reproductions through the PUBLIC API (FastAPI app, real engines, real native host).

Both blockers from the independent Phase 4B review at 2aacb0f:

1. ``vision_grid``: an authenticated ``PATCH /api/config`` (grid 4x4) passes the ownership check, is delayed before it
   executes, and integrated Start acquires the engines meanwhile. At 2aacb0f the delayed request then changes the
   running experimental session's grid to 4x4 (16-patch packets rejected by the 24-patch receiver).
2. ``comms_source``: the same schedule with ``PATCH /api/comms/config`` (pattern fill, state 8). At 2aacb0f it
   replaces the integrated classifier source; wire state 8 reaches all 24 motors with no classification provenance.
3. ``failed_start``: integrated Start (legacy16) with a real native EOF before promotion while the stdout reader is
   held. At 2aacb0f the comms session is retained in start_failed but integrated Stop returns 200 without releasing it.

The delay is injected by wrapping the engine method the standalone request will call (``Engine.update_config`` /
``CommsEngine.update_config``), so the same script runs unchanged against the old and the fixed code: the wrapper
runs AFTER the route's ownership check in both. With the fix the check and the wrapped mutation are one critical
section under the operation gate, so integrated Start waits for it instead of overtaking it.

Run: ``PYTHONPATH=backend .venv/Scripts/python scripts/repro_phase4b1.py``. Exit code 0 = all PASS.
"""
from __future__ import annotations

import sys
import threading
import time

from fastapi.testclient import TestClient

from medt_sim.api import create_app
from medt_sim.comms import native_host
from medt_sim.comms.runtime import CommsEngine
from medt_sim.engine import Engine
from medt_sim.integration import IntegrationCoordinator

TOKEN = "r" * 32
HDR = {"X-MEDT-Token": TOKEN}


def rig(**ckw):
    e, c = Engine(), CommsEngine(**ckw)
    ic = IntegrationCoordinator(e, c)
    e.update_config({"source": {"kind": "synthetic", "synthetic": {"scene": "global_translation"}}})
    app = create_app(e, serve_frontend=False, token=TOKEN, comms=c, integration=ic)
    return e, c, ic, app


def finish(e, c, ic):
    try:
        ic.shutdown()
    finally:
        c.shutdown()
        e.shutdown()


def wait_for(pred, timeout=8.0):
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        if pred():
            return True
        time.sleep(0.02)
    return False


def delayed(obj, name, match):
    """Wrap obj.<name> so the first call whose patch satisfies ``match`` blocks until released."""
    orig = getattr(obj, name)
    reached, release = threading.Event(), threading.Event()

    def wrapper(patch, *a, **k):
        if match(patch) and not reached.is_set():
            reached.set()
            release.wait(15)
        return orig(patch, *a, **k)
    setattr(obj, name, wrapper)
    return reached, release


def overlap(cl, standalone_req, reached, release):
    """Standalone request (delayed after its check) overlapping integrated Start. Returns both responses and whether
    Start completed while the standalone request was still held."""
    out = {}
    ta = threading.Thread(target=lambda: out.update(a=standalone_req()))
    ta.start()
    assert reached.wait(10), "standalone request never reached the engine"
    tb = threading.Thread(target=lambda: out.update(b=cl.post("/api/integrated/start", headers=HDR)))
    tb.start()
    tb.join(3.0)
    overtook = not tb.is_alive()  # Start finished while the standalone mutation was still pending
    release.set()
    ta.join(15)
    tb.join(30)
    return out["a"], out["b"], overtook


def case_vision_grid():
    e, c, ic, app = rig()
    reached, release = delayed(e, "update_config", lambda p: (p.get("grid") or {}).get("mode") == "4x4")
    try:
        with TestClient(app) as cl:
            a, b, overtook = overlap(cl, lambda: cl.patch("/api/config", headers=HDR, json={"grid": {"mode": "4x4"}}),
                                     reached, release)
            running = b.status_code == 200 and ic.session is not None
            wait_for(lambda: c.session is not None and c.session.counts["generated"] >= 6)
            st = cl.get("/api/integrated/status").json()
            grid = e.config.grid.mode
            rejected = st["comms"]["counts"]["rejected"] if st.get("comms") else None
            ok = running and grid == "6x4" and rejected == 0 and st["counts"]["motor_applications"] > 0
            return ok, (f"standalone PATCH /api/config -> {a.status_code}; integrated Start -> {b.status_code} "
                        f"(overtook the pending standalone mutation: {overtook}); running grid {grid}; receiver "
                        f"rejected {rejected}; motor applications {st['counts']['motor_applications']}")
    finally:
        release.set()
        finish(e, c, ic)


def case_comms_source():
    e, c, ic, app = rig()
    reached, release = delayed(c, "update_config", lambda p: p.get("state") == 8)
    try:
        with TestClient(app) as cl:
            a, b, overtook = overlap(cl, lambda: cl.patch("/api/comms/config", headers=HDR,
                                                          json={"pattern": "fill", "state": 8}), reached, release)
            wait_for(lambda: ic.session is not None and ic.session.counts["motor_applications"] >= 6)
            s = ic.session
            src = type(c.session.source).__name__ if c.session else None
            hist = list(c.session.history) if c.session else []
            unprov = [r["packet_seq"] for r in hist if not (r.get("source_frame") or {}).get("integrated_session_id")]
            apps = list(s.applications) if s else []
            bad_apps = [x["packet_seq"] for x in apps if x["result_seq"] is None]
            ok = b.status_code == 200 and src == "ClassifierStateSource" and not unprov and not bad_apps and apps
            return ok, (f"standalone PATCH /api/comms/config -> {a.status_code}; integrated Start -> {b.status_code} "
                        f"(overtook: {overtook}); comms source {src}; unprovenanced packets {len(unprov)}; "
                        f"motor applications without classification provenance {len(bad_apps)} of {len(apps)}")
    finally:
        release.set()
        finish(e, c, ic)


def case_failed_start():
    if native_host.find_executable()[0] is None:
        return True, "SKIPPED: native host unavailable"
    e, c, ic, app = rig(join_timeout_s=1.0, close_grace_s=0.3)
    hold = threading.Event()

    def before_promotion(cs):
        h = cs.host

        def reader_hook(stream):
            if stream == "stdout":
                hold.wait(30)
        h.test_hooks["reader_before_exit"] = reader_hook
        h.proc.kill()
        h.proc.wait(5)
        rec = h.readers["stdout"]
        wait_for(lambda: rec.body_done and h.failed is not None, 3)
    c._test_hooks["comms_before_promotion"] = before_promotion
    host = {}
    try:
        with TestClient(app) as cl:
            cl.patch("/api/integrated/config", headers=HDR, json={"profile": "legacy16"})
            r1 = cl.post("/api/integrated/start", headers=HDR)
            c._test_hooks.clear()
            cs = c.session
            host["h"] = cs.host if cs is not None else None
            owned = ic.session is not None and ic.session.comms is cs and cs is not None
            r2 = cl.post("/api/integrated/stop", headers=HDR)
            still = c.session is not None and c.session.state
            r3 = cl.post("/api/integrated/start", headers=HDR)
            hold.set()
            r4 = cl.post("/api/integrated/stop", headers=HDR)
            h = host["h"]
            released = h is not None and h.released and not h.alive
            r5 = cl.post("/api/integrated/start", headers=HDR)
            r6 = cl.post("/api/integrated/stop", headers=HDR)
            ok = (r1.status_code >= 400 and owned and r2.status_code == 500 and still == "start_failed"
                  and r3.status_code == 409 and r4.status_code == 200 and c.session is None and released
                  and ic.session is None and r5.status_code == 200 and r6.status_code == 200)
            return ok, (f"Start -> {r1.status_code} {r1.json().get('error')}; integrated owns the retained comms "
                        f"session: {owned}; Stop with reader held -> {r2.status_code} (comms {still}); replacement "
                        f"Start -> {r3.status_code}; Stop after release -> {r4.status_code}; native host released "
                        f"{released}; comms session {c.session}; next Start -> {r5.status_code}, Stop -> "
                        f"{r6.status_code}")
    finally:
        hold.set()
        c._test_hooks.clear()
        if c.session is not None:  # leave no process behind even when the old code needs a standalone Stop
            try:
                c.stop()
            except Exception:
                pass
        finish(e, c, ic)


def main() -> int:
    fails = 0
    for name, fn in (("vision_grid", case_vision_grid), ("comms_source", case_comms_source),
                     ("failed_start", case_failed_start)):
        ok, detail = fn()
        fails += not ok
        print(f"{'PASS' if ok else 'FAIL'} {name}: {detail}")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
