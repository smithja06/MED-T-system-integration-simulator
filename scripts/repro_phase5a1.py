"""Phase 5A.1 reproductions of the six independent-review findings (plus the export detail).

Runs against the checkout it is executed from (``PYTHONPATH=backend``), so the same script shows the defects at
``0d574cb`` and their correction afterwards. Only mechanisms present in both versions are used: an EventBus
subscriber, wrapping the runner's counter marks, wrapping ``IntegrationCoordinator.stop``, the runner's
``measuring_tick`` hook, the result store and ``compare``.

    PYTHONPATH=backend python scripts/repro_phase5a1.py [case ...]

Each case prints PASS (finding corrected) or FAIL (finding reproduced) with the evidence.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from medt_sim.comms import runtime as comms_runtime  # noqa: E402
from medt_sim.comms.runtime import CommsEngine  # noqa: E402
from medt_sim.engine import Engine  # noqa: E402
from medt_sim.integration import IntegrationCoordinator  # noqa: E402
from medt_sim.perf import experiments as X  # noqa: E402
from medt_sim.perf.live import EventBus, LiveMetrics  # noqa: E402
from medt_sim.perf.stats import summarize  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def report(case, ok, evidence):
    RESULTS.append((case, ok, evidence))
    print(f"[{'PASS' if ok else 'FAIL'}] {case}: {evidence}", flush=True)


def wait(pred, timeout=60.0):
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        if pred():
            return True
        time.sleep(0.02)
    raise TimeoutError("condition not reached")


class Rig:
    def __init__(self):
        self.tmp = tempfile.mkdtemp(prefix="medt-5a1-")
        self.e, self.c = Engine(), CommsEngine(join_timeout_s=2.0)
        self.ic = IntegrationCoordinator(self.e, self.c)
        self.bus = EventBus()
        self.e.event_sink = self.ic.event_sink = self.bus
        self.live = LiveMetrics(self.e, self.c, self.ic, self.bus)
        self.runner = X.ExperimentRunner(self.e, self.c, self.ic, self.bus, X.ResultStore(Path(self.tmp)),
                                         live=self.live)
        self.marks: list[int] = []
        orig = self.runner._counters

        def marked(s):
            out = orig(s)
            self.marks.append(out["t_ns"])
            return out
        self.runner._counters = marked

    def run(self, spec, timeout=90):
        ids = self.runner.enqueue([spec])
        wait(lambda: self.runner.active_id is None and self.runner.store.get(ids[0]) is not None, timeout)
        return self.runner.store.get(ids[0])

    def close(self):
        try:
            self.runner.shutdown()
        finally:
            if self.ic.session is not None:
                try:
                    self.ic.stop(owner=self.ic.experiment_owner)
                except Exception:
                    pass
            self.ic.shutdown()
            self.c.shutdown()
            self.e.shutdown()


FAST = {"warmup_s": 1.0, "measure_s": 2.0}


# ----------------------------------------------------------------------------------------------- 2A window
def case_window():
    r = Rig()
    try:
        oracle = []

        def delay(ev):  # delivery to every LATER subscriber (the run's collector) is delayed by 120 ms
            if ev.get("ev") == "completed":
                oracle.append((ev["session"], ev["end_ns"], ev["stage_ms"]["total"]))
                time.sleep(0.12)
        r.bus.add(delay)
        res = r.run({"name": "window", **FAST})
        a, b = r.marks[0], r.marks[1]
        sess = set(res["identities"]["vision_session_ids"])
        inside = [t for s, e, t in oracle if s in sess and a <= e <= b]
        exp = summarize(inside, "ms")
        got = res["measurement"]["stats"]["total"]
        ok = got["count"] == exp["count"] and got["mean"] == exp["mean"]
        report("2A measurement window", ok,
               f"oracle (end_ns in [A,B]) count={exp['count']} mean={exp['mean']} | saved count={got['count']} "
               f"mean={got['mean']} (warm-up/teardown samples before A: "
               f"{sum(1 for s, e, _ in oracle if s in sess and e < a)}, after B: "
               f"{sum(1 for s, e, _ in oracle if s in sess and e > b)})")
    finally:
        r.close()


# ----------------------------------------------------------------------------------------------- 2B warm-up loss
def case_warmup_loss():
    comms_runtime.RX_APPLIED_LOG = 2
    r = Rig()
    try:
        held = threading.Event()
        held.set()
        orig = r.ic._apply_receiver_events
        r.ic._apply_receiver_events = lambda s: None if held.is_set() else orig(s)

        def release():
            wait(lambda: r.ic.session is not None and r.ic.session.comms is not None
                 and r.ic.session.comms.rx_applied_total >= 8)
            held.clear()
        threading.Thread(target=release, daemon=True).start()
        res = r.run({"name": "warmup-loss", "warmup_s": 3.0, "measure_s": 2.0})
        traj = res["measurement"]["trajectory"] if res.get("measurement") else None
        lost_session = (res.get("measurement") or {}).get("cumulative_at_end", {}).get("integrated", {}) \
            .get("rx_events_lost")
        ok = res["status"] != "completed" and traj is not None and traj.get("complete") is False
        report("2B warm-up receiver loss", ok, f"status={res['status']} trajectory={traj} "
                                               f"session lost at end={lost_session}")
    finally:
        comms_runtime.RX_APPLIED_LOG = 4096
        r.close()


# ----------------------------------------------------------------------------------------------- 2C live isolation
def case_live_isolation():
    r = Rig()
    try:
        r.ic.update_config({"uart": {"delivery_delay_us": 0}})
        s1 = r.ic.start()
        wait(lambda: s1.counts["motor_applications"] >= 20)
        r.ic.stop()
        r.ic.update_config({"uart": {"delivery_delay_us": 10_000}})
        s2 = r.ic.start()
        wait(lambda: s2.counts["motor_applications"] >= 5)
        with s2.comms.lock:
            new = [a["vt_applied_us"] - a["vt_enqueue_us"] for a in s2.comms.rx_applied
                   if a.get("vt_enqueue_us") is not None]
        snap = r.live.snapshot()["virtual"]["virtual_enqueue_to_applied"]
        r.ic.stop()
        r.live.sample_once()
        idle = r.live.series[-1]["virtual_enqueue_to_applied_us"]
        live_mean = snap["mean"]
        new_mean = sum(new) / len(new) if new else None
        ok = live_mean is not None and new_mean is not None and abs(live_mean - new_mean) < 5.0 and idle is None
        report("2C live session isolation", ok,
               f"new-session enqueue->applied mean={new_mean} us | live mean={live_mean} us | idle point={idle}")
    except KeyError as e:
        report("2C live session isolation", False, f"application record lacks {e}")
    finally:
        if r.ic.session is not None:
            r.ic.stop()
        r.close()


# ----------------------------------------------------------------------------------------------- 2D JPEG
def case_jpeg_disabled():
    r = Rig()
    try:
        r.e.update_config({"visualization": {"send_images": False}})
        res = r.run({"name": "jpeg-off", **FAST})
        n = res["measurement"]["stats"]["jpeg_encode"]["count"]
        report("2D disabled JPEG timing", n == 0, f"send_images=false, jpeg_encode samples={n}")
    finally:
        r.close()


# ----------------------------------------------------------------------------------------------- 2E packets
def case_packet_bound():
    """5,300 genuine V1 + COBS encodes recorded in the live comms session during the measurement window (the send
    rate is capped at 60 Hz and a run at most 120 s, so the overflow is injected through the production record)."""
    from medt_sim.comms import v1
    r = Rig()
    try:
        done = {}

        def hook(el):
            if el > 0.2 and "n" not in done:
                cs = r.ic.session.comms
                for i in range(5300):
                    t = time.perf_counter_ns()
                    wire = v1.cobs_frame(v1.raw_frame(i % 256, [i % 3] * 24))
                    t2 = time.perf_counter_ns()
                    with cs.lock:
                        if hasattr(cs, "record_encode"):
                            cs.record_encode(t2, (t2 - t) / 1e6)
                        else:
                            cs.encode_ms.append((t2, (t2 - t) / 1e6))
                done["n"] = 5300
        r.runner._test_hooks["measuring_tick"] = hook
        res = r.run({"name": "packets", "warmup_s": 0.5, "measure_s": 2.0})
        pe = res["measurement"]["stats"]["packet_encode"]
        gen = res["measurement"]["counters"]["comms"]["generated"]
        total = gen + 5300
        ok = pe["offered"] == total and pe["approximate"] is True
        report("2E bounded packet statistics", ok, f"encodes in window={total} (5300 injected + {gen} generated) | "
                                                   f"offered={pe['offered']} retained count={pe['count']} "
                                                   f"approximate={pe['approximate']}")
    finally:
        r.close()


# ----------------------------------------------------------------------------------------------- 3A restore
def case_restore():
    r = Rig()
    try:
        r.c.update_config({"send_hz": 7.0})
        before = r.c.config.model_dump()
        res = r.run({"name": "restore", **FAST, "send_hz": 25})
        after = r.c.config.model_dump()
        diff = sorted(k for k in before if k != "revision" and before[k] != after[k])
        report("3A complete configuration restore", not diff,
               f"config_restored={res['cleanup'].get('config_restored')} | standalone comms fields changed: {diff}")
    finally:
        r.close()


def case_teardown_race():
    r = Rig()
    try:
        r.e.update_config({"preprocessing": {"process_width": 288}})
        orig = r.ic.stop
        seen = {}

        def stop_then_edit(*a, **k):
            out = orig(*a, **k)
            try:
                r.ic.route_vision_config({"preprocessing": {"process_width": 416}})  # what PATCH /api/config runs
                seen["edit"] = "accepted"
            except Exception as e:
                seen["edit"] = f"refused ({type(e).__name__})"
            return out
        r.ic.stop = stop_then_edit
        r.run({"name": "teardown", **FAST, "process_width": 160})
        w = r.e.config.preprocessing.process_width
        ok = seen.get("edit", "").startswith("refused") or w == 416
        report("3B teardown ownership", ok, f"edit during teardown: {seen.get('edit')}; final width={w} "
                                            f"(an accepted 416 edit must not be overwritten)")
    finally:
        r.close()


def case_cancel_run():
    r = Rig()
    try:
        seen = {}

        def hook(el):
            if el > 0.3 and "done" not in seen:
                seen["done"] = True
                seen["cancel"] = r.runner.cancel()
                try:
                    seen["run"] = r.runner.enqueue([{"name": "late", "warmup_s": 0.2, "measure_s": 1.0}])
                except Exception as e:
                    seen["run"] = f"refused ({type(e).__name__})"
        r.runner._test_hooks["measuring_tick"] = hook
        ids = r.runner.enqueue([{"name": "victim", "warmup_s": 0.3, "measure_s": 6.0}])
        wait(lambda: r.runner.store.get(ids[0]) is not None, 60)
        wait(lambda: r.runner.active_id is None, 60)
        st = r.runner.store.get(ids[0])["status"]
        report("3C cancel versus run", st == "cancelled",
               f"cancel acknowledged for {seen.get('cancel', {}).get('cancelled_active')}; new run: {seen.get('run')}; "
               f"victim status={st}")
    finally:
        r.close()


# ----------------------------------------------------------------------------------------------- 4A provenance
def case_normalization():
    from medt_sim.tactile.contracts import NormalizationConfig
    r = Rig()
    try:
        # workstation: edge.clip=false; the experiment edits only the edge range
        r.ic.update_config({"normalization": {"edge": {"lo": 0.0, "hi": 0.3, "clip": False}}})
        res = r.run({"name": "norm", **FAST, "normalization": {"edge": {"lo": 0.0, "hi": 0.5}}})
        saved = (res.get("applied") or res.get("resolved"))["integration"]["normalization"]
        sid = NormalizationConfig.model_validate(saved).config_id()
        used = res["identities"]["normalization_id"]
        report("4A executed configuration", sid == used,
               f"saved normalization edge.clip={saved['edge'].get('clip')} id={sid} | id used by classification={used}")
    finally:
        r.close()


# ----------------------------------------------------------------------------------------------- 4B ordering
def case_ordering():
    d = Path(tempfile.mkdtemp(prefix="medt-5a1-order-"))
    store = X.ResultStore(d, max_results=2)

    def rec(eid, width, fps):
        return {"id": eid, "name": f"w{width}", "status": "completed", "started_utc": "2026-12-04T10:00:00+00:00",
                "spec": {"process_width": width, "measure_s": 1, "profile": "experimental24"},
                "input": {"identity": "s", "reproducible": True},
                "measurement": {"elapsed_s": 1, "rates": {"processing_fps": fps}}}
    # executed in this order within one second; random suffixes sort the other way
    runs = [rec("exp-20261204-100000-ffffff", 160, 30.0), rec("exp-20261204-100000-aaaaaa", 256, 20.0),
            rec("exp-20261204-100000-000000", 320, 10.0)]
    for x in runs:
        store.save(x)
        time.sleep(0.02)
    kept = sorted(p.stem for p in d.glob("exp-*.json"))
    later, earlier = store.get(runs[2]["id"]), store.get(runs[1]["id"])
    base = X.compare([later, earlier])["baseline"] if later and earlier else "n/a (a later run was pruned)"
    ok = set(kept) == {runs[1]["id"], runs[2]["id"]} and base == runs[1]["id"]
    report("4B chronological ordering", ok, f"kept after cap 2: {kept} (expected the two LATEST: 256, 320) | "
                                            f"comparison baseline={base} (expected 256 run)")


def case_export():
    r = Rig()
    try:
        res = r.run({"name": "export", **FAST})
        text = json.dumps(res)
        vid = (res.get("applied") or res.get("resolved"))["vision"]["source"].get("video")
        rows = X.export_csv([res], "stages").splitlines()[0]
        ok = vid is None and "offered" in rows
        report("4C export details", ok, f"synthetic export source.video={vid} | stages CSV header has offered: "
                                        f"{'offered' in rows}")
    finally:
        r.close()


CASES = {"window": case_window, "warmup_loss": case_warmup_loss, "live": case_live_isolation,
         "jpeg": case_jpeg_disabled, "packets": case_packet_bound, "restore": case_restore,
         "teardown": case_teardown_race, "cancel": case_cancel_run, "norm": case_normalization,
         "order": case_ordering, "export": case_export}

if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sel = sys.argv[1:] or list(CASES)
    for name in sel:
        try:
            CASES[name]()
        except Exception as e:
            report(name, False, f"case raised {type(e).__name__}: {e}")
    print(f"\n{sum(ok for _, ok, _ in RESULTS)} of {len(RESULTS)} PASS")
    os._exit(0)
