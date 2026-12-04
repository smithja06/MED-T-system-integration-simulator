"""Phase 5A: Performance and Experimentation Laboratory.

A metric correctness (independent deterministic example)   B warm-up exclusion       C real integrated experiment
D comparison of two configurations                          E cancellation + cleanup  F ownership
G JSON / CSV export                                         H bounded telemetry
"""
import csv
import io
import json
import math
import time

import pytest
from fastapi.testclient import TestClient

from medt_sim.api import create_app
from medt_sim.comms.runtime import CommsEngine
from medt_sim.engine import Engine
from medt_sim.integration import ExperimentActive, IntegrationCoordinator
from medt_sim.perf import experiments as X
from medt_sim.perf.live import SERIES_LEN, EventBus
from medt_sim.perf.stats import Reservoir, summarize

TOKEN = "p" * 32
HDR = {"X-MEDT-Token": TOKEN}
FAST = {"warmup_s": 0.5, "measure_s": 2.0, "resource_sample_s": 0.2}


def wait(pred, timeout=30.0):
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        v = pred()
        if v:
            return v
        time.sleep(0.05)
    raise AssertionError("condition not reached in time")


@pytest.fixture
def lab(tmp_path):
    e, c = Engine(), CommsEngine(join_timeout_s=2.0)
    ic = IntegrationCoordinator(e, c)
    app = create_app(e, serve_frontend=False, token=TOKEN, comms=c, integration=ic, results_dir=tmp_path / "res")
    with TestClient(app) as cl:
        yield cl, app.state.experiments, e, c, ic
    runner = app.state.experiments
    assert runner.active_id is None
    assert ic.session is None and e.session is None and c.session is None
    assert ic.experiment_owner is None
    ic.shutdown()
    r = c.shutdown()
    assert r["released"] and r["retired"]
    e.shutdown()


def run_and_wait(cl, runner, runs):
    r = cl.post("/api/experiments/run", headers=HDR, json={"runs": runs})
    assert r.status_code == 200, r.text
    ids = r.json()["queued"]
    wait(lambda: runner.active_id is None and not runner.status()["queue"] and all(
        runner.store.get(i) is not None for i in ids), timeout=30 * len(ids))
    return [runner.store.get(i) for i in ids]


# ------------------------------------------------------------------------------------------------ A
def test_a_statistics_independent_deterministic_example():
    # values 1..10, computed by hand: mean 5.5; type-7 percentile p = 1 + (n-1)*q: p50 = 5.5, p95 = 9.55, p99 = 9.91;
    # sample variance = sum((x-5.5)^2)/9 = 82.5/9 = 9.1667, std = 3.0277
    s = summarize([float(x) for x in range(10, 0, -1)], "ms")
    assert (s["count"], s["min"], s["max"], s["mean"]) == (10, 1.0, 10.0, 5.5)
    assert (s["p50"], s["p95"], s["p99"]) == (5.5, 9.55, 9.91)
    assert s["std"] == round(math.sqrt(82.5 / 9), 4) == 3.0277
    # unavailable is never zero
    e = summarize([], "ms")
    assert e["count"] == 0 and all(e[k] is None for k in ("min", "max", "mean", "p50", "p95", "p99", "std"))
    one = summarize([None, float("nan"), 4.0], "ms")
    assert one["count"] == 1 and one["p99"] == 4.0 and one["std"] is None


def test_a_reservoir_exact_below_capacity_approximate_beyond():
    r = Reservoir("ms", capacity=100)
    for v in range(50):
        r.add(float(v))
    s = r.summary()
    assert s["offered"] == 50 and not s["approximate"] and s["mean"] == 24.5
    for v in range(50, 10_000):
        r.add(float(v))
    s = r.summary()
    assert s["offered"] == 10_000 and s["count"] == 100 and s["approximate"]
    assert 2000 < s["mean"] < 8000  # uniform sample of 0..9999


# ------------------------------------------------------------------------------------------------ B
def test_b_collector_records_only_inside_the_window_and_only_its_sessions():
    # Phase 5A.1: membership by producer timestamp (window [100, 200]), not by delivery order
    col = X.Collector(detailed=True)
    col.vision_sessions, col.integrated_session = ["v1"], "i1"
    ev = {"ev": "completed", "session": "v1", "stage_ms": {"total": 9.0}, "start_ns": 2, "capture_ns": 1}
    col({**ev, "end_ns": 50})  # warm-up: excluded
    col({**ev, "stage_ms": {"total": 1.0}, "end_ns": 150})
    col({**ev, "session": "other", "stage_ms": {"total": 50.0}, "end_ns": 150})  # another session: excluded
    col({"ev": "classified", "integrated_session": "other", "classify_ms": 7, "export_ms": 1, "total_ms": 8,
         "categories": {}, "wire_states": {}, "t_ns": 150})
    col({**ev, "stage_ms": {"total": 9.0}, "end_ns": 250})  # after mark B: excluded
    col.finalize(100, 200)
    assert col.membership["excluded_before_window"] == 1 and col.membership["excluded_after_window"] == 1
    s = col.res["total"].summary()
    assert s["count"] == 1 and s["mean"] == 1.0
    assert col.res["classify"].summary()["count"] == 0


def test_b_real_run_excludes_warmup_from_counters(lab):
    cl, runner, *_ = lab
    (r,) = run_and_wait(cl, runner, [{"name": "warm", "warmup_s": 1.5, "measure_s": 1.5}])
    assert r["status"] == "completed", r["reason"]
    m = r["measurement"]
    cum = m["cumulative_at_end"]["vision"]["completed"]
    assert m["frames_processed"] < cum  # warm-up frames are in the session total but not in the window
    assert m["stats"]["total"]["offered"] <= m["frames_processed"] + 2


# ------------------------------------------------------------------------------------------------ C
def test_c_real_integrated_experiment(lab):
    cl, runner, e, c, ic = lab
    (r,) = run_and_wait(cl, runner, [{"name": "real", **FAST}])
    assert r["status"] == "completed" and r["complete"], r["reason"]
    m = r["measurement"]
    assert abs(m["elapsed_s"] - 2.0) < 0.5
    assert m["rates"]["processing_fps"] == pytest.approx(m["frames_processed"] / m["elapsed_s"], abs=0.01)
    assert m["frames_processed"] > 0 and m["counters"]["comms"]["generated"] > 0
    assert m["counters"]["integrated"]["motor_applications"] > 0
    for k in ("total", "canny", "resize", "grayscale", "dis_flow", "classify", "export", "motor_apply",
              "packet_encode", "virtual_enqueue_to_applied"):
        assert m["stats"][k]["count"] > 0, k
    # experimental receiver: no fabricated receiver window; compensation off: unavailable, not zero
    assert m["stats"]["virtual_receiver"]["count"] == 0 and m["stats"]["virtual_receiver"]["mean"] is None
    assert m["stats"]["motion_compensation"]["mean"] is None
    tr = m["trajectory"]
    assert tr["complete"] is True and tr["lost_events"] == tr["lost_session_total"] == 0
    assert tr["lost_warmup"] == tr["lost_measurement"] == tr["lost_teardown"] == 0
    assert m["resources"]["cpu_from_cpu_times"]["available"]
    assert r["environment"]["measurement_class"] == "desktop_measured" and "CM4" in r["environment"]["note"]
    ids = r["identities"]
    assert ids["integrated_session_id"] and ids["vision_session_ids"] and ids["classifier_id"] and ids["mapping_id"]
    assert r["input"]["kind"] == "synthetic" and r["input"]["reproducible"]
    assert sum(m["distributions"]["wire_states"].values()) > 0


def test_c_reduced_instrumentation_keeps_counters_without_stage_detail(lab):
    cl, runner, *_ = lab
    (r,) = run_and_wait(cl, runner, [{"name": "reduced", "instrumentation": "reduced", **FAST}])
    m = r["measurement"]
    assert r["status"] == "completed" and m["stats"] == {} and m["resource_samples"] == []
    assert m["rates"]["processing_fps"] > 0 and m["resources"]["cpu_from_cpu_times"]["available"]
    assert runner.live.enabled  # live sampling restored after the run


# ------------------------------------------------------------------------------------------------ D
def test_d_comparison_of_two_real_configurations(lab):
    cl, runner, *_ = lab
    a, b = run_and_wait(cl, runner, [{"name": "w160", "process_width": 160, **FAST},
                                     {"name": "w320", "process_width": 320, **FAST}])
    assert a["status"] == b["status"] == "completed"
    assert a["identities"]["integrated_session_id"] != b["identities"]["integrated_session_id"]
    res = cl.get(f"/api/experiments/compare?ids={a['id']},{b['id']}").json()
    assert res["baseline"] == a["id"]
    width = next(x for x in res["conditions"] if x["field"] == "process_width")
    assert width["values"] == [160, 320] and not width["equal"]
    tot = next(x for x in res["metrics"] if x["key"] == "processing_total_mean_ms")
    v0, v1 = tot["values"]
    assert tot["diffs"][1]["abs"] == round(v1 - v0, 4) and tot["diffs"][1]["pct"] == round((v1 - v0) / v0 * 100, 2)
    assert "better" not in json.dumps(res).lower().replace("not a better", "")


def test_d_comparison_omits_percentages_from_zero_or_unavailable_baselines():
    def rec(i, gen, total):
        return {"id": i, "status": "completed", "spec": {"measure_s": 1, "profile": "x"},
                "input": {"identity": "s", "reproducible": True},
                "measurement": {"elapsed_s": 1, "counters": {"comms": {"generated": gen}},
                                "stats": {"total": {"mean": total}}}}
    res = X.compare([rec("exp-a", 0, None), rec("exp-b", 5, 2.0)])
    g = next(x for x in res["metrics"] if x["key"] == "packets_generated")
    assert g["diffs"][1] == {"abs": 5, "pct": None}
    t = next(x for x in res["metrics"] if x["key"] == "processing_total_mean_ms")
    assert t["diffs"][1] == {"abs": None, "pct": None}
    with pytest.raises(ValueError):
        X.compare([rec("exp-a", 0, None)])


# ------------------------------------------------------------------------------------------------ E
def test_e_cancel_during_measurement_marks_incomplete_and_cleans_up(lab):
    cl, runner, e, c, ic = lab
    runner._test_hooks["measuring_tick"] = lambda el: el > 0.5 and runner.cancel()
    ids = cl.post("/api/experiments/run", headers=HDR,
                  json={"runs": [{"name": "c1", "warmup_s": 0.3, "measure_s": 10},
                                 {"name": "c2", **FAST}]}).json()["queued"]
    wait(lambda: runner.store.get(ids[0]) is not None and runner.active_id is None)
    r = runner.store.get(ids[0])
    assert r["status"] == "cancelled" and not r["complete"] and r["cleanup"]["stopped"]
    assert r["measurement"]["elapsed_s"] < 5
    assert runner.store.get(ids[1]) is None and runner.status()["queue"] == []  # queue cleared
    assert ic.session is None and e.session is None and c.session is None and ic.experiment_owner is None
    runner._test_hooks.clear()


def test_e_cancel_during_warmup_has_no_measurement(lab):
    cl, runner, e, c, ic = lab
    ids = cl.post("/api/experiments/run", headers=HDR,
                  json={"runs": [{"name": "w", "warmup_s": 20, "measure_s": 2}]}).json()["queued"]
    wait(lambda: runner.status()["active"] and runner.status()["active"]["phase"] == "warmup")
    assert cl.post("/api/experiments/cancel", headers=HDR).json()["cancelled_active"] == ids[0]
    wait(lambda: runner.store.get(ids[0]) is not None)
    r = runner.store.get(ids[0])
    assert r["status"] == "cancelled" and r["measurement"] is None
    wait(lambda: runner.active_id is None)


# ------------------------------------------------------------------------------------------------ F
def test_f_experiment_owns_the_integrated_session(lab):
    cl, runner, e, c, ic = lab
    ids = cl.post("/api/experiments/run", headers=HDR,
                  json={"runs": [{"name": "own", "warmup_s": 0.3, "measure_s": 3}]}).json()["queued"]
    wait(lambda: runner.owner is not None and ic.experiment_owner == runner.owner and ic.session is not None)
    assert cl.post("/api/integrated/stop", headers=HDR).json()["error"] == "experiment_active"
    assert cl.patch("/api/integrated/config", headers=HDR, json={"send_hz": 5}).json()["error"] == "experiment_active"
    assert cl.post("/api/control/start", headers=HDR).status_code == 409
    assert cl.post("/api/comms/start", headers=HDR).status_code == 409
    assert cl.delete(f"/api/experiments/{ids[0]}", headers=HDR).json()["error"] == "experiment_active"
    with pytest.raises(ExperimentActive):
        ic.stop()
    # observation never blocks
    assert cl.get("/api/perf/live").status_code == 200 and cl.get("/api/integrated/status").status_code == 200
    wait(lambda: runner.active_id is None)
    assert runner.store.get(ids[0])["status"] == "completed"


def test_f_experiments_refused_while_a_manual_session_runs_and_need_the_token(lab):
    cl, runner, e, c, ic = lab
    assert cl.post("/api/experiments/run", json={"runs": [FAST]}).status_code in (401, 403)
    assert cl.post("/api/experiments/cancel").status_code in (401, 403)
    assert cl.post("/api/integrated/start", headers=HDR).status_code == 200
    r = cl.post("/api/experiments/run", headers=HDR, json={"runs": [FAST]})
    assert r.status_code == 409 and r.json()["error"] == "experiment_busy"
    assert cl.post("/api/integrated/stop", headers=HDR).status_code == 200


def test_f_invalid_specs_are_rejected_before_queueing(lab):
    cl, runner, *_ = lab
    for bad in ({"truncate_probability": 0.5}, {"strategy": "nope"}, {"canny_low": 200, "canny_high": 100},
                {"source_kind": "video"}, {"unknown": 1}, {"measure_s": 999}):
        r = cl.post("/api/experiments/run", headers=HDR, json={"runs": [bad]})
        assert r.status_code == 422, (bad, r.text)
    assert runner.status()["queue"] == [] and runner.active_id is None


# ------------------------------------------------------------------------------------------------ G
def test_g_json_and_csv_exports(lab):
    cl, runner, *_ = lab
    (r,) = run_and_wait(cl, runner, [{"name": "exp", **FAST}])
    j = cl.get(f"/api/experiments/{r['id']}/export.json")
    assert j.status_code == 200 and "attachment" in j.headers["content-disposition"]
    body = j.json()
    for k in ("spec", "applied", "requested", "input", "environment", "policy", "definitions", "limitations", "identities",
              "status", "measurement"):
        assert k in body, k
    text = j.text
    assert TOKEN not in text and "data:image" not in text and "jpeg_b64" not in text
    assert body["definitions"]["percentiles"].startswith("linear")
    for table, col in (("summary", "processing_fps"), ("stages", "p95"), ("samples", "rss_mib"),
                       ("timeline", "frames_completed")):
        res = cl.get(f"/api/experiments/export.csv?ids={r['id']}&table={table}")
        assert res.status_code == 200 and res.headers["content-type"].startswith("text/csv")
        rows = list(csv.reader(io.StringIO(res.text)))
        assert col in rows[0] and len(rows) > 1, table
    assert cl.get(f"/api/experiments/export.csv?ids={r['id']}&table=bad").status_code == 422
    assert cl.get("/api/experiments/export.csv?ids=exp-missing").status_code == 404
    assert cl.get("/api/experiments/..%2Fsecret").status_code == 404
    assert cl.delete(f"/api/experiments/{r['id']}", headers=HDR).json() == {"deleted": True}
    assert cl.get(f"/api/experiments/{r['id']}").status_code == 404


# ------------------------------------------------------------------------------------------------ H
def test_h_result_store_and_queue_are_bounded(tmp_path, lab):
    store = X.ResultStore(tmp_path / "s", max_results=3)
    for i in range(6):
        store.save({"id": f"exp-2026010{i}-000000-aaaaaa", "status": "completed"})
    assert [x["id"] for x in store.summaries()] == [f"exp-2026010{i}-000000-aaaaaa" for i in (5, 4, 3)]
    assert len(list((tmp_path / "s").glob("exp-*.json"))) == 3
    cl, runner, *_ = lab
    r = cl.post("/api/experiments/run", headers=HDR, json={"runs": [FAST] * (X.MAX_QUEUE + 1)})
    assert r.status_code == 409 and r.json()["error"] == "experiment_busy"


def test_h_live_series_and_event_bus_are_bounded(lab):
    cl, runner, e, c, ic = lab
    live = runner.live
    for _ in range(SERIES_LEN + 25):
        live.sample_once()
    snap = cl.get("/api/perf/live").json()
    assert len(snap["series"]) == SERIES_LEN and snap["live"] is False
    p = snap["series"][-1]
    assert p["processing_fps"] is None and p["send_hz"] is None  # nothing running: unavailable, not zero
    assert snap["resources"]["available"] and "ONE logical CPU" in snap["resources_note"]
    bus = EventBus()
    seen = []
    bus.add(lambda ev: 1 / 0)  # a failing subscriber never breaks the producer or other subscribers
    bus.add(seen.append)
    bus({"ev": "x"})
    assert seen == [{"ev": "x"}]


def test_c_native_legacy_experiment_measures_the_native_child_separately(lab):
    cl, runner, *_ = lab
    (r,) = run_and_wait(cl, runner, [{"name": "legacy", "profile": "legacy16", **FAST}])
    assert r["status"] == "completed", r["reason"]
    m = r["measurement"]
    assert r["identities"]["grid"] == "4x4" and m["counters"]["comms"]["accepted"] > 0
    # native receiver window is reported (host observation window), and the native child separately
    assert m["stats"]["virtual_receiver"]["count"] > 0
    assert m["resources"]["sampled"]["native_rss_mb_peak"] is not None
    assert m["resources"]["cpu_from_cpu_times"]["native_cpu_pct_one_cpu"] is not None


def test_e_experiment_settings_do_not_persist_as_the_workstation_configuration(lab):
    cl, runner, e, c, ic = lab
    cl.patch("/api/config", headers=HDR, json={"preprocessing": {"process_width": 288}})
    cl.patch("/api/integrated/config", headers=HDR, json={"send_hz": 12})
    (r,) = run_and_wait(cl, runner, [{"name": "restore", "process_width": 160, "send_hz": 25, **FAST}])
    assert r["status"] == "completed" and r["cleanup"]["config_restored"] is True
    assert r["applied"]["vision"]["preprocessing"]["process_width"] == 160
    assert e.config.preprocessing.process_width == 288 and ic.config.send_hz == 12
