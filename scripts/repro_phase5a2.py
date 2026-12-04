"""Phase 5A.2 reproductions: (1) acknowledged cancellation lost at result finalization, (2) packet-encode population
inconsistent with the timing observations at the window boundaries.

Runs against the checkout it is executed from (``PYTHONPATH=backend``), so the same script shows the defects at
``da066cd`` and their correction afterwards. Deterministic barriers are built only from mechanisms present in both
versions: wrapping the runner's counter marks (A, B), wrapping ``IntegrationCoordinator.stop`` (teardown), wrapping
``ResultStore.save``, and the runner's test hooks ``before_commit``/``after_commit`` when they exist. Encodes are
injected through the production ``CommsSession.record_encode`` exactly at a mark, using a ``time`` shim in the
experiments module (the mark's own clock read). The oracle records every encode of the run's comms session with its
producer timestamp, independently of the runner.

    PYTHONPATH=backend python scripts/repro_phase5a2.py [case ...]
"""
from __future__ import annotations

import os
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "scripts"))

from medt_sim.comms.runtime import CommsSession  # noqa: E402
from medt_sim.perf import experiments as X  # noqa: E402
from repro_phase5a1 import RESULTS, Rig, report, wait  # noqa: E402

HAS_COMMIT = hasattr(X.ExperimentRunner, "_commit_locked")


# ------------------------------------------------------------------------------------------------ 1 cancellation
def _cancel_case(point: str):
    r = Rig()
    seen: dict = {}
    try:
        def do_cancel():
            if "ack" in seen:
                return
            seen["ack"] = r.runner.cancel()  # what POST /api/experiments/cancel returns
            if point != "after_commit":
                try:
                    r.runner.enqueue([{"name": "competitor", "warmup_s": 0.2, "measure_s": 1.0}])
                    seen["competing_run"] = "admitted"
                except X.ExperimentBusy:
                    seen["competing_run"] = "refused (409)"

        marked = r.runner._counters
        calls = [0]

        def counters(s):
            calls[0] += 1
            if calls[0] == 2 and point == "before_B":
                do_cancel()
            out = marked(s)
            if calls[0] == 2 and point == "after_B":
                do_cancel()
            return out
        r.runner._counters = counters
        if point == "teardown":
            orig_stop = r.ic.stop

            def stop(*a, **k):
                do_cancel()
                return orig_stop(*a, **k)
            r.ic.stop = stop
        if point in ("before_commit", "after_commit"):
            if HAS_COMMIT:
                r.runner._test_hooks[point] = lambda *a: do_cancel()
            elif point == "before_commit":  # da066cd: the save IS the terminal commit
                orig_save = r.runner.store.save

                def save(res):
                    do_cancel()
                    return orig_save(res)
                r.runner.store.save = save
            else:
                report(f"1 cancel {point}", False, "no terminal-commit boundary exists in this version")
                return
        ids = r.runner.enqueue([{"name": "victim", "warmup_s": 0.5, "measure_s": 1.5},
                                {"name": "successor", "warmup_s": 0.2, "measure_s": 1.0}])
        wait(lambda: r.runner.active_id is None and not r.runner.status()["queue"]
             and r.runner.store.get(ids[0]) is not None, 60)
        res = r.runner.store.get(ids[0])
        ack = seen.get("ack") or {}
        acked = ack.get("cancelled_active") == ids[0]
        cleared = ids[1] in (ack.get("removed_from_queue") or []) and r.runner.store.get(ids[1]) is None
        stored = res["status"]
        if point == "after_commit":
            ok = (not acked) and stored == "completed" and res["complete"] is True and cleared
        else:
            ok = acked and stored == "cancelled" and res["complete"] is False and cleared \
                and seen.get("competing_run") == "refused (409)"
        report(f"1 cancel {point}", ok,
               f"acknowledged={acked} ({ack}) | competing run={seen.get('competing_run', 'n/a')} | successor "
               f"cleared={cleared} | stored status={stored} complete={res['complete']} reason={res.get('reason')!r}")
    finally:
        r.close()


# ------------------------------------------------------------------------------------------------ 2 encode population
class _TimeShim:
    """The experiments module's ``time``: injects one production encode right before or right after a mark's clock
    read (``perf_counter_ns`` is read only for marks A and B in the runner)."""

    def __init__(self, real):
        self.real, self.plan, self.n, self.cs = real, {}, 0, None

    def __getattr__(self, k):
        return getattr(self.real, k)

    def _inject(self):
        t = self.real.perf_counter_ns()
        with self.cs.lock:
            self.cs.record_encode(t, 0.01)

    def perf_counter_ns(self):
        self.n += 1
        mark = {1: "A", 2: "B"}.get(self.n)
        if mark and f"pre_{mark}" in self.plan:
            self._inject()
        t = self.real.perf_counter_ns()
        if mark and f"post_{mark}" in self.plan:
            self._inject()
        return t


def _encode_case(name: str, send_hz: float, plan: set, measure_s: float = 1.0):
    r = Rig()
    oracle: list[tuple[str, int]] = []
    orig_rec = CommsSession.record_encode

    def rec(self, t, ms):
        oracle.append((self.id, t))
        return orig_rec(self, t, ms)
    shim = _TimeShim(X.time)
    try:
        CommsSession.record_encode = rec
        X.time = shim
        shim.plan = plan

        def arm():
            wait(lambda: r.ic.session is not None and r.ic.session.comms is not None)
            shim.cs = r.ic.session.comms
        threading.Thread(target=arm, daemon=True).start()
        res = r.run({"name": name, "warmup_s": 0.5, "measure_s": measure_s, "send_hz": send_hz})
        a, b = res["measurement"]["window_ns"]["start"], res["measurement"]["window_ns"]["end"]
        cid = res["identities"]["comms_session_id"]
        exp = sum(1 for s, t in oracle if s == cid and a <= t <= b)
        pe = res["measurement"]["stats"]["packet_encode"]
        row = next(x.split(",") for x in X.export_csv([res], "stages").splitlines()[1:] if ",packet_encode," in x)
        hdr = X.export_csv([res], "stages").splitlines()[0].split(",")
        csv_offered = row[hdr.index("offered")] if "offered" in hdr else None
        ok = (pe.get("offered") == exp and pe["count"] == exp and pe["approximate"] is False
              and csv_offered == str(pe.get("offered")))
        report(f"2 encode {name}", ok,
               f"send_hz={send_hz} injected {sorted(plan)} | oracle in-window={exp} | offered={pe.get('offered')} "
               f"retained={pe['count']} approximate={pe['approximate']} history_missed={pe.get('history_missed')} "
               f"population={pe.get('population')!r} | CSV offered={csv_offered}")
    finally:
        X.time = shim.real
        CommsSession.record_encode = orig_rec
        r.close()


CASES = {
    "cancel_before_B": lambda: _cancel_case("before_B"),
    "cancel_after_B": lambda: _cancel_case("after_B"),
    "cancel_teardown": lambda: _cancel_case("teardown"),
    "cancel_before_commit": lambda: _cancel_case("before_commit"),
    "cancel_after_commit": lambda: _cancel_case("after_commit"),
    "enc_after_A_0.5Hz": lambda: _encode_case("after_A_0.5Hz", 0.5, {"post_A"}),
    "enc_after_B_0.5Hz": lambda: _encode_case("after_B_0.5Hz", 0.5, {"post_B"}),
    "enc_after_A_20Hz": lambda: _encode_case("after_A_20Hz", 20.0, {"post_A"}),
    "enc_after_B_20Hz": lambda: _encode_case("after_B_20Hz", 20.0, {"post_B"}),
    "enc_all_boundaries_20Hz": lambda: _encode_case("all_20Hz", 20.0, {"pre_A", "post_A", "pre_B", "post_B"}),
}

if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    for name in sys.argv[1:] or list(CASES):
        try:
            CASES[name]()
        except Exception as e:
            report(name, False, f"case raised {type(e).__name__}: {e}")
    print(f"\n{sum(ok for _, ok, _ in RESULTS)} of {len(RESULTS)} PASS")
    os._exit(0)
