"""Phase 5A.1: Performance Laboratory measurement integrity.

2A authoritative window (producer timestamps)   2B trajectory losses by phase      2C live metrics per session
2D JPEG timing only when performed              2E bounded packet statistics       3A complete, verified restore
3B ownership through restoration                3C per-run cancellation            4A executed configuration
4B chronological ordering                       4C export details
"""
import json
import os
import threading
import time
from collections import deque

import pytest

from medt_sim.comms import runtime as comms_runtime
from medt_sim.comms import v1
from medt_sim.comms.runtime import CommsEngine, CommsSession
from medt_sim.engine import Engine
from medt_sim.integration import ExperimentActive, IntegrationCoordinator
from medt_sim.perf import experiments as X
from medt_sim.perf.live import EventBus, LiveMetrics
from medt_sim.perf.stats import summarize
from medt_sim.tactile.contracts import NormalizationConfig

FAST = {"warmup_s": 0.5, "measure_s": 1.5, "resource_sample_s": 0.2}


def wait(pred, timeout=60.0):
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        v = pred()
        if v:
            return v
        time.sleep(0.02)
    raise AssertionError("condition not reached in time")


class Rig:
    def __init__(self, tmp):
        self.e, self.c = Engine(), CommsEngine(join_timeout_s=2.0)
        self.ic = IntegrationCoordinator(self.e, self.c)
        self.bus = EventBus()
        self.e.event_sink = self.ic.event_sink = self.bus
        self.live = LiveMetrics(self.e, self.c, self.ic, self.bus)
        self.runner = X.ExperimentRunner(self.e, self.c, self.ic, self.bus, X.ResultStore(tmp), live=self.live)
        self.marks: list[int] = []
        orig = self.runner._counters

        def marked(s):
            out = orig(s)
            self.marks.append(out["t_ns"])
            return out
        self.runner._counters = marked

    def idle(self):
        return self.runner.active_id is None and not self.runner.status()["queue"] and self.runner.owner is None

    def run_many(self, specs, timeout=120):
        ids = self.runner.enqueue(specs)
        wait(lambda: self.idle() and all(self.runner.store.get(i) for i in ids), timeout)
        return [self.runner.store.get(i) for i in ids]

    def run(self, spec, timeout=90):
        return self.run_many([spec], timeout)[0]

    def workstation(self):
        return {"vision": X._cfg(self.e.config), "comms": X._cfg(self.c.config), "integration": X._cfg(self.ic.config)}


@pytest.fixture
def rig(tmp_path):
    r = Rig(tmp_path / "res")
    yield r
    r.runner.shutdown()
    assert r.runner.active_id is None and r.ic.experiment_owner is None
    assert r.ic.session is None and r.e.session is None and r.c.session is None
    r.ic.shutdown()
    res = r.c.shutdown()
    assert res["released"] and res["retired"]
    r.e.shutdown()


def _customise(r):
    """A non-default workstation configuration in all three parts."""
    r.ic.standalone(r.e.update_config, {"preprocessing": {"process_width": 288}})
    r.ic.standalone(r.c.update_config, {"send_hz": 7.0, "pattern": "checkerboard", "uart": {"seed": 9}})
    r.ic.update_config({"send_hz": 12.0})
    return r.workstation()


# ------------------------------------------------------------------------------------------------ 2A
def test_2a_collector_membership_is_by_producer_time_not_delivery_order():
    col = X.Collector(detailed=True)
    col.vision_sessions, col.integrated_session = ["v"], "i"

    def frame(end, total):
        return {"ev": "completed", "session": "v", "stage_ms": {"total": total}, "start_ns": end - 2,
                "capture_ns": end - 3, "end_ns": end}
    # delivered in this (scrambled) order AFTER mark B would have been taken by a delivery-time collector
    col(frame(1_500, 5.0))   # eligible, delivered late: INCLUDED
    col(frame(900, 99.0))    # warm-up sample delivered late: EXCLUDED
    col(frame(2_100, 77.0))  # teardown sample: EXCLUDED
    col(frame(1_000, 1.0))   # exactly at A: INCLUDED
    col(frame(2_000, 3.0))   # exactly at B: INCLUDED
    col.finalize(1_000, 2_000)
    s = col.res["total"].summary()
    assert (s["count"], s["mean"]) == (3, 3.0)
    assert col.membership["excluded_before_window"] == 1 and col.membership["excluded_after_window"] == 1
    col(frame(1_200, 8.0))  # after finalization: counted as late, never added
    assert col.res["total"].summary()["count"] == 3 and col.late == 1


def test_2a_delayed_callbacks_match_an_independent_marked_window_oracle(rig):
    oracle = []

    def delay(ev):  # registered first: delivery to the run's collector is delayed 120 ms per frame
        if ev.get("ev") == "completed":
            oracle.append((ev["session"], ev["end_ns"], ev["stage_ms"]["total"]))
            time.sleep(0.12)
    rig.bus.add(delay)
    res = rig.run({"name": "window", "warmup_s": 1.0, "measure_s": 2.0})
    rig.bus.remove(delay)
    a, b = rig.marks
    m = res["measurement"]
    assert m["window_ns"] == {"start": a, "end": b, "clock": m["window_ns"]["clock"]}
    sess = set(res["identities"]["vision_session_ids"])
    exp = summarize([t for s, e, t in oracle if s in sess and a <= e <= b], "ms")
    got = m["stats"]["total"]
    assert (got["count"], got["mean"], got["p95"]) == (exp["count"], exp["mean"], exp["p95"])
    assert sum(1 for s, e, _ in oracle if s in sess and e < a) > 0  # the window really excluded late warm-up frames
    assert m["collection"]["complete"] is True and m["collection"]["excluded_before_window"] > 0
    assert m["frames_in_window_by_membership"] == exp["count"]
    # counters (mark-aligned) and membership agree to within one in-flight frame per boundary
    assert abs(m["frames_processed"] - exp["count"]) <= 2
    assert m["rates"]["processing_fps"] == pytest.approx(m["frames_processed"] / m["elapsed_s"], abs=0.01)


# ------------------------------------------------------------------------------------------------ 2B
def _hold_receiver(rig, start_when, release_after):
    held = threading.Event()
    orig = rig.ic._apply_receiver_events
    rig.ic._apply_receiver_events = lambda s: None if held.is_set() else orig(s)

    def control():
        wait(start_when)
        base = rig.ic.session.comms.rx_applied_total
        held.set()
        wait(lambda: rig.ic.session is not None and rig.ic.session.comms.rx_applied_total >= base + release_after)
        held.clear()
    threading.Thread(target=control, daemon=True).start()


def test_2b_warmup_loss_makes_the_trajectory_incomplete(rig, monkeypatch):
    monkeypatch.setattr(comms_runtime, "RX_APPLIED_LOG", 2)
    _hold_receiver(rig, lambda: rig.ic.session is not None and rig.ic.session.comms is not None, 8)
    res = rig.run({"name": "warm-loss", "warmup_s": 3.0, "measure_s": 1.5})
    tr = res["measurement"]["trajectory"]
    assert res["status"] == "incomplete" and not res["complete"] and "trajectory" in res["reason"]
    assert tr["complete"] is False and tr["lost_warmup"] > 0 and tr["lost_measurement"] == 0
    assert tr["lost_session_total"] == tr["lost_warmup"] + tr["lost_measurement"] + tr["lost_teardown"]
    assert res["measurement"]["stats"]["total"]["count"] > 0  # valid performance statistics are kept


def test_2b_measurement_loss_is_attributed_to_the_measurement(rig, monkeypatch):
    monkeypatch.setattr(comms_runtime, "RX_APPLIED_LOG", 2)
    _hold_receiver(rig, lambda: rig.runner.status()["active"] and rig.runner.status()["active"]["phase"] ==
                   "measuring", 8)
    res = rig.run({"name": "meas-loss", "warmup_s": 0.5, "measure_s": 3.0})
    tr = res["measurement"]["trajectory"]
    assert res["status"] == "incomplete" and tr["complete"] is False
    assert tr["lost_warmup"] == 0 and tr["lost_measurement"] > 0


# ------------------------------------------------------------------------------------------------ 2C
def test_2c_live_metrics_belong_to_the_current_session(rig):
    rig.ic.update_config({"uart": {"delivery_delay_us": 0}})
    s1 = rig.ic.start()
    wait(lambda: s1.counts["motor_applications"] >= 15)
    old = rig.live.snapshot()["virtual"]["virtual_enqueue_to_applied"]["mean"]
    rig.ic.stop()
    rig.live.sample_once()
    idle = rig.live.series[-1]
    assert idle["virtual_enqueue_to_applied_us"] is None  # idle: no old timing
    snap = rig.live.snapshot()
    assert snap["rolling_session"]["current"] is False and "historical" in snap["rolling_session"]["note"]
    rig.ic.update_config({"uart": {"delivery_delay_us": 10_000}})
    s2 = rig.ic.start()
    wait(lambda: s2.counts["motor_applications"] >= 5)
    # a late callback of the OLD session after the restart is ignored
    n_ignored = rig.live.ignored_events
    rig.live._on_event({"ev": "applied", "integrated_session": s1.id, "t_ns": time.perf_counter_ns(),
                        "vt_enqueue_us": 0, "vt_delivered_us": 0, "vt_applied_us": 1, "motor_apply_ms": 0.1})
    assert rig.live.ignored_events == n_ignored + 1
    with s2.comms.lock:
        new = [x["vt_applied_us"] - x["vt_enqueue_us"] for x in s2.comms.rx_applied if x.get("vt_enqueue_us")
               is not None]
    snap = rig.live.snapshot()
    got = snap["virtual"]["virtual_enqueue_to_applied"]["mean"]
    rig.ic.stop()
    assert snap["rolling_session"] == {"integrated_session": s2.id, "current": True, "note": None}
    assert old is not None and old < 5_000 and got >= 10_000
    assert got == pytest.approx(sum(new) / len(new), abs=5.0)


# ------------------------------------------------------------------------------------------------ 2D
def test_2d_jpeg_timing_only_when_encoding_is_performed(rig):
    rig.ic.standalone(rig.e.update_config, {"visualization": {"send_images": False}})
    off = rig.run({"name": "jpeg-off", **FAST})
    st = off["measurement"]["stats"]["jpeg_encode"]
    assert st["count"] == 0 and st["mean"] is None and st["status"] == "disabled"
    assert off["applied"]["vision"]["visualization"]["send_images"] is False
    rig.ic.standalone(rig.e.update_config, {"visualization": {"send_images": True}})
    on = rig.run({"name": "jpeg-on", **FAST})
    st = on["measurement"]["stats"]["jpeg_encode"]
    assert st["count"] > 0 and st["mean"] > 0 and st["status"] == "measured"
    assert on["measurement"]["stats"]["motion_compensation"]["status"] == "disabled"


# ------------------------------------------------------------------------------------------------ 2E
class _StubComms:
    record_encode = CommsSession.record_encode

    def __init__(self):
        self.lock = threading.Lock()
        self.encode_ms = deque(maxlen=comms_runtime.ENCODE_HISTORY)
        self.encode_count = 0


@pytest.mark.parametrize("drain_every,missed", [(100, 0), (None, 5300 - 4096)])
def test_2e_encode_drain_counts_every_offered_encode(drain_every, missed):
    cs, out = _StubComms(), []
    d = X.EncodeDrain(cs)
    for i in range(5300):
        with cs.lock:
            cs.record_encode(i, 0.01)
        if drain_every and i % drain_every == 0:
            out += d.drain()[0]
    new, gaps = d.drain()
    out += new
    assert cs.encode_count == 5300 and d.missed == missed and len(out) == 5300 - missed
    assert gaps == ([(1, missed)] if missed else [])  # 5A.2: unread sequence ranges are reported, not guessed


@pytest.mark.timing
def test_2e_packet_statistics_report_offered_and_approximation(rig):
    def hook(el):
        if el > 0.2 and not hook.done:
            hook.done = True
            cs = rig.ic.session.comms
            for i in range(5300):  # genuine V1 + COBS encodes, recorded through the production record
                t = time.perf_counter_ns()
                v1.cobs_frame(v1.raw_frame(i % 256, [i % 3] * 24))
                t2 = time.perf_counter_ns()
                with cs.lock:
                    cs.record_encode(t2, (t2 - t) / 1e6)
    hook.done = False
    rig.runner._test_hooks["measuring_tick"] = hook
    res = rig.run({"name": "packets", "warmup_s": 0.5, "measure_s": 1.5})
    pe = res["measurement"]["stats"]["packet_encode"]
    gen = res["measurement"]["counters"]["comms"]["generated"]
    # 5A.2: offered = in-window encodes by producer timestamp (read + unread-but-bracketed), not a counter delta
    assert pe["offered_exact"] is True and pe["offered"] >= 5300 and pe["offered"] >= gen
    assert pe["offered"] == pe["observed"] + pe["history_missed_in_window"] and pe["history_missed_in_window"] > 0
    assert pe["approximate"] is True and pe["count"] < pe["offered"] and "retained" in pe["population"]
    hdr, *rows = X.export_csv([res], "stages").splitlines()
    cols = hdr.split(",")
    row = next(r.split(",") for r in rows if ",packet_encode," in r)
    assert {"offered", "approximate", "status"} <= set(cols)
    assert row[cols.index("offered")] == str(pe["offered"]) and row[cols.index("approximate")] == "True"


# ------------------------------------------------------------------------------------------------ 3A
@pytest.mark.parametrize("outcome", ["completed", "cancel_warmup", "cancel_measurement", "prepare_failure",
                                     "start_failure"])
def test_3a_restore_is_complete_and_verified(rig, outcome):
    prior = _customise(rig)
    spec = {"name": outcome, "process_width": 160, "send_hz": 25, "warmup_s": 0.5, "measure_s": 1.5,
            "delivery_delay_us": 3000}
    if outcome == "cancel_warmup":
        spec["warmup_s"] = 20
        threading.Thread(target=lambda: (wait(lambda: (rig.runner.status()["active"] or {}).get("phase") ==
                                              "warmup"), rig.runner.cancel()), daemon=True).start()
    elif outcome == "cancel_measurement":
        rig.runner._test_hooks["measuring_tick"] = lambda el: el > 0.3 and rig.runner.cancel()
    elif outcome == "prepare_failure":  # vision already reconfigured when the integration config is refused
        orig = rig.ic.update_config

        def refuse(patch, owner=None):
            raise ValueError("injected preparation failure")
        rig.ic.update_config = refuse
    elif outcome == "start_failure":  # comms reconfigured and native/runtime start fails
        def boom(*a, **k):
            raise RuntimeError("injected comms start failure")
        rig.c.start = boom
    res = rig.run(spec)
    if outcome == "prepare_failure":
        rig.ic.update_config = orig
    if outcome == "start_failure":
        del rig.c.start
    expected = {"completed": "completed", "cancel_warmup": "cancelled", "cancel_measurement": "cancelled",
                "prepare_failure": "failed", "start_failure": "failed"}[outcome]
    assert res["status"] == expected, res["reason"]
    if outcome != "prepare_failure":
        assert rig.workstation() == prior
        assert res["cleanup"]["config_restored"] is True and res["cleanup"]["config_restore"]["mismatched"] == []
    else:  # the integration restore step itself is refused by the injected fault: reported truthfully
        assert res["cleanup"]["config_restored"] is (rig.workstation() == prior)
        assert rig.workstation()["vision"] == prior["vision"] and rig.workstation()["comms"] == prior["comms"]
    assert rig.ic.session is None and rig.e.session is None and rig.c.session is None


def test_3a_restore_reports_false_when_verification_fails(rig):
    prior = _customise(rig)
    orig = rig.ic.route_vision_config
    rig.ic.route_vision_config = lambda patch, owner=None: None  # restoration silently does nothing
    res = rig.run({"name": "no-restore", "process_width": 160, **FAST})
    rig.ic.route_vision_config = orig
    assert res["cleanup"]["config_restored"] is False
    assert res["cleanup"]["config_restore"]["mismatched"] == ["vision"]
    assert rig.workstation()["vision"] != prior["vision"]


# ------------------------------------------------------------------------------------------------ 3B
def test_3b_ownership_spans_cleanup_restore_and_the_whole_sweep(rig):
    _customise(rig)
    seen = []

    def after_stop():
        res = {"owner": rig.ic.experiment_owner}
        for name, fn in (("vision_config", lambda: rig.ic.route_vision_config({"preprocessing": {
                            "process_width": 416}})),
                         ("comms_config", lambda: rig.ic.standalone(rig.c.update_config, {"send_hz": 3.0})),
                         ("integrated_config", lambda: rig.ic.update_config({"send_hz": 4.0})),
                         ("integrated_start", lambda: rig.ic.start()),
                         ("vision_start", lambda: rig.ic.standalone(rig.e.start))):
            try:
                fn()
                res[name] = "accepted"
            except ExperimentActive:
                res[name] = "refused"
        t = time.monotonic()
        rig.live.snapshot()
        rig.ic.snapshot()
        res["observe_s"] = time.monotonic() - t
        seen.append(res)
    rig.runner._test_hooks["after_stop"] = after_stop
    before = rig.workstation()
    out = rig.run_many([{"name": "s1", "process_width": 160, **FAST}, {"name": "s2", "process_width": 320, **FAST}])
    assert [r["status"] for r in out] == ["completed", "completed"]
    assert len(seen) == 2 and all(s["owner"] is not None and s["owner"] == seen[0]["owner"] for s in seen)
    for s in seen:
        assert {k: v for k, v in s.items() if k not in ("owner", "observe_s")} == {
            "vision_config": "refused", "comms_config": "refused", "integrated_config": "refused",
            "integrated_start": "refused", "vision_start": "refused"}
        assert s["observe_s"] < 1.0
    assert rig.workstation() == before and rig.ic.experiment_owner is None
    # obligations met: manual operations are accepted again
    rig.ic.route_vision_config({"preprocessing": {"process_width": 416}})
    assert rig.e.config.preprocessing.process_width == 416


def test_3b_a_manual_session_cannot_start_before_the_last_restore(rig):
    gate, go = threading.Event(), threading.Event()

    def after_stop():
        gate.set()
        go.wait(10)
    rig.runner._test_hooks["after_stop"] = after_stop
    ids = rig.runner.enqueue([{"name": "x", **FAST}])
    wait(gate.is_set)
    with pytest.raises(ExperimentActive):
        rig.ic.start()
    go.set()
    wait(lambda: rig.idle() and rig.runner.store.get(ids[0]))
    s = rig.ic.start()
    assert s is not None
    rig.ic.stop()


# ------------------------------------------------------------------------------------------------ 3C
def test_3c_cancel_then_run_cannot_reset_the_active_cancellation(rig):
    seen = {}

    def hook(el):
        if el > 0.3 and "cancel" not in seen:
            seen["cancel"] = rig.runner.cancel()
            try:
                seen["run"] = rig.runner.enqueue([{"name": "late", **FAST}])
            except X.ExperimentBusy as e:
                seen["run"] = f"refused: {e}"
    rig.runner._test_hooks["measuring_tick"] = hook
    (victim,) = rig.run_many([{"name": "victim", "warmup_s": 0.3, "measure_s": 8.0}])
    assert seen["cancel"]["cancelled_active"] == victim["id"]
    assert seen["run"].startswith("refused") and "cancellation" in seen["run"]
    assert victim["status"] == "cancelled" and victim["measurement"]["elapsed_s"] < 4
    rig.runner._test_hooks.clear()
    (after,) = rig.run_many([{"name": "after", **FAST}])  # once finished, Run works and is not pre-cancelled
    assert after["status"] == "completed"


def test_3c_cancel_and_run_race_from_threads_is_consistent(rig):
    for _ in range(3):  # repeated: a Run racing a Cancel either is refused or runs to completion, never silently lost
        barrier = threading.Barrier(2)
        out = {}
        ids = rig.runner.enqueue([{"name": "v", "warmup_s": 0.2, "measure_s": 5.0}])
        wait(lambda: (rig.runner.status()["active"] or {}).get("phase") == "measuring")

        def cancel():
            barrier.wait()
            out["c"] = rig.runner.cancel()

        def run():
            barrier.wait()
            try:
                out["r"] = rig.runner.enqueue([{"name": "r", **FAST}])
            except X.ExperimentBusy:
                out["r"] = None
        ts = [threading.Thread(target=cancel), threading.Thread(target=run)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        wait(lambda: rig.idle(), 60)
        assert rig.runner.store.get(ids[0])["status"] == "cancelled"
        if out["r"]:
            r = rig.runner.store.get(out["r"][0])
            # queued before the cancel: removed from the queue (never run); queued after: refused
            assert r is None and out["c"]["removed_from_queue"] == out["r"]


# ------------------------------------------------------------------------------------------------ 4A
def test_4a_saved_configuration_is_the_executed_configuration(rig):
    rig.ic.update_config({"normalization": {"edge": {"lo": 0.0, "hi": 0.3, "clip": False}}})
    res = rig.run({"name": "norm", **FAST, "normalization": {"edge": {"lo": 0.0, "hi": 0.5}}})
    saved = res["applied"]["integration"]["normalization"]
    assert NormalizationConfig.model_validate(saved).config_id() == res["identities"]["normalization_id"]
    assert res["requested"]["integration_patch"]["normalization"] == {"edge": {"lo": 0.0, "hi": 0.5}}
    assert res["applied"]["integration"]["send_hz"] == res["spec"]["send_hz"]
    assert res["spec"]["instrumentation"] == "full" and res["policy"]["instrumentation"] == "full"
    assert res["identities"]["motor_config_id"] == X._h(res["applied"]["integration"]["motor"])
    # the pre-validation uses the same merge: it predicts exactly what ran
    pre = X.ExperimentSpec.model_validate({"name": "norm", **FAST, "normalization": {"edge": {"lo": 0.0, "hi": 0.5}}})
    _, integ = pre.resolve(rig.e.config, rig.ic.config)
    assert integ["normalization"] == saved


def test_4a_sweep_records_each_runs_own_applied_configuration(rig):
    out = rig.run_many([{"name": f"w{w}", "process_width": w, **FAST} for w in (160, 320)])
    assert [r["applied"]["vision"]["preprocessing"]["process_width"] for r in out] == [160, 320]
    assert out[0]["identities"]["vision_config_id"] != out[1]["identities"]["vision_config_id"]
    assert out[0]["order"]["started_ns"] < out[1]["order"]["started_ns"]


# ------------------------------------------------------------------------------------------------ 4B
def _rec(eid, width, fps, order=None):
    r = {"id": eid, "name": f"w{width}", "status": "completed", "started_utc": "2026-12-04T10:00:00+00:00",
         "spec": {"process_width": width, "measure_s": 1, "profile": "experimental24"},
         "input": {"identity": "s", "reproducible": True},
         "measurement": {"elapsed_s": 1, "rates": {"processing_fps": fps}}}
    if order is not None:
        r["order"] = order
    return r


def test_4b_same_second_runs_order_retention_and_comparison_signs(tmp_path):
    store = X.ResultStore(tmp_path, max_results=2)
    # executed in this order within one second; the random suffixes sort the other way
    recs = [_rec("exp-20261204-100000-ffffff", 160, 30.0, X.new_order()),
            _rec("exp-20261204-100000-aaaaaa", 256, 20.0, X.new_order()),
            _rec("exp-20261204-100000-000000", 320, 10.0, X.new_order())]
    for r in recs:
        store.save(r)
    assert sorted(p.stem for p in tmp_path.glob("exp-*.json")) == sorted([recs[1]["id"], recs[2]["id"]])
    assert [s["id"] for s in store.summaries()] == [recs[2]["id"], recs[1]["id"]]  # newest first
    cmp = X.compare([store.get(recs[2]["id"]), store.get(recs[1]["id"])])  # given newest-first
    assert cmp["baseline"] == recs[1]["id"]
    fps = next(m for m in cmp["metrics"] if m["key"] == "processing_fps")
    assert fps["values"] == [20.0, 10.0] and fps["diffs"][1] == {"abs": -10.0, "pct": -50.0}


def test_4b_legacy_results_remain_readable_and_ordered_by_file_time(tmp_path):
    store = X.ResultStore(tmp_path, max_results=100)
    legacy = [_rec("exp-20261204-100000-ffffff", 160, 30.0), _rec("exp-20261204-100000-000000", 320, 10.0)]
    for i, r in enumerate(legacy):  # earlier-format records, without ``order``
        (tmp_path / f"{r['id']}.json").write_text(json.dumps(r), encoding="utf-8")
        t = 1_700_000_000_000_000_000 + i * 1_000_000
        os.utime(tmp_path / f"{r['id']}.json", ns=(t, t))
    got = [store.get(r["id"]) for r in legacy]
    assert all(g is not None and g["order_effective"]["basis"].startswith("legacy") for g in got)
    assert X.compare(list(reversed(got)))["baseline"] == legacy[0]["id"]
    assert [s["id"] for s in store.summaries()] == [legacy[1]["id"], legacy[0]["id"]]


# ------------------------------------------------------------------------------------------------ 4C
def test_4c_exports_omit_inactive_sources_and_label_stage_columns(rig):
    res = rig.run({"name": "export", **FAST})
    assert "video_file" not in res["spec"] and "webcam_device" not in res["spec"]
    src = res["applied"]["vision"]["source"]
    assert src["kind"] == "synthetic" and "video" not in src and "webcam" not in src
    hdr = X.export_csv([res], "stages").splitlines()[0].split(",")
    assert {"status", "offered", "approximate", "population"} <= set(hdr)
    assert res["cleanup"]["config_restored"] is True
