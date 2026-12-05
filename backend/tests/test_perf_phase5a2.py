"""Phase 5A.2: (1) an acknowledged cancellation survives result finalization; (2) the packet-encode population
describes the same window and session as the timing observations.

Barriers are deterministic: runner counter marks (A, B), the integrated Stop (teardown), the runner's
``before_commit``/``after_commit`` hooks. Encodes are injected through the production ``record_encode`` exactly at a
mark's clock read; an independent oracle records every encode of the run's comms session with its timestamp.
"""
import threading

import pytest
from fastapi.testclient import TestClient

from medt_sim.api import create_app
from medt_sim.comms.runtime import CommsEngine, CommsSession
from medt_sim.engine import Engine
from medt_sim.integration import IntegrationCoordinator
from medt_sim.perf import experiments as X
from test_perf_phase5a1 import Rig, rig, wait  # noqa: F401  (rig is the shared fixture)

TOKEN = "q" * 32
HDR = {"X-MEDT-Token": TOKEN}


# ------------------------------------------------------------------------------------------------ 1 cancellation
POINTS = ["before_B", "after_B", "teardown", "before_commit", "after_commit"]


def _arm_cancel(r: Rig, point: str, do_cancel):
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
        orig = r.ic.stop

        def stop(*a, **k):
            do_cancel()
            return orig(*a, **k)
        r.ic.stop = stop
    if point in ("before_commit", "after_commit"):
        r.runner._test_hooks[point] = lambda *a: do_cancel()


@pytest.mark.parametrize("point", POINTS)
def test_1_cancel_acknowledgement_and_stored_outcome_agree(rig, point):
    seen = {}

    def do_cancel():
        if "ack" in seen:
            return
        seen["ack"] = rig.runner.cancel()
        if point != "after_commit":
            with pytest.raises(X.ExperimentBusy):
                rig.runner.enqueue([{"name": "competitor", "warmup_s": 0.2, "measure_s": 1.0}])
    _arm_cancel(rig, point, do_cancel)
    ids = rig.runner.enqueue([{"name": "victim", "warmup_s": 0.5, "measure_s": 1.5},
                              {"name": "successor", "warmup_s": 0.2, "measure_s": 1.0}])
    wait(lambda: rig.idle() and rig.runner.store.get(ids[0]))
    res, ack = rig.runner.store.get(ids[0]), seen["ack"]
    assert ack["removed_from_queue"] == [ids[1]] and rig.runner.store.get(ids[1]) is None  # queue semantics kept
    if point == "after_commit":
        assert ack["cancelled_active"] is None and ack["not_cancelled"]["id"] == ids[0]
        assert res["status"] == "completed" and res["complete"] is True and "cancellation" not in res
    else:
        assert ack["cancelled_active"] == ids[0] and "not_cancelled" not in ack
        assert res["status"] == "cancelled" and res["complete"] is False
        assert res["cancellation"]["acknowledged"] is True
        assert res["measurement"] is not None and res["measurement"]["stats"]["total"]["count"] > 0  # data kept
        if point in ("before_B", "after_B"):
            assert res["cancellation"]["status_without_cancellation"] == "completed"
    assert res["cleanup"]["stopped"] and res["cleanup"]["config_restored"] is True
    # subsequent execution unaffected
    rig.runner._test_hooks.clear()
    (nxt,) = rig.run_many([{"name": "next", "warmup_s": 0.3, "measure_s": 1.0}])
    assert nxt["status"] == "completed"


def test_1_status_is_consistent_across_api_history_json_csv_and_comparison(tmp_path):
    e, c = Engine(), CommsEngine(join_timeout_s=2.0)
    ic = IntegrationCoordinator(e, c)
    app = create_app(e, serve_frontend=False, token=TOKEN, comms=c, integration=ic, results_dir=tmp_path / "res")
    with TestClient(app) as cl:
        runner = app.state.experiments
        acks = []
        runner._test_hooks["before_commit"] = lambda *a: acks.append(
            cl.post("/api/experiments/cancel", headers=HDR).json()) if not acks else None
        ids = cl.post("/api/experiments/run", headers=HDR, json={"runs": [
            {"name": "victim", "warmup_s": 0.3, "measure_s": 1.0}]}).json()["queued"]
        wait(lambda: runner.active_id is None and runner.owner is None and runner.store.get(ids[0]))
        runner._test_hooks.clear()
        ids2 = cl.post("/api/experiments/run", headers=HDR, json={"runs": [
            {"name": "other", "warmup_s": 0.3, "measure_s": 1.0}]}).json()["queued"]
        wait(lambda: runner.active_id is None and runner.owner is None and runner.store.get(ids2[0]))
        assert acks[0]["cancelled_active"] == ids[0]
        assert cl.get(f"/api/experiments/{ids[0]}").json()["status"] == "cancelled"
        assert cl.get(f"/api/experiments/{ids[0]}/export.json").json()["status"] == "cancelled"
        hist = {h["id"]: h["status"] for h in cl.get("/api/experiments").json()["history"]}
        assert hist[ids[0]] == "cancelled" and hist[ids2[0]] == "completed"
        csv_text = cl.get(f"/api/experiments/export.csv?ids={ids[0]}&table=summary").text
        assert ",cancelled," in csv_text.splitlines()[1]
        cmp = cl.get(f"/api/experiments/compare?ids={ids[0]},{ids2[0]}").json()
        assert any(ids[0] in w and "cancelled" in w for w in cmp["warnings"])
    ic.shutdown()
    assert c.shutdown()["retired"]
    e.shutdown()


# ------------------------------------------------------------------------------------------------ 2 encode population
def test_2_population_unit_boundaries_gaps_and_zero():
    enc = [(1, 90, 0.1), (2, 100, 0.2), (3, 150, 0.3), (4, 200, 0.4), (5, 210, 0.5)]  # A=100, B=200 inclusive
    ms, pop = X.encode_population(enc, [], 100, 200)
    assert ms == [0.2, 0.3, 0.4] and pop["offered"] == 3 and pop["offered_exact"] and pop["boundary_excluded"] == 2
    # zero eligible observations
    ms, pop = X.encode_population([(1, 10, 0.1)], [], 100, 200)
    assert ms == [] and pop["offered"] == 0 and pop["offered_exact"] and pop["history_missed_in_window"] == 0
    # unread range bracketed inside the window: counted as in-window history loss, never as boundary
    enc = [(1, 120, 0.1), (5, 180, 0.1)]
    _, pop = X.encode_population(enc, [(2, 3), (4, 4)], 100, 200)  # adjacent gaps merge
    assert pop["offered"] == 5 and pop["observed"] == 2 and pop["history_missed_in_window"] == 3 and pop["offered_exact"]
    # unread range wholly before A: not part of the population
    _, pop = X.encode_population([(1, 10, 0.1), (4, 50, 0.1), (5, 150, 0.1)], [(2, 3)], 100, 200)
    assert pop["offered"] == 1 and pop["history_missed_outside_window"] == 2 and pop["offered_exact"]
    # unread range straddling A: population not exactly reconstructable; bounds, never an invented exact count
    _, pop = X.encode_population([(1, 50, 0.1), (5, 150, 0.1)], [(2, 4)], 100, 200)
    assert pop["offered_exact"] is False and pop["offered"] == 1 and pop["offered_upper_bound"] == 4
    assert pop["history_missed_unattributable"] == 3 and pop["history_missed_in_window"] == 0


class _TimeShim:
    def __init__(self, real, plan):
        self.real, self.plan, self.n, self.cs = real, plan, 0, None

    def __getattr__(self, k):
        return getattr(self.real, k)

    def _inject(self):
        if self.cs is not None:
            t = self.real.perf_counter_ns()
            with self.cs.lock:
                self.cs.record_encode(t, 0.01)

    def perf_counter_ns(self):  # read only by the runner's marks A (1st) and B (2nd)
        self.n += 1
        mark = {1: "A", 2: "B"}.get(self.n)
        if mark and f"pre_{mark}" in self.plan:
            self._inject()
        t = self.real.perf_counter_ns()
        if mark and f"post_{mark}" in self.plan:
            self._inject()
        return t


def _run_with_oracle(rig, monkeypatch, spec, plan=(), tick=None):
    oracle = []
    orig = CommsSession.record_encode

    def rec(self, t, ms):
        oracle.append((self.id, t))
        return orig(self, t, ms)
    monkeypatch.setattr(CommsSession, "record_encode", rec)
    shim = _TimeShim(X.time, set(plan))
    monkeypatch.setattr(X, "time", shim)
    threading.Thread(target=lambda: (wait(lambda: rig.ic.session is not None and rig.ic.session.comms is not None),
                                     setattr(shim, "cs", rig.ic.session.comms)), daemon=True).start()
    if tick:
        rig.runner._test_hooks["measuring_tick"] = tick
    res = rig.run(spec)
    w = res["measurement"]["window_ns"]
    cid = res["identities"]["comms_session_id"]
    exp = sum(1 for s, t in oracle if s == cid and w["start"] <= t <= w["end"])
    pe = res["measurement"]["stats"]["packet_encode"]
    hdr, *rows = X.export_csv([res], "stages").splitlines()
    cols = hdr.split(",")
    row = next(r.split(",") for r in rows if ",packet_encode," in r)
    assert row[cols.index("offered")] == str(pe["offered"])  # JSON and CSV agree
    assert row[cols.index("approximate")] == str(pe["approximate"])
    assert pe["count"] <= pe["offered"]
    return res, pe, exp


@pytest.mark.parametrize("send_hz,plan", [
    (0.5, {"post_A"}), (0.5, {"post_B"}), (0.5, {"pre_A", "pre_B"}),
    (20.0, {"post_A"}), (20.0, {"post_B"}), (20.0, {"pre_A", "post_A", "pre_B", "post_B"}), (20.0, set())])
def test_2_offered_and_retained_match_an_independent_membership_oracle(rig, monkeypatch, send_hz, plan):
    res, pe, exp = _run_with_oracle(rig, monkeypatch, {"name": "enc", "warmup_s": 0.5, "measure_s": 1.0,
                                                       "send_hz": send_hz}, plan)
    assert res["status"] == "completed"
    assert pe["offered"] == pe["count"] == pe["observed"] == exp
    assert pe["offered_exact"] is True and pe["approximate"] is False
    assert pe["history_missed_in_window"] == 0 and pe["population"] == f"all {exp} in-window encodes"


@pytest.mark.timing
def test_2_more_encodes_than_history_capacity(rig, monkeypatch):
    def tick(el):
        if el > 0.3 and not tick.done:
            tick.done = True
            cs = rig.ic.session.comms
            for _ in range(5300):
                t = X.time.real.perf_counter_ns() if hasattr(X.time, "real") else 0
                with cs.lock:
                    cs.record_encode(t, 0.01)
    tick.done = False
    res, pe, exp = _run_with_oracle(rig, monkeypatch, {"name": "big", "warmup_s": 0.5, "measure_s": 1.5}, (), tick)
    assert pe["offered"] == exp and pe["offered_exact"] is True
    assert pe["observed"] < pe["offered"] and pe["history_missed_in_window"] == pe["offered"] - pe["observed"]
    assert pe["approximate"] is True and "left the bounded producer history unread" in pe["population"]
    assert pe["history_missed_unattributable"] == 0 and pe["boundary_excluded"] >= 0
