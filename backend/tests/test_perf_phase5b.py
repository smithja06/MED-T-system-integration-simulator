"""Phase 5B: embedded workload correctness, throughput/real-time semantics, and the container controller's pure logic
(profile validation, limit verification, outcome classification, window summaries, cgroup parsing).

Docker itself is exercised by scripts/medt_container.py (see docs/phase-05b-handoff.md); these tests need no Docker.
"""
import time

import pytest

from medt_sim.comms import v1
from medt_sim.comms.runtime import CommsEngine
from medt_sim.comms.states import StateCommand
from medt_sim.integration import export_wire_states
from medt_sim.perf import cgroup
from medt_sim.perf import container as C
from medt_sim.perf.embedded import EmbeddedSpec, Workload, resolve
from medt_sim.sources import SyntheticSource
from medt_sim.contracts import SyntheticSourceConfig
from medt_sim.tactile.classify import classify_feature_frame
from medt_sim.vision.pipeline import FeaturePipeline
from test_comms_phase31 import native_or_skip

FAST = {"mode": "throughput", "warmup_frames": 5, "measure_frames": 40, "trace_frames": 40, "packets_keep": 64}


def run(**kw):
    return Workload(EmbeddedSpec(**{**FAST, **kw})).run()


# ------------------------------------------------------------------------------------------------ correctness
@pytest.mark.parametrize("profile", ["experimental24", "legacy16"])
def test_embedded_matches_an_independent_run_of_the_production_components(profile):
    spec = EmbeddedSpec(**FAST, profile=profile, scene="translating_object")
    res = Workload(spec).run()
    assert res["status"] == "completed" and res["counts"]["completed"] == 40
    vision, integ = resolve(spec)
    pipe = FeaturePipeline(vision, "ref")
    src = SyntheticSource(SyntheticSourceConfig.model_validate(vision.source.synthetic.model_dump()))
    mapping = integ.exp_mapping() if profile == "experimental24" else None
    legacy = integ.leg_mapping() if profile == "legacy16" else None
    ref = []
    for i in range(spec.warmup_frames + spec.measure_frames):
        fr = src.read()
        f = pipe.process(fr.image_bgr, frame_id=i, source_kind="synthetic", source_index=fr.source_index,
                         source_time_s=fr.source_time_s, time_basis=fr.time_basis).features
        r = classify_feature_frame(f, integ.normalization, integ.classifier(), mapping=mapping, legacy=legacy)
        states, _ = export_wire_states(r, profile, integ.unavailable_policy)
        if i >= spec.warmup_frames:
            ref.append((f, r, states))
    for t, (f, r, states) in zip(res["trace"], ref):
        assert t["patch_ids"] == [p.patch_id for p in f.patches]  # canonical patch order
        assert t["edge_density"] == [None if p.edge_density is None else round(p.edge_density, 5) for p in f.patches]
        assert t["motion_px"] == [None if p.motion_raw_px is None else round(p.motion_raw_px, 4) for p in f.patches]
        assert t["categories"] == [p.category for p in r.patches]
        assert t["states"] == (list(states) if states is not None else None)
    rows, cols = (6, 4) if profile == "experimental24" else (4, 4)
    assert res["trace"][0]["grid"] == [rows, cols]
    assert res["resolved_config"]["patch_count"] == rows * cols
    assert res["packets"]["verification"]["valid"] == res["packets"]["verification"]["checked"] > 0


class _Replay:
    def __init__(self, states_list):
        self.items, self.next_id = list(states_list), 0

    def next(self):
        if not self.items:
            return None
        cmd = StateCommand(self.next_id, tuple(self.items.pop(0)), "manual", 0)
        self.next_id += 1
        return cmd


@pytest.mark.parametrize("profile", ["experimental24", "legacy16"])
def test_embedded_packets_are_byte_identical_to_the_comms_runtime_and_accepted_by_the_receiver(profile):
    if profile == "legacy16":
        native_or_skip()
    res = run(profile=profile, warmup_frames=0, measure_frames=12, scene="static_shapes")
    pk = res["packets"]["retained"]
    states = [t["states"] for t in res["trace"] if t["actionable"]]
    assert len(pk) == len(states) > 0 and [p["wire_frame_id"] for p in pk] == list(range(len(pk)))
    e = CommsEngine(join_timeout_s=2.0)
    e.update_config({"profile": profile, "pattern": "fill", "send_hz": 20.0})
    valid = tuple(res["resolved_config"]["valid_nibbles"]) if profile == "experimental24" else None
    s = e.start(source_factory=lambda _cs: _Replay(states), valid_nibbles=valid)
    try:
        for _ in states:
            e.send_once()
        e.advance_once()
        recs = sorted(s.history, key=lambda r: r["packet_seq"])
        assert [bytes.fromhex(r["wire_hex"]) for r in recs] == [bytes.fromhex(p["wire_hex"]) for p in pk]
        assert all(r["result"] in ("accepted", "accepted_not_observed") for r in recs)
        assert [r["decoded_states"] for r in recs if r.get("decoded_states")] == states[:len(
            [r for r in recs if r.get("decoded_states")])]
    finally:
        e.stop()
        e.shutdown()


def test_throughput_mode_processes_every_frame_in_order_with_source_time_flow():
    res = run(measure_frames=60, fps=30.0)
    c, w = res["counts"], res["window"]
    assert res["status"] == "completed" and c["offered"] == c["completed"] == 60 and c["superseded"] == 0
    idx = [t["source_index"] for t in res["trace"]]
    assert idx == list(range(5, 5 + len(idx)))  # finite, ordered, no frame skipped
    assert all(t["flow_dt_s"] == pytest.approx(1 / 30, abs=1e-6) for t in res["trace"])  # source time, not wall
    assert not res["flow_resets"]
    r = w["rates"]
    assert r["completed_fps_acquisition_inclusive"] == pytest.approx(60 / w["elapsed_s"], rel=1e-3)
    assert r["processing_only_fps"] >= r["completed_fps_acquisition_inclusive"]
    assert res["latency_ms"]["total_ms"]["n"] == 60


def test_throughput_reports_an_exhausted_finite_input_as_incomplete():
    spec = EmbeddedSpec(**{**FAST, "measure_frames": 50})
    w = Workload(spec)
    w.vision.source.synthetic.frame_count = 20  # a finite corpus shorter than requested
    res = w.run()
    assert res["status"] == "incomplete" and "input exhausted after 20" in res["reason"]
    assert res["counts"]["completed"] == 15


@pytest.mark.timing
def test_realtime_mode_supersedes_frames_when_the_pipeline_cannot_keep_pace(monkeypatch):
    w = Workload(EmbeddedSpec(mode="realtime", warmup_s=0.3, measure_s=1.5, fps=30.0, instrumentation="reduced"))
    orig = w.compute

    def slow(*a, **k):
        time.sleep(0.08)  # ~12 fps processing against a 30 fps source
        return orig(*a, **k)
    monkeypatch.setattr(w, "compute", slow)
    res = w.run()
    c = res["counts"]
    assert res["status"] == "completed"
    assert c["superseded"] > 10 and c["completed"] < c["offered"]
    assert c["offered"] - c["superseded"] - c["completed"] in range(-1, 3)  # boundary frames only
    assert res["window"]["rates"]["input_fps"] == pytest.approx(30, abs=2)


def test_reduced_instrumentation_keeps_totals_only():
    res = run(instrumentation="reduced")
    assert set(res["latency_ms"]) == {"total_ms", "acquire_ms", "acquire_plus_total_ms"} and res["trace"] == []


def test_cancellation_is_reported_truthfully():
    w = Workload(EmbeddedSpec(**{**FAST, "measure_frames": 100000}))
    w.cancel.set()
    res = w.run()
    assert res["status"] == "cancelled" and res["counts"]["completed"] == 0


# ------------------------------------------------------------------------------------------------ controller
def test_profiles_and_custom_validation():
    assert C.resolve_profile("cm4_budget")["memory_mib"] == 768 and C.resolve_profile("severe")["cpus"] == 1.0
    p = C.resolve_profile("custom", cpus=3, memory_mib=600, vm={"NCPU": 24, "MemTotal": 16 << 30})
    assert C.run_flags(p) == ["--cpus", "3", "--memory", "600m", "--memory-swap", "600m"]
    assert C.run_flags(C.resolve_profile("desktop")) == []
    for bad in ({"cpus": 99}, {"memory_mib": 10}):
        with pytest.raises(ValueError):
            C.resolve_profile("custom", vm={"NCPU": 24, "MemTotal": 16 << 30}, **bad)
    with pytest.raises(ValueError):
        C.resolve_profile("cm4_budget", cpus=2)
    assert C.run_flags(C.resolve_profile("reduced", cpuset="0-1"))[-2:] == ["--cpuset-cpus", "0-1"]


def _kernel(cpu_max="400000 100000", mem="805306368", swap="0"):
    return cgroup.parse({"cgroup.controllers": "cpu memory", "cpu.max": cpu_max, "memory.max": mem,
                         "memory.swap.max": swap, "cpuset.cpus.effective": "0-23"})


def test_verify_requires_kernel_enforcement_not_just_configuration():
    p = C.resolve_profile("cm4_budget")
    insp = {"HostConfig": {"NanoCpus": 4_000_000_000, "Memory": 768 << 20, "MemorySwap": 768 << 20}}
    assert C.verify(p, insp, _kernel())["valid"]
    bad = C.verify(p, insp, _kernel(cpu_max="max 100000"))  # Docker told, kernel not enforcing
    assert not bad["valid"] and [c["limit"] for c in bad["checks"] if not c["ok"]] == ["cpu"]
    assert not C.verify(p, insp, _kernel(swap="max"))["valid"]  # swap not disabled
    assert not C.verify(p, insp, None)["valid"]  # unverifiable is not valid
    d = C.verify(C.resolve_profile("desktop"), {"HostConfig": {}}, _kernel(cpu_max="max 100000", mem="max", swap="max"))
    assert d["valid"]


def test_outcome_classification_needs_corroborated_oom():
    ok = {"status": "completed"}
    assert C.classify(state={"ExitCode": 0}, result=ok, requested_stop=None, kernel_end=None, oom_event_count=0)[0] \
        == "completed"
    st, reason, _ = C.classify(state={"ExitCode": 0, "OOMKilled": True}, result=ok, requested_stop=None,
                               kernel_end=None, oom_event_count=1)
    assert st == "completed" and "OOM-killed" in reason  # a child was killed; the workload completed
    assert C.classify(state={"ExitCode": 137, "OOMKilled": True}, result=None, requested_stop=None, kernel_end=None,
                      oom_event_count=1)[0] == "oom_killed"
    assert C.classify(state={"ExitCode": 137, "OOMKilled": False}, result=None, requested_stop=None, kernel_end=None,
                      oom_event_count=0)[0] == "unexpected_exit"  # an exit code alone is not OOM
    assert C.classify(state={"ExitCode": 1}, result=None, requested_stop=None, kernel_end=None,
                      oom_event_count=0)[0] == "unexpected_exit"
    assert C.classify(state={"ExitCode": 3}, result={"status": "cancelled"}, requested_stop="cancel",
                      kernel_end=None, oom_event_count=0)[0] == "cancelled"
    assert C.classify(state={"ExitCode": 1}, result={"status": "failed", "reason": "x"}, requested_stop=None,
                      kernel_end=None, oom_event_count=0)[:2] == ("failed", "x")
    assert C.classify(state={"ExitCode": 137}, result=None, requested_stop="timeout", kernel_end=None,
                      oom_event_count=0)[0] == "incomplete"


def test_summary_uses_deltas_over_the_window():
    xs = [{"daemon_t": t, "host_wall": t, "cpu_total_ns": int(t * 2e9), "periods": t * 10,
           "throttled_periods": t * 5, "throttled_time_ns": int(t * 1e8), "mem_current": (50 + t) << 20,
           "anon": 40 << 20, "pids": 9} for t in range(11)]
    s = C.summarize(xs, cpus=4.0, t0=2, t1=8)
    assert s["samples"] == 7 and s["elapsed_s"] == 6 and s["cpu_equivalents"] == 2.0
    assert s["cpu_fraction_of_quota"] == 0.5 and s["throttled_fraction"] == 0.5 and s["memory_current_max_mib"] == 58
    assert C.summarize(xs[:1], cpus=1.0)["samples"] == 1


def test_cgroup_parse():
    out = cgroup.parse({"cpu.max": "max 100000", "memory.max": "max", "memory.events": "low 0\nhigh 0\nmax 3\noom 1\n"
                        "oom_kill 1\n", "memory.peak": "1234\n", "cpuset.cpus.effective": "0-3,8\n"})
    assert out["limits"]["cpu"] == {"quota_us": None, "period_us": 100000, "cpu_equivalents": None}
    assert out["limits"]["memory_max_bytes"] is None and out["limits"]["cpuset_cpu_count"] == 5
    assert out["counters"]["memory_events"]["oom_kill"] == 1 and out["counters"]["memory_peak_bytes"] == 1234
    assert "memory.swap.max" in out["limits"]["unavailable"]


def test_container_bind_mode_is_refused_outside_a_container(monkeypatch, capsys):
    import medt_sim.__main__ as m
    from medt_sim.__main__ import main

    class NoMarker:  # behave as a host without container marker files, even when the suite runs in a container
        def __init__(self, *_):
            pass

        def exists(self):
            return False
    monkeypatch.setattr(m, "Path", NoMarker)
    monkeypatch.delenv("MEDT_SIM_CONTAINER", raising=False)
    assert main(["--container"]) == 2
    monkeypatch.setenv("MEDT_SIM_CONTAINER", "1")  # the variable alone is not enough: no container marker file here
    assert main(["--container"]) == 2
    assert "refusing --container" in capsys.readouterr().err
    assert main(["--host", "0.0.0.0"]) == 2  # ordinary non-loopback binding is still refused


# ------------------------------------------------------------------------------------------------ laboratory API
def _record(rid, workload="embedded_workload", status="completed", profile="cm4_budget", mode="throughput"):
    return {"schema": C.RECORD_SCHEMA, "id": rid, "name": rid, "workload": workload, "status": status,
            "requested_profile": {**C.resolve_profile(profile)}, "verification": {"valid": True},
            "container": {"image_architecture": "amd64"}, "environment": {"docker": {"architecture": "x86_64"}},
            "resources": {"measurement_window": {"cpu_equivalents": 1.5, "cpu_fraction_of_quota": 0.375,
                                                 "throttled_fraction": 0.0, "memory_current_max_mib": 50.0},
                          "memory_peak_mib_kernel": 51.0},
            "workload_result": {"spec": {"mode": mode, "instrumentation": "full", "profile": "experimental24",
                                         "process_width": 320},
                                "window": {"rates": {"completed_fps_acquisition_inclusive": 150.0}},
                                "latency_ms": {"total_ms": {"p50": 6.0, "p95": 8.0}}, "counts": {"completed": 300}}}


def test_constrained_results_in_the_laboratory_api(tmp_path):
    import json as _json
    from fastapi.testclient import TestClient
    from medt_sim.api import create_app
    from medt_sim.engine import Engine
    d = tmp_path / "constrained"
    (d / "run-a").mkdir(parents=True)
    (d / "run-a" / "record.json").write_text(_json.dumps(_record("run-a")))
    (d / "junk").mkdir()
    (d / "junk" / "record.json").write_text("{not json")
    e = Engine()
    app = create_app(e, serve_frontend=False, token="t" * 32, results_dir=tmp_path / "res", constrained_dir=d)
    hdr = {"X-MEDT-Token": "t" * 32}
    with TestClient(app) as cl:
        runs = cl.get("/api/constrained").json()["runs"]
        assert [r["id"] for r in runs] == ["run-a"] and runs[0]["fps"] == 150.0 and runs[0]["limits_verified"]
        body = _json.dumps(_record("run-b", workload="complete_simulator", profile="reduced", mode="realtime"))
        assert cl.post("/api/constrained/import", content=body).status_code == 403  # token required
        assert cl.post("/api/constrained/import", content=body, headers=hdr).json() == {"imported": "run-b"}
        assert cl.post("/api/constrained/import", content="{}", headers=hdr).status_code == 422
        big = "x" * (17 * 1024 * 1024)
        assert cl.post("/api/constrained/import", content=big, headers=hdr).status_code == 413
        cmp = cl.get("/api/constrained/compare?ids=run-a,run-b").json()
        fields = {x["field"] for x in cmp["differences"]}
        assert {"workload", "profile", "benchmark_mode"} <= fields
        assert any("Different workload boundaries" in w for w in cmp["warnings"])
        assert any("is physical Raspberry Pi CM4 performance" in w for w in cmp["warnings"])
        csv_text = cl.get("/api/constrained/export.csv?ids=run-a,run-b").text.splitlines()
        assert csv_text[0].startswith("id,name,status,workload") and len(csv_text) == 3
        assert cl.get("/api/constrained/run-a").json()["id"] == "run-a"
        assert cl.get("/api/constrained/..%2Fx").status_code == 404
        assert cl.post("/api/containers/run", headers=hdr).status_code in (404, 405)  # no launch API exists
    e.shutdown()


def test_emulation_flag_normalizes_architecture_names():
    from medt_sim.perf.constrained import summarize
    r = _record("x")
    assert summarize(r)["emulated"] is False  # image amd64 on an x86_64 engine
    r["container"]["image_architecture"] = "arm64"
    assert summarize(r)["emulated"] is True
