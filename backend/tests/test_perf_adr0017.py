"""ADR-0017: constrained runs started from the dashboard, and the per-frame record.

* the frame log (every frame with usage, superseded frames, the time cap, the end summary);
* reading it back (series, windowed CPU, nearest external sample, re-render and fingerprint verification);
* the launch request (validation, argument list) and the launch manager's ownership and cancel protocol, driven by a
  fake launcher script (no Docker);
* the API endpoints.
Docker itself is exercised by the end-to-end runs described in docs/phase-08-handoff.md.
"""
import gzip
import importlib.util
import json
import sys
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from medt_sim.api import create_app
from medt_sim.engine import Engine
from medt_sim.integration import ExperimentActive
from medt_sim.perf import launch as L
from medt_sim.perf.embedded import EmbeddedSpec, Workload
from medt_sim.perf.framelog import FILE_NAME, SCHEMA, FrameLog
from medt_sim.perf.frames import CPU_WINDOW_S, FrameLogError, FrameRun
from test_perf_phase5b import _record

ROOT = Path(__file__).resolve().parents[2]
TOKEN = "t" * 32
HDR = {"X-MEDT-Token": TOKEN}
FAST = {"mode": "throughput", "warmup_frames": 5, "measure_frames": 40, "trace_frames": 40, "packets_keep": 64}


def _run(tmp_path, **kw):
    d = tmp_path / "run-1"
    d.mkdir(parents=True, exist_ok=True)
    res = Workload(EmbeddedSpec(**{**FAST, "frame_log": True, **kw}), frame_log_path=d / FILE_NAME).run()
    (d / "record.json").write_text(json.dumps({**_record("run-1", status=res["status"]), "workload_result": res}),
                                   encoding="utf-8")
    return d, res


def _lines(d):
    with gzip.open(d / FILE_NAME, "rt", encoding="utf-8") as g:
        return [json.loads(x) for x in g]


# ---------------------------------------------------------------------------------------------- frame log
def test_every_completed_frame_is_logged_with_usage_and_matches_the_result(tmp_path):
    d, res = _run(tmp_path)
    lines = _lines(d)
    head, end, frames = lines[0], lines[-1], [x for x in lines if x["k"] == "f"]
    assert head["k"] == "header" and head["schema"] == SCHEMA and head["grid"]["rows"] * head["grid"]["cols"] == 24
    assert end["k"] == "end" and end["frames"] == len(frames) == 45 and end["dropped_queue_full"] == 0
    assert res["frame_log"]["frames"] == 45 and res["frame_log"]["file"] == FILE_NAME
    assert sum(1 for f in frames if f["m"]) == res["counts"]["completed"]
    assert [f["fid"] for f in frames] == sorted(f["fid"] for f in frames)
    for f in frames:
        assert f["u"]["rss"] > 0 and f["u"]["cpu_s"] >= 0 and len(f["pid"]) == 24
        assert f["ms"]["total"] > 0 and isinstance(f["fp"], int)
    assert json.loads((d / "progress.json").read_text())["phase"] == "finished"


def test_frames_after_the_cap_are_counted_not_logged(tmp_path):
    d, res = _run(tmp_path, measure_frames=400, frame_log_max_s=0.05)
    end = _lines(d)[-1]
    assert end["not_logged_after_cap"] > 0
    assert end["frames"] + end["not_logged_after_cap"] == 405  # throughput mode: nothing is superseded
    assert res["counts"]["completed"] == 400  # the run itself is not shortened by the cap


def test_superseded_frames_and_queue_overflow_are_recorded(tmp_path):
    log = FrameLog(tmp_path / FILE_NAME, {"name": "x"}, 10.0)
    log.start_clock(0)
    log.superseded(1_000_000, fid=3, source_index=3, source_time_s=0.1, measured=False, fp=7)
    log.frame(2_000_000, {"fid": 4, "src": 4, "st": 0.13, "m": True, "fp": 9, "ms": {"total": 1.0}})
    summary = log.close()
    lines = _lines(tmp_path)
    s = [x for x in lines if x["k"] == "s"]
    assert s == [{"k": "s", "t": 0.001, "w": s[0]["w"], "fid": 3, "src": 3, "st": 0.1, "m": False, "fp": 7}]
    assert summary["superseded"] == 1 and summary["frames"] == 1
    # overflow: a full queue drops lines and counts them (never blocks the processing thread)
    log2 = FrameLog(tmp_path / "b.jsonl.gz", {"name": "y"}, 10.0)
    log2.start_clock(0)
    log2.q.maxsize = 1
    with log2.q.mutex:
        log2.q.queue.append({"k": "f", "t": 0, "filler": True})  # occupy the only slot
    for i in range(5):
        log2.frame(i, {"fid": i, "src": i, "st": 0, "m": True, "fp": 0})
    assert log2.counts["dropped_queue_full"] >= 4
    log2.q.maxsize = 0
    log2.close()


# ---------------------------------------------------------------------------------------------- reading back
def test_summary_detail_and_rebuilt_images_are_verified(tmp_path):
    d, _ = _run(tmp_path)
    run = FrameRun(d, json.loads((d / "record.json").read_text()))
    s = run.summary()
    assert s["count"] == 45 and len(s["series"]["t"]) == 45 and s["samples"] == [] and s["cpu_window_s"] == CPU_WINDOW_S
    assert "environment" not in s["header"]
    det = run.detail(10)
    assert det["line"]["fid"] == s["series"]["fid"][10] and det["previous"] == 9 and det["next"] == 11
    assert det["usage"]["rss_mib"] > 0 and det["nearest_sample"] is None
    for i in (0, 30, 5):  # includes a backwards seek
        jpg, info = run.image(i)
        assert jpg[:2] == b"\xff\xd8" and info["verified"] == "verified" and info["source_index"] == run.lines[i]["src"]
    with pytest.raises(IndexError):
        run.detail(45)


def test_a_tampered_fingerprint_is_reported_as_mismatch(tmp_path):
    d, _ = _run(tmp_path)
    lines = _lines(d)
    lines[3]["fp"] ^= 1
    with gzip.open(d / FILE_NAME, "wt", encoding="utf-8") as g:
        g.writelines(json.dumps(x) + "\n" for x in lines)
    jpg, info = FrameRun(d, {}).image(2)
    assert info["verified"] == "mismatch" and jpg is not None


def _write(d, lines, header=None):
    d.mkdir(parents=True, exist_ok=True)
    with gzip.open(d / FILE_NAME, "wt", encoding="utf-8") as g:
        g.write(json.dumps({"k": "header", "schema": SCHEMA, "input": {"kind": "webcam"}, **(header or {})}) + "\n")
        for x in lines:
            g.write(json.dumps(x) + "\n")
        g.write(json.dumps({"k": "end", "frames": len(lines)}) + "\n")


def test_cpu_per_frame_and_over_the_window_are_counter_differences(tmp_path):
    # 1 core busy throughout: cgroup usage grows 1 s per second; frames every 0.1 s, offset w - t = 100 s
    lines = [{"k": "f", "fid": i, "src": i, "st": 0, "m": True, "t": round(0.1 * i, 3), "w": 100 + 0.1 * i,
              "u": {"cpu_s": 0.05 * i, "rss": 2**20 * 10, "cg_cpu_us": 100_000 * i, "cg_mem": 2**20 * 50}}
             for i in range(10)]
    lines.insert(4, {"k": "s", "fid": 99, "src": 99, "st": 0, "m": True, "t": 0.35, "w": 100.35, "fp": 0})
    rec = {"resources": {"samples": [{"daemon_t": 100.0 + 0.25 * j, "mem_current": 2**20 * 52,
                                      "cpu_total_ns": int(0.25e9 * j), "periods": 10 * j, "throttled_periods": j}
                                     for j in range(5)]}}
    _write(tmp_path / "r", lines)
    run = FrameRun(tmp_path / "r", rec)
    s = run.summary()["series"]
    i9 = len(lines) - 1
    assert s["cg_cpu"][i9] == pytest.approx(1.0) and s["proc_cpu"][i9] == pytest.approx(0.5)
    assert s["cg_cpu_w"][i9] == pytest.approx(1.0)
    assert s["cg_cpu_w"][1] is None  # window shorter than half CPU_WINDOW_S: left out of the timeline only
    assert run.detail(1)["usage"]["window_s"] == pytest.approx(0.1)
    assert run.detail(4)["usage"] == {}  # superseded frames have no usage of their own
    assert s["cg_mem_mib"][i9] == 50 and s["rss_mib"][i9] == 10
    near = run.detail(i9)["nearest_sample"]  # frame at t=0.9 -> samples at 0, .25, .5, .75, 1.0: nearest is 1.0
    assert near["index"] == 4 and near["dt_s"] == pytest.approx(0.1) and near["cpu"] == pytest.approx(1.0)
    assert near["throttled_fraction"] == pytest.approx(0.1) and near["memory_mib"] == 52
    assert run.summary()["alignment"]["clock_offset_s"] == pytest.approx(100.0)
    assert run.image(0) == (None, {"verified": "unavailable", "note": "input 'webcam' cannot be rebuilt"})


def test_a_run_without_a_frame_log_is_reported(tmp_path):
    (tmp_path / "x").mkdir()
    with pytest.raises(FrameLogError):
        FrameRun(tmp_path / "x", {})


def test_a_changed_video_is_refused(tmp_path, monkeypatch):
    media = tmp_path / "media"
    media.mkdir()
    monkeypatch.setenv("MEDT_SIM_MEDIA_DIR", str(media))
    (media / "clip.avi").write_bytes(b"not the same video")
    _write(tmp_path / "v", [{"k": "f", "fid": 0, "src": 0, "st": 0, "m": True, "t": 0, "fp": 1, "u": {}}],
           {"input": {"kind": "video", "file": "clip.avi", "sha256": "0" * 64}})
    jpg, info = FrameRun(tmp_path / "v", {}).image(0)
    assert jpg is None and info["verified"] == "unavailable" and "SHA-256" in info["note"]


# ---------------------------------------------------------------------------------------------- launch request
def test_launch_spec_validation(monkeypatch, tmp_path):
    monkeypatch.setenv("MEDT_SIM_MEDIA_DIR", str(tmp_path))
    ok = L.LaunchSpec(name="a-1.b_c")
    assert ok.target == "profile" and ok.profile == "cm4_budget"
    for bad in ({"name": "../x"}, {"name": "-x"}, {"name": "a" * 49}, {"name": "a b"},
                {"profile": "custom"}, {"profile": "cm4_budget", "cpus": 2}, {"target": "hardware"},
                {"hardware": "saved:../../etc"}, {"source": "video"}, {"source": "video", "video": "missing.avi"},
                {"measure_s": 601}, {"fps": 0}, {"warmup_s": 61}, {"measure_frames": 18_001}, {"shell": "x"}):
        with pytest.raises(ValueError):
            L.LaunchSpec(**bad)
    L.LaunchSpec(profile="custom", cpus=1.5)


def test_every_board_size_is_offered_with_the_limits_it_enforces(tmp_path):
    opts = L.hardware_options(None)
    sizes = {(o["module"], o["ram_mib"]) for o in opts if o["source"] == "example"}
    assert {("cm4", r) for r in (1024, 2048, 4096, 8192)} <= sizes  # every CM4 RAM size
    assert {("cm5", r) for r in (2048, 4096, 8192, 16384)} <= sizes  # every CM5 RAM size
    assert {("pi_zero", 512), ("pi_zero_2_w", 512)} <= sizes
    by = {o["id"]: o for o in opts}
    c16 = by["example:15_cm5_16gb_constrained"]
    assert (c16["cpus"], c16["memory_mib"], c16["label"]) == (4.0, 12288, "CM5 16 GB")
    assert (by["example:06_pi_zero_budget"]["cpus"], by["example:06_pi_zero_budget"]["memory_mib"],
            by["example:06_pi_zero_budget"]["cv_threads"]) == (1.0, 384, 1)
    assert by["example:16_pi_zero_2_w_constrained"]["receiver_profile"] == "legacy16"
    order = [(o["module"], o["ram_mib"]) for o in opts]
    assert order.index(("cm4", 8192)) < order.index(("cm5", 2048))  # grouped by board, then RAM
    assert order.index(("pi_zero", 512)) < order.index(("pi_zero_2_w", 512))  # the original Zero, then the Zero 2 W
    m = L.LaunchManager(None, None, tmp_path, enabled=True, in_container=False, python="py")
    for o in opts:  # every offered board resolves to a configuration file the launcher can read
        a = m.argv(L.LaunchSpec(name="x", target="hardware", hardware=o["id"]))
        assert Path([x for x in a if x.startswith("--hardware-config=")][0].split("=", 1)[1]).is_file()


def test_launch_argument_list(tmp_path):
    m = L.LaunchManager(None, None, tmp_path / "out", enabled=True, in_container=False, python="py")
    a = m.argv(L.LaunchSpec(name="x", target="local", measure_s=5))
    assert a[:3] == ["py", str(L.LAUNCHER), "embedded"] and "--local" in a and "--frame-log=true" in a
    assert "--progress-json" in a and "--control-stdin" in a and f"--interval={L.SAMPLING_INTERVAL_S:g}" in a
    assert all(x.startswith("--") and ("=" in x or x in ("--local", "--progress-json", "--control-stdin"))
               for x in a[3:])  # every option bound to its value: nothing can be read as another option
    assert "--measure-s=5" in a and "--max-duration-s=67" in a and not any(x.startswith("--profile") for x in a)
    b = m.argv(L.LaunchSpec(name="x", profile="custom", cpus=1.5, memory_mib=512, mode="throughput"))
    assert {"--profile=custom", "--cpus=1.5", "--memory-mib=512", "--measure-frames=600"} <= set(b)
    c = m.argv(L.LaunchSpec(name="x", target="hardware", hardware="example:05_cm5_2gb_constrained"))
    hw = [x for x in c if x.startswith("--hardware-config=")]
    assert hw and Path(hw[0].split("=", 1)[1]).is_file() and not any(x.startswith("--receiver-profile") for x in c)
    with pytest.raises(FileNotFoundError):
        m.argv(L.LaunchSpec(name="x", target="hardware", hardware="example:nope"))


def _launcher_module():
    spec = importlib.util.spec_from_file_location("medt_container_t", ROOT / "scripts" / "medt_container.py")
    mc = importlib.util.module_from_spec(spec)
    sys.path.insert(0, str(ROOT / "scripts"))
    try:
        spec.loader.exec_module(mc)
    finally:
        sys.path.pop(0)
    return mc


def test_a_local_run_needs_no_docker(tmp_path, monkeypatch):
    """Regression (macOS CI): a --local run must not touch Docker, not even the CLI."""
    mc = _launcher_module()

    def no_docker(*_a, **_k):
        raise FileNotFoundError("docker")
    monkeypatch.setattr(mc.C, "DockerAPI", no_docker)
    seen = {}

    class FakeLocal:
        def __init__(self, **kw):
            seen.update(kw)
    monkeypatch.setattr(mc.C, "LocalRun", FakeLocal)
    monkeypatch.setattr(mc, "_run", lambda r, control_stdin=False: {"id": "x", "status": "completed", "reason": None})
    assert mc.main(["embedded", "--local", "--name=x", f"--out-root={tmp_path}", "--mode=throughput",
                    "--measure-frames=10"]) == 0
    assert seen["name"] == "x"
    with pytest.raises(FileNotFoundError):  # container commands still need Docker
        mc.main(["embedded", "--name=x", f"--out-root={tmp_path}"])


def test_launcher_values_that_look_like_numbers_stay_text():
    mc = _launcher_module()
    assert mc._spec_value("video", "2024clip.avi") == "2024clip.avi"
    assert mc._spec_value("fps", "30") == 30 and mc._spec_value("frame_log", "true") is True
    assert mc._spec_value("frame_log_max_s", "600") == 600


# ---------------------------------------------------------------------------------------------- launch manager
FAKE = r'''
import json, os, sys, threading
name = [a for a in sys.argv if a.startswith("--name=")][0][7:]
open(os.environ["FAKE_ARGV_OUT"], "w").write(json.dumps(sys.argv))
def emit(**ev): print("MEDT_PROGRESS " + json.dumps(ev), flush=True)
emit(phase="starting", id="fake-1")
emit(phase="limits_checked", valid=True, deferred=False, checks=[])
cancel = threading.Event()
def rd():
    for line in sys.stdin:
        if line.strip() == "cancel":
            break
    cancel.set()
threading.Thread(target=rd, daemon=True).start()
if name == "crash":
    sys.exit(3)
for i in range(400 if name.startswith("hold") else 2):
    if cancel.wait(0.05):
        break
    emit(phase="running", elapsed_s=i * 0.05, workload={"frames": i}, usage={"cpu": 0.5, "memory_mib": 50})
emit(phase="finished", id="fake-1", status="cancelled" if cancel.is_set() else "completed", reason=None)
'''


def _wait(fn, timeout=20.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        v = fn()
        if v:
            return v
        time.sleep(0.05)
    raise AssertionError("timed out")


@pytest.fixture()
def app_launch(tmp_path, monkeypatch):
    fake = tmp_path / "fake_launcher.py"
    fake.write_text(FAKE, encoding="utf-8")
    monkeypatch.setenv("FAKE_ARGV_OUT", str(tmp_path / "argv.json"))
    monkeypatch.delenv("MEDT_SIM_CONTAINER", raising=False)
    e = Engine()
    app = create_app(e, serve_frontend=False, token=TOKEN, results_dir=tmp_path / "res",
                     constrained_dir=tmp_path / "con", hardware_dir=tmp_path / "hw", allow_container_launch=True,
                     launcher=fake)
    with TestClient(app) as cl:
        yield cl, app, tmp_path
    e.shutdown()


def _status(cl):
    return cl.get("/api/constrained/launch").json()


def test_launch_holds_ownership_until_the_launcher_exits(app_launch):
    cl, app, tmp = app_launch
    integ = app.state.launches.integration
    assert cl.post("/api/constrained/launch", json={"name": "hold-1", "target": "local"}).status_code == 403
    r = cl.post("/api/constrained/launch", json={"name": "hold-1", "target": "local"}, headers=HDR)
    assert r.status_code == 202 and r.json()["options"]["profiles"]
    assert integ.experiment_owner == "constrained run hold-1"
    with pytest.raises(ExperimentActive):
        integ.acquire_experiment("someone else")
    assert cl.post("/api/constrained/launch", json={"name": "hold-2", "target": "local"},
                   headers=HDR).json()["error"] == "launch_busy"
    _wait(lambda: _status(cl)["run"].get("phase") == "running")
    st = _status(cl)
    assert st["run"]["limits"]["valid"] and st["usage"] and st["run"]["workload"]["frames"] >= 0
    argv = json.loads((tmp / "argv.json").read_text())
    assert "--name=hold-1" in argv and "--local" in argv
    c = cl.post("/api/constrained/launch/cancel", headers=HDR)
    assert c.status_code == 200 and c.json()["run"]["state"] == "cancelling"
    _wait(lambda: _status(cl)["run"]["state"] == "finished")
    st = _status(cl)["run"]
    assert st["result"]["status"] == "cancelled" and st["cancel_requested"] and st["exit_code"] == 0
    assert integ.experiment_owner is None
    assert cl.post("/api/constrained/launch/cancel", headers=HDR).json()["error"] == "not_running"


def test_a_completed_and_a_crashed_launcher(app_launch):
    cl, app, _ = app_launch
    assert cl.post("/api/constrained/launch", json={"name": "quick", "target": "local"}, headers=HDR).status_code == 202
    _wait(lambda: _status(cl)["run"]["state"] == "finished")
    assert _status(cl)["run"]["result"]["status"] == "completed"
    assert cl.post("/api/constrained/launch", json={"name": "crash", "target": "local"}, headers=HDR).status_code == 202
    _wait(lambda: _status(cl)["run"]["state"] == "finished")
    st = _status(cl)["run"]
    assert st["result"]["status"] == "launcher_failed" and st["exit_code"] == 3
    assert app.state.launches.integration.experiment_owner is None


def test_launch_is_refused_while_the_engines_are_in_use(app_launch):
    cl, app, _ = app_launch
    integ = app.state.launches.integration
    integ.acquire_experiment("a laboratory experiment")
    try:
        r = cl.post("/api/constrained/launch", json={"name": "x", "target": "local"}, headers=HDR)
        assert r.status_code == 409 and _status(cl)["run"]["state"] == "idle"
    finally:
        integ.release_experiment("a laboratory experiment")
    assert cl.post("/api/constrained/launch", json={"name": "../x"}, headers=HDR).status_code == 422


def test_launch_is_off_by_default_and_inside_a_container(tmp_path, monkeypatch):
    monkeypatch.delenv("MEDT_SIM_ALLOW_CONTAINER_LAUNCH", raising=False)
    e = Engine()
    app = create_app(e, serve_frontend=False, token=TOKEN, results_dir=tmp_path / "res",
                     constrained_dir=tmp_path / "con", hardware_dir=tmp_path / "hw")
    with TestClient(app) as cl:
        st = _status(cl)
        assert not st["enabled"] and "--allow-container-launch" in st["disabled_reason"]
        assert cl.post("/api/constrained/launch", json={"target": "local"}, headers=HDR).json()["error"] \
            == "launch_disabled"
        assert cl.get("/api/constrained/launch/preflight").status_code == 409
    e.shutdown()
    m = L.LaunchManager(None, None, tmp_path, enabled=True, in_container=True)
    assert "inside a container" in m.disabled_reason()


# ---------------------------------------------------------------------------------------------- frames API
def test_frames_api(tmp_path):
    _run(tmp_path / "con")
    e = Engine()
    app = create_app(e, serve_frontend=False, token=TOKEN, results_dir=tmp_path / "res",
                     constrained_dir=tmp_path / "con", hardware_dir=tmp_path / "hw")
    with TestClient(app) as cl:
        rows = cl.get("/api/constrained").json()["runs"]
        assert [r["frame_log"] for r in rows] == [True]
        s = cl.get("/api/constrained/run-1/frames").json()
        assert s["count"] == 45
        assert cl.get("/api/constrained/run-1/frames/7").json()["line"]["fid"] == s["series"]["fid"][7]
        img = cl.get("/api/constrained/run-1/frames/7/image")
        assert img.status_code == 200 and img.headers["content-type"] == "image/jpeg"
        assert img.headers["X-Frame-Verified"] == "verified"
        assert cl.get("/api/constrained/run-1/frames/45").status_code == 404
        assert cl.get("/api/constrained/run-1/frames/45/image").status_code == 404
        assert cl.get("/api/constrained/nope/frames").status_code == 404
        assert cl.get("/api/constrained/..%2Fx/frames").status_code == 404
        (tmp_path / "con" / "run-2").mkdir()
        (tmp_path / "con" / "run-2" / "record.json").write_text(json.dumps({"id": "run-2", "name": "run-2"}))
        assert cl.get("/api/constrained/run-2/frames").json()["error"] == "no_frame_log"
    e.shutdown()


def test_saved_frames_are_kept_across_server_restarts(tmp_path):
    """A run's frames live in its own directory under the constrained results folder: a new server (a new session)
    lists the run with its frames and serves the same frames and verified images. A run whose frames file was removed
    is listed without frames instead of offering a viewer that cannot open."""
    _run(tmp_path / "con")
    seen = []
    for _ in range(2):  # two separate servers over the same folder, as after a restart
        e = Engine()
        app = create_app(e, serve_frontend=False, token=TOKEN, results_dir=tmp_path / "res",
                         constrained_dir=tmp_path / "con", hardware_dir=tmp_path / "hw")
        with TestClient(app) as cl:
            assert [r["frame_log"] for r in cl.get("/api/constrained").json()["runs"]] == [True]
            s = cl.get("/api/constrained/run-1/frames").json()
            img = cl.get("/api/constrained/run-1/frames/3/image")
            assert img.headers["X-Frame-Verified"] == "verified"
            seen.append((s["count"], s["series"]["fid"], img.content))
        e.shutdown()
    assert seen[0] == seen[1] and seen[0][0] == 45
    (tmp_path / "con" / "run-1" / FILE_NAME).unlink()
    e = Engine()
    app = create_app(e, serve_frontend=False, token=TOKEN, results_dir=tmp_path / "res",
                     constrained_dir=tmp_path / "con", hardware_dir=tmp_path / "hw")
    with TestClient(app) as cl:
        assert [r["frame_log"] for r in cl.get("/api/constrained").json()["runs"]] == [False]
    e.shutdown()


def test_deleting_a_run_removes_its_folder_and_frames(tmp_path):
    _run(tmp_path / "con")
    (tmp_path / "con" / "run-2").mkdir()
    (tmp_path / "con" / "run-2" / "record.json").write_text(json.dumps(_record("run-2")), encoding="utf-8")
    outside = tmp_path / "keep.txt"
    outside.write_text("x")
    e = Engine()
    app = create_app(e, serve_frontend=False, token=TOKEN, results_dir=tmp_path / "res",
                     constrained_dir=tmp_path / "con", hardware_dir=tmp_path / "hw")
    with TestClient(app) as cl:
        assert cl.get("/api/constrained/run-1/frames").status_code == 200  # cached
        assert cl.delete("/api/constrained/run-1").status_code in (401, 403)  # token required, nothing removed
        assert (tmp_path / "con" / "run-1" / FILE_NAME).is_file()
        assert cl.delete("/api/constrained/run-1", headers=HDR).json() == {"deleted": "run-1"}
        assert not (tmp_path / "con" / "run-1").exists()
        assert [r["id"] for r in cl.get("/api/constrained").json()["runs"]] == ["run-2"]
        assert cl.get("/api/constrained/run-1/frames").status_code == 404  # not served from the cache
        assert cl.delete("/api/constrained/run-1", headers=HDR).status_code == 404
        for bad in ("..", "..%2Fkeep.txt", "%2E%2E"):
            assert cl.delete(f"/api/constrained/{bad}", headers=HDR).status_code in (404, 405)
        assert outside.is_file() and (tmp_path / "con").is_dir()
    e.shutdown()


def test_the_run_in_progress_cannot_be_deleted(tmp_path, monkeypatch):
    for rid in ("run-a", "run-b"):
        (tmp_path / "con" / rid).mkdir(parents=True)
        (tmp_path / "con" / rid / "record.json").write_text(json.dumps(_record(rid)), encoding="utf-8")
    monkeypatch.setattr(L.LaunchManager, "active_run", lambda self: (True, "run-a"))
    e = Engine()
    app = create_app(e, serve_frontend=False, token=TOKEN, results_dir=tmp_path / "res",
                     constrained_dir=tmp_path / "con", hardware_dir=tmp_path / "hw")
    with TestClient(app) as cl:
        r = cl.delete("/api/constrained/run-a", headers=HDR)
        assert r.status_code == 409 and r.json()["error"] == "run_active"
        assert (tmp_path / "con" / "run-a" / "record.json").is_file()
        assert cl.delete("/api/constrained/run-b", headers=HDR).json() == {"deleted": "run-b"}
    monkeypatch.setattr(L.LaunchManager, "active_run", lambda self: (True, None))  # id not reported yet
    with TestClient(app) as cl:
        assert cl.delete("/api/constrained/run-a", headers=HDR).status_code == 409
    e.shutdown()
