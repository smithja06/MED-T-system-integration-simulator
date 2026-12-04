"""Phase 5B.1: container experiment integrity.

1. The launcher preserves the AUTHORITATIVE workload result (Mode A lab result, Mode B result file) through
   cancellation, deadlines and shutdown; a saved failure is never turned into a cancellation.
2. Mode B real-time windows use the ACTUAL monotonic measurement interval (cancellation, input exhaustion, the
   max-duration cap), never the configured one.
3. One resource-verification policy at every result path (controller and workload readings): a mismatch is never a
   completed constrained trial; unavailable verification is never presented as verified.

The launcher is driven through a fake Docker (no Docker needed); the real-container reproductions are in
docs/phase-05b1-handoff.md.
"""
import json
import threading
import time
from pathlib import Path

import pytest

from medt_sim.perf import cgroup
from medt_sim.perf import container as C
from medt_sim.perf.constrained import compare, export_csv, summarize
from medt_sim.perf.embedded import EmbeddedSpec, Workload

MiB = 1 << 20


def kern(cpus=1.0, mib=256, source="/sys/fs/cgroup"):
    k = cgroup.parse({"cgroup.controllers": "cpu memory", "cpu.max": f"{int(cpus * 100000)} 100000",
                      "memory.max": str(mib * MiB), "memory.swap.max": "0", "cpuset.cpus.effective": "0-23",
                      "memory.peak": str(40 * MiB), "memory.events": "low 0\nhigh 0\nmax 0\noom 0\noom_kill 0\n"})
    k["source"] = source
    return k


def hc(cpus=1.0, mib=256):
    return {"NanoCpus": int(cpus * 1e9), "Memory": mib * MiB, "MemorySwap": mib * MiB}


SEVERE = C.resolve_profile("severe")


# ------------------------------------------------------------------------------------------------ 1. outcome
def test_saved_result_is_authoritative_over_the_launchers_stop_request():
    cl = C.classify
    # an operational failure saved before/while the launcher cancelled stays failed, with its diagnostic
    st, reason, _ = cl(state={"ExitCode": 143}, result={"status": "failed", "reason": "native host EOF"},
                       requested_stop="cancel", kernel_end=None, oom_event_count=0, exit_code_applies=False)
    assert (st, reason) == ("failed", "native host EOF")
    # a healthy acknowledged cancel stays cancelled
    assert cl(state={"ExitCode": 3}, result={"status": "cancelled"}, requested_stop="cancel", kernel_end=None,
              oom_event_count=0)[0] == "cancelled"
    # a committed completion is never acknowledged as cancelled
    assert cl(state={"ExitCode": 0}, result={"status": "completed"}, requested_stop="cancel", kernel_end=None,
              oom_event_count=0)[0] == "completed"
    # genuine measurement-phase incomplete outcomes are kept
    assert cl(state={"ExitCode": 2}, result={"status": "incomplete", "reason": "input ended"}, requested_stop=None,
              kernel_end=None, oom_event_count=0)[:2] == ("incomplete", "input ended")
    # a deadline stop the workload recorded as cancelled is incomplete, not cancelled
    assert cl(state={"ExitCode": 3}, result={"status": "cancelled"}, requested_stop="timeout", kernel_end=None,
              oom_event_count=0)[0] == "incomplete"
    # Mode A: the controller stops the container itself, so its exit code does not void a completed lab result
    assert cl(state={"ExitCode": 143}, result={"status": "completed"}, requested_stop=None, kernel_end=None,
              oom_event_count=0, exit_code_applies=False)[0] == "completed"
    assert cl(state={"ExitCode": 1}, result={"status": "completed"}, requested_stop=None, kernel_end=None,
              oom_event_count=0)[0] == "failed"
    # without a result the launcher says what it checked
    st, reason, _ = cl(state={"ExitCode": 143}, result=None, requested_stop="cancel", kernel_end=None,
                       oom_event_count=0, no_result_note="checked: results file result.json")
    assert st == "cancelled" and "no workload result was found" in reason and "result.json" in reason
    # ordinary unexpected exit / OOM classification is unchanged
    assert cl(state={"ExitCode": 137}, result=None, requested_stop=None, kernel_end=None,
              oom_event_count=0)[0] == "unexpected_exit"
    assert cl(state={"ExitCode": 137, "OOMKilled": True}, result=None, requested_stop=None, kernel_end=None,
              oom_event_count=1)[0] == "oom_killed"


# ------------------------------------------------------------------------------------------------ 3. verification
def test_one_verification_policy_for_every_reading():
    vo = C.verify_observations
    ok = vo(SEVERE, [("controller_start", hc(), kern()), ("workload_end", hc(), kern())])
    assert ok["state"] == "verified" and ok["valid"]
    # mismatch at the initial check
    assert vo(SEVERE, [("controller_start", hc(2, 512), kern(2, 512))])["state"] == "mismatch"
    # initial reading unavailable, the workload's own reading disagrees -> mismatch (was: completed + unverified)
    m = vo(SEVERE, [("controller_start", hc(2, 512), None), ("workload_start", hc(2, 512), kern(2, 512))])
    assert m["state"] == "mismatch" and m["decisive_source"] == "workload_start" and not m["valid"]
    assert {c["limit"]: c["kernel_observed"] for c in m["checks"]}["cpu"] == 2.0
    # initially unavailable, later matching evidence -> verified
    assert vo(SEVERE, [("controller_start", hc(), None), ("workload_start", hc(), kern())])["state"] == "verified"
    # a later reading that disagrees overrides an earlier match (e.g. limits changed during the run)
    assert vo(SEVERE, [("controller_start", hc(), kern()), ("workload_end", hc(2, 512), kern(2, 512))])[
        "state"] == "mismatch"
    # nothing readable anywhere (incl. a reading taken outside any cgroup) -> unavailable, never verified
    u = vo(SEVERE, [("controller_start", hc(), None), ("workload_start", hc(), kern(source=None))])
    assert u["state"] == "unavailable" and not u["valid"] and u["checks"][0]["limit"] == "kernel"
    # a reading whose limit files could not be read is unavailable evidence, not a mismatch
    blind = cgroup.parse({"cgroup.controllers": None})
    blind["source"] = "docker exec"
    assert vo(SEVERE, [("controller_start", hc(), blind)])["state"] == "unavailable"


# ------------------------------------------------------------------------------------------------ fake Docker
class FakeDocker:
    """Enough of the Docker CLI / Engine API for ContainerRun.run(): the 'container' is a thread that writes the
    workload result into the run directory (as the real workload does through its bind mount)."""

    def __init__(self, run_dir_of, *, applied=(1.0, 256), kernel_at_start=True, workload=None, exit_code=0,
                 run_s=0.3):
        self.run_dir_of, self.applied, self.kernel_at_start = run_dir_of, applied, kernel_at_start
        self.workload, self.exit_code, self.run_s = workload, exit_code, run_s
        self.running = False
        self.final_exit = None
        self.stopped = threading.Event()
        self.removed = False

    # CLI
    def docker(self, *args, timeout=60, check=True):
        class R:
            returncode, stdout, stderr = 0, "", ""
        r = R()
        if args[0] == "run":
            self.running = True
            r.stdout = "cid123\n"

            def body():
                end = time.monotonic() + self.run_s
                while time.monotonic() < end and not self.stopped.is_set():
                    time.sleep(0.01)
                stopped = self.stopped.is_set()
                if self.workload:
                    self.workload(self.run_dir_of(), stopped)
                # like Docker: the exit code is fixed when the process ends (a SIGTERM-ed workload exits 3 after
                # writing its cancelled result; one without a handler would be 143)
                self.final_exit = (3 if self.workload else 143) if stopped and self.exit_code == 0 else self.exit_code
                self.running = False
            threading.Thread(target=body, daemon=True).start()
        elif args[0] == "stop":
            self.stopped.set()
            for _ in range(300):
                if not self.running:
                    break
                time.sleep(0.01)
        elif args[0] == "rm":
            self.removed = True
        return r

    def read_kernel(self, cid):
        return kern(*self.applied, source="docker exec") if self.kernel_at_start else None

    # Engine API
    def get(self, path):
        if path.startswith("/containers/") and path.endswith("/json"):
            return {"Image": "sha256:img", "Platform": "linux", "Mounts": [],
                    "HostConfig": {**hc(*self.applied), "Privileged": False, "CapDrop": ["ALL"],
                                   "ReadonlyRootfs": True, "NetworkMode": "none"},
                    "State": {"Running": self.running, "Status": "running" if self.running else "exited",
                              "ExitCode": None if self.running else self.final_exit,
                              "OOMKilled": False, "Error": ""}}
        if path.startswith("/images/"):
            return {"Architecture": "amd64"}
        return {}


@pytest.fixture
def fake(monkeypatch, tmp_path):
    holder = {}

    def make(**kw):
        f = FakeDocker(lambda: holder["run"].dir, **kw)
        monkeypatch.setattr(C, "docker", f.docker)
        monkeypatch.setattr(C, "read_kernel", f.read_kernel)
        monkeypatch.setattr(C, "environment", lambda api: {"docker": {"architecture": "x86_64"}})
        monkeypatch.setattr(C, "phase_times", lambda cid: {})
        monkeypatch.setattr(C, "log_tail", lambda cid, n=40: ["log line"])
        monkeypatch.setattr(C, "oom_events", lambda api, cid, a, b: 0)
        monkeypatch.setattr(C, "_git_commit", lambda: "test")
        return f
    holder["make"] = make
    holder["tmp"] = tmp_path
    return holder


def embedded_result(status="completed", cg_start=None, cg_end=None, reason=None):
    def write(d: Path, stopped: bool):
        res = {"status": "cancelled" if stopped and status == "completed" else status, "reason": reason,
               "spec": {"mode": "throughput"}, "window": {"rates": {"completed_fps_acquisition_inclusive": 100.0}}}
        if cg_start is not None:
            res["cgroup_start"] = cg_start
        if cg_end is not None:
            res["cgroup_end"] = cg_end
        (d / "result.json").write_text(json.dumps(res), encoding="utf-8")
    return write


def runner(holder, f, workload="embedded_workload", spec=None, cls=C.ContainerRun, profile=SEVERE):
    r = cls(workload=workload, profile=profile, out_root=holder["tmp"], name="t", spec=spec or {},
            image="img", interval_s=0.05, deadline_s=10, api=f)
    holder["run"] = r
    return r


def test_launcher_matching_limits_complete_and_are_valid(fake):
    f = fake["make"](workload=embedded_result(cg_start=kern(), cg_end=kern()))
    rec = runner(fake, f).run()
    assert rec["status"] == "completed" and rec["verification"]["state"] == "verified"
    assert [o["source"] for o in rec["verification"]["observations"]] == [
        "controller_start", "workload_start", "workload_end"]
    assert rec["cleanup"]["removed"] and rec["workload_status"] == "completed"
    row = summarize(rec)
    assert row["valid_constrained_trial"] and row["kernel_cpus"] == 1.0 and row["kernel_memory_mib"] == 256


def test_launcher_refuses_a_mismatch_found_at_the_initial_check(fake):
    f = fake["make"](applied=(2.0, 512), run_s=5)
    rec = runner(fake, f).run()
    assert rec["status"] == "resource_limits_not_applied" and rec["verification"]["state"] == "mismatch"
    assert rec["cleanup"]["removed"] and "limits_mismatch" in rec["resource_flags"]


def test_launcher_rejects_a_mismatch_found_only_in_the_workloads_own_reading(fake):
    # reproduces the review: requested 1 CPU / 256 MiB, applied 2 / 512, initial reading unavailable
    f = fake["make"](applied=(2.0, 512), kernel_at_start=False,
                     workload=embedded_result(cg_start=kern(2, 512), cg_end=kern(2, 512)))
    rec = runner(fake, f).run()
    assert rec["status"] == "resource_limits_not_applied"  # was: completed with limits_unverified
    assert rec["verification"]["decisive_source"] == "workload_start"
    assert rec["workload_status"] == "completed" and rec["workload_result"] is not None  # kept for diagnosis
    assert "workload outcome kept for diagnosis: completed" in rec["reason"]
    row = summarize(rec)
    assert row["verification_state"] == "mismatch" and not row["valid_constrained_trial"]
    assert (row["requested_cpus"], row["docker_cpus"], row["kernel_cpus"]) == (1.0, 2.0, 2.0)
    assert (row["requested_memory_mib"], row["docker_memory_mib"], row["kernel_memory_mib"]) == (256, 512, 512)
    cmp = compare([rec, rec])
    assert any("MISMATCHED" in w for w in cmp["warnings"]) and cmp["diagnostic_only"] == [rec["id"], rec["id"]]
    csv = export_csv([rec]).splitlines()
    hdr = csv[0].split(",")
    vals = dict(zip(hdr, csv[1].split(",")))
    assert vals["verification_state"] == "mismatch" and vals["kernel_cpus"] == "2.0" and vals["requested_cpus"] == "1.0"


def test_launcher_verifies_from_later_evidence_when_the_initial_reading_is_unavailable(fake):
    f = fake["make"](kernel_at_start=False, workload=embedded_result(cg_start=kern(), cg_end=kern()))
    rec = runner(fake, f).run()
    assert rec["status"] == "completed" and rec["verification"]["state"] == "verified"
    assert rec["verification"]["decisive_source"] == "workload_start"


def test_launcher_never_presents_unavailable_verification_as_a_completed_trial(fake):
    f = fake["make"](kernel_at_start=False, workload=embedded_result())  # no cgroup readings anywhere
    rec = runner(fake, f).run()
    assert rec["status"] == "incomplete" and "could not be verified" in rec["reason"]
    assert rec["workload_status"] == "completed" and "limits_unverified" in rec["resource_flags"]
    row = summarize(rec)
    assert row["verification_state"] == "unavailable" and not row["limits_verified"]
    assert not row["kernel_limits_known"] and row["kernel_cpus"] is None and not row["valid_constrained_trial"]


def test_launcher_keeps_the_workloads_saved_result_through_cancellation(fake):
    f = fake["make"](workload=embedded_result(cg_start=kern(), cg_end=kern()), run_s=5)
    r = runner(fake, f)
    threading.Timer(0.3, r.cancel_evt.set).start()
    rec = r.run()
    assert rec["status"] == "cancelled" and rec["workload_status"] == "cancelled"  # healthy cancellation
    assert rec["launcher"] == {"requested_stop": "cancel", "cancel_requested": True}
    assert rec["workload_result_retrieval"]["found"] and rec["cleanup"]["removed"]


def test_launcher_keeps_a_saved_failure_through_cancellation(fake):
    f = fake["make"](workload=embedded_result(status="failed", reason="capture failed: EOF", cg_start=kern()),
                     run_s=5, exit_code=1)
    r = runner(fake, f)
    threading.Timer(0.3, r.cancel_evt.set).start()
    rec = r.run()
    assert (rec["status"], rec["reason"]) == ("failed", "capture failed: EOF")
    assert rec["launcher"]["cancel_requested"]


def test_launcher_says_what_it_checked_when_no_result_exists(fake):
    f = fake["make"](run_s=0.2, exit_code=137)
    rec = runner(fake, f).run()
    assert rec["status"] == "unexpected_exit" and rec["workload_result"] is None
    rr = rec["workload_result_retrieval"]
    assert rr["found"] is False and "results file result.json" in rr["checked"] and rr["note"]
    assert rec["log_tail"] == ["log line"] and rec["cleanup"]["removed"]


class ModeAFake(C.ContainerRun):
    """Mode A without HTTP: the lab saved FAILED (native EOF), then the launcher cancelled and its HTTP wait got
    nothing; the authoritative result must be retrieved from the lab's mounted results directory."""
    lab_status = "failed"

    def _drive_simulator(self, t_end):
        self.eid = "exp-1"
        res = {"id": "exp-1", "status": self.lab_status,
               "reason": "integrated session error during warm-up: native host output ended unexpectedly (EOF)",
               "cancellation": {"acknowledged": False, "failure_preserved": True}}
        (self.dir / "sim" / "exp-1.json").write_text(json.dumps(res), encoding="utf-8")
        self.cancel_evt.set()
        self.retrieval["cancel_posted"] = "launcher cancel"
        self.retrieval["checked"].append("GET /api/experiments/exp-1 (bounded wait)")
        return None, {}


def test_mode_a_failure_saved_by_the_lab_survives_launcher_cancellation(fake):
    f = fake["make"](run_s=5)
    rec = runner(fake, f, workload="complete_simulator", spec={"run": {"profile": "legacy16"}},
                 cls=ModeAFake).run()
    assert rec["status"] == "failed" and "EOF" in rec["reason"]  # was: cancelled, workload_result null
    assert rec["workload_result"]["cancellation"]["failure_preserved"] is True
    assert rec["workload_result_retrieval"]["method"] == "results_file" and rec["launcher"]["cancel_requested"]
    assert rec["cleanup"]["removed"]


def test_mode_a_healthy_cancellation_stays_cancelled(fake):
    class Healthy(ModeAFake):
        lab_status = "cancelled"
    f = fake["make"](run_s=5)
    rec = runner(fake, f, workload="complete_simulator", spec={"run": {}}, cls=Healthy).run()
    assert rec["status"] == "cancelled" and rec["workload_status"] == "cancelled"


def test_legacy_records_derive_their_verification_state():
    rec = {"id": "old", "verification": {"valid": False, "checks": [
        {"limit": "cpu", "requested": 1.0, "docker_configured": 2.0, "kernel_observed": 2.0, "ok": False}]},
        "requested_profile": SEVERE, "status": "completed"}
    assert summarize(rec)["verification_state"] == "mismatch"
    rec["verification"] = {"valid": False, "checks": [{"limit": "kernel", "kernel_observed": None, "ok": False}]}
    assert summarize(rec)["verification_state"] == "unavailable"
    assert summarize({"id": "l", "execution": "local_desktop", "status": "completed"})["verification_state"] == \
        "not_applicable"


# ------------------------------------------------------------------------------------------------ 2. real-time window
RT = {"mode": "realtime", "fps": 30.0, "instrumentation": "reduced"}


def test_realtime_cancellation_uses_the_actual_interval():
    w = Workload(EmbeddedSpec(**RT, warmup_s=0.2, measure_s=12.0))
    t0 = time.monotonic()
    threading.Timer(1.2, w.cancel.set).start()
    res = w.run()
    wall = time.monotonic() - t0
    win = res["window"]
    assert res["status"] == "cancelled" and win["end"] == "cancelled" and win["requested_measure_s"] == 12.0
    assert 0.85 <= win["elapsed_s"] <= 1.3 and win["elapsed_s"] < wall  # was: 12.0
    assert win["rates"]["completed_fps"] == pytest.approx(res["counts"]["completed"] / win["elapsed_s"], rel=1e-3)
    assert win["rates"]["completed_fps"] == pytest.approx(30, abs=4)
    assert win["cpu"]["interval_s"] == pytest.approx(win["elapsed_s"], abs=0.15)


def test_realtime_input_exhaustion_uses_the_actual_interval():
    w = Workload(EmbeddedSpec(**RT, warmup_s=0.2, measure_s=2.0))
    w.vision.source.synthetic.frame_count = 30  # 1.0 s of source at 30 fps: ends ~0.8 s into the window
    res = w.run()
    win = res["window"]
    assert res["status"] == "incomplete" and win["end"] == "input_ended"
    assert 0.6 <= win["elapsed_s"] <= 1.0  # was: the requested 2.0
    assert win["rates"]["completed_fps"] == pytest.approx(30, abs=4)


def test_realtime_max_duration_cap_is_enforced_and_never_completed():
    w = Workload(EmbeddedSpec(**RT, warmup_s=0.5, measure_s=12.0, max_duration_s=0.05))
    t0 = time.monotonic()
    res = w.run()
    assert time.monotonic() - t0 < 0.6  # was ~1.1 s and 'completed'
    win = res["window"]
    assert res["status"] == "incomplete" and win["end"] == "max_duration" and "max_duration_s 0.05" in res["reason"]
    assert win["measurement_started"] is False and win["elapsed_s"] == 0.0 and win["rates"]["completed_fps"] is None
    assert win["run_elapsed_s"] < 0.2


def test_realtime_cap_during_measurement_keeps_the_partial_result():
    res = Workload(EmbeddedSpec(**RT, warmup_s=0.2, measure_s=10.0, max_duration_s=1.0)).run()
    win = res["window"]
    assert res["status"] == "incomplete" and win["end"] == "max_duration"
    assert 0.7 <= win["elapsed_s"] <= 0.9 and res["counts"]["completed"] > 15


def test_realtime_completed_window_is_the_requested_interval():
    res = Workload(EmbeddedSpec(**RT, warmup_s=0.2, measure_s=1.0)).run()
    win = res["window"]
    assert res["status"] == "completed" and win["end"] == "window_end"
    assert win["elapsed_s"] == pytest.approx(1.0, abs=1e-6) and win["rates"]["completed_fps"] == pytest.approx(30, abs=3)


def test_throughput_cpu_rate_uses_its_own_interval():
    res = Workload(EmbeddedSpec(mode="throughput", warmup_frames=2, measure_frames=30, instrumentation="reduced")).run()
    assert res["status"] == "completed"
    assert res["window"]["cpu"]["interval_s"] >= res["window"]["elapsed_s"]
    assert res["window"]["requested_measure_frames"] == 30


def test_docker_named_pipe_requests_are_serialized_and_busy_opens_retried(monkeypatch):
    # found while validating 5B.1: the monitor thread and the controller opened the npipe concurrently -> EINVAL
    state = {"open": 0, "max_open": 0, "fail": 2, "calls": 0}
    lock = threading.Lock()

    class Pipe:
        def __init__(self):
            self.out = b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n\r\n{\"ok\": true}"

        def write(self, b):
            time.sleep(0.01)

        def read(self, n):
            out, self.out = self.out, b""
            return out

        def close(self):
            with lock:
                state["open"] -= 1

    def fake_open(path, mode, buffering=0):
        with lock:
            state["calls"] += 1
            if state["fail"]:
                state["fail"] -= 1
                raise OSError(22, "Invalid argument")
            state["open"] += 1
            state["max_open"] = max(state["max_open"], state["open"])
        return Pipe()
    monkeypatch.setattr(C, "open", fake_open, raising=False)
    api = C.DockerAPI(endpoint="npipe:////./pipe/test")
    results = []
    ts = [threading.Thread(target=lambda: results.append(api.get("/x"))) for _ in range(6)]
    for t in ts:
        t.start()
    for t in ts:
        t.join(10)
    assert results == [{"ok": True}] * 6 and state["max_open"] == 1 and state["calls"] == 8
    state["fail"] = C.PIPE_OPEN_ATTEMPTS
    with pytest.raises(OSError):
        api.get("/x")  # bounded: a pipe that never frees is still an error
