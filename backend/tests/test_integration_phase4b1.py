"""Phase 4B.1: integrated ownership closure.

1. Overlapping authenticated API requests: a standalone vision/comms configuration request that has passed its
   ownership check can no longer complete after integrated Start acquires the engines (operation gate). Schedules are
   driven by deterministic barriers (coordinator test hooks), never by sleeps.
2. Final motor admission: receiver-applied events without this integrated session's classification provenance never
   drive the motors, even with valid wire states.
3. Failed integrated Start retains (and retries) the provisional comms session left in start_failed.
4. TD-15: receiver-event history loss is visible as an incomplete trajectory; nothing is fabricated.
"""
import threading
import time

import pytest
from fastapi.testclient import TestClient

from medt_sim.api import create_app
from medt_sim.comms import native_host
from medt_sim.comms import runtime as comms_runtime
from medt_sim.comms.runtime import CommsEngine
from medt_sim.engine import Engine
from medt_sim.integration import ClassifierStateSource, IntegratedSessionActive, IntegrationCoordinator

TOKEN = "g" * 32
HDR = {"X-MEDT-Token": TOKEN}


def wait(pred, timeout=8.0):
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        v = pred()
        if v:
            return v
        time.sleep(0.02)
    raise AssertionError("condition not reached in time")


@pytest.fixture
def rig():
    made = []

    def make(**ckw):
        e, c = Engine(), CommsEngine(**({"join_timeout_s": 2.0} | ckw))
        ic = IntegrationCoordinator(e, c)
        e.update_config({"source": {"kind": "synthetic", "synthetic": {"scene": "global_translation"}}})
        app = create_app(e, serve_frontend=False, token=TOKEN, comms=c, integration=ic)
        made.append((e, c, ic))
        return e, c, ic, app

    yield make
    for e, c, ic in made:
        ic._test_hooks.clear()
        c._test_hooks.clear()
        ic.stop()
        assert ic.session is None and e.session is None and c.session is None
        ic.shutdown()
        r = c.shutdown()
        assert r["released"] and r["retired"]
        e.shutdown()


class Barrier:
    """Holds the standalone operation inside the gate (after its ownership check) until released, and records when
    integrated Start has reached the gate."""

    def __init__(self, ic, target):
        self.reached, self.release, self.start_waiting = threading.Event(), threading.Event(), threading.Event()
        ic._test_hooks["standalone_after_check"] = self._after_check
        ic._test_hooks["before_gate"] = lambda op: op == "integrated_start" and self.start_waiting.set()
        self.target = target

    def _after_check(self, fn):
        if fn == self.target and not self.reached.is_set():
            self.reached.set()
            assert self.release.wait(15)


def overlapped(cl, ic, standalone_call, barrier):
    """The reviewed schedule: standalone request passes its check and is held; integrated Start is issued and
    reaches the gate; only then is the standalone request released."""
    out = {}
    ta = threading.Thread(target=lambda: out.update(a=standalone_call()))
    ta.start()
    assert barrier.reached.wait(10)
    tb = threading.Thread(target=lambda: out.update(b=cl.post("/api/integrated/start", headers=HDR)))
    tb.start()
    assert barrier.start_waiting.wait(10)
    assert ic.session is None  # Start cannot acquire ownership while the standalone operation holds the gate
    barrier.release.set()
    ta.join(15)
    tb.join(30)
    assert not ta.is_alive() and not tb.is_alive()
    return out["a"], out["b"]


# ============================================================================================ 1. API ownership
def test_overlapping_vision_config_cannot_change_the_integrated_grid(rig):
    e, c, ic, app = rig()
    with TestClient(app) as cl:
        b = Barrier(ic, e.update_config)
        ra, rb = overlapped(cl, ic, lambda: cl.patch("/api/config", headers=HDR, json={"grid": {"mode": "4x4"}}), b)
        assert ra.status_code == 200  # completed entirely BEFORE integrated ownership was acquired
        assert rb.status_code == 200 and ic.session is not None
        assert e.config.grid.mode == "6x4"  # Start configured its own pinned grid afterwards
        wait(lambda: ic.session.counts["motor_applications"] >= 3)
        st = cl.get("/api/integrated/status").json()
        assert st["comms"]["counts"]["rejected"] == 0
        # after ownership: refused (incompatible grid) rather than applied
        r = cl.patch("/api/config", headers=HDR, json={"grid": {"mode": "4x4"}})
        assert r.status_code == 409 and e.config.grid.mode == "6x4"


def test_overlapping_comms_config_cannot_replace_the_classifier_source(rig):
    e, c, ic, app = rig()
    with TestClient(app) as cl:
        b = Barrier(ic, c.update_config)
        ra, rb = overlapped(cl, ic, lambda: cl.patch("/api/comms/config", headers=HDR,
                                                     json={"pattern": "fill", "state": 8}), b)
        assert ra.status_code == 200 and rb.status_code == 200
        wait(lambda: ic.session.counts["motor_applications"] >= 4)
        assert isinstance(c.session.source, ClassifierStateSource)
        for rec in list(c.session.history):
            assert rec["source_frame"]["integrated_session_id"] == ic.session.id
        assert all(a["result_seq"] is not None for a in ic.session.applications)
        r = cl.patch("/api/comms/config", headers=HDR, json={"pattern": "fill", "state": 8})
        assert r.status_code == 409 and r.json()["error"] == "integrated_session_active"
        assert isinstance(c.session.source, ClassifierStateSource)


@pytest.mark.parametrize("route", ["/api/control/start", "/api/comms/start", "/api/comms/send"])
def test_overlapping_standalone_control_completes_first_or_is_refused(rig, route):
    e, c, ic, app = rig()
    target = {"/api/control/start": e.start, "/api/comms/start": c.start, "/api/comms/send": c.send_once}[route]
    with TestClient(app) as cl:
        if route == "/api/comms/send":
            cl.post("/api/comms/start", headers=HDR)
        b = Barrier(ic, target)
        ra, rb = overlapped(cl, ic, lambda: cl.post(route, headers=HDR), b)
        assert ra.status_code == 200
        # the standalone session now exists, so integrated Start is refused instead of adopting or overtaking it
        assert rb.status_code == 409 and ic.session is None
        for r in ("/api/control/stop", "/api/comms/stop"):
            assert cl.post(r, headers=HDR).status_code == 200
        assert cl.post("/api/integrated/start", headers=HDR).status_code == 200


def test_standalone_refusal_is_decided_under_the_gate(rig):
    e, c, ic, app = rig()
    ic.start()
    with pytest.raises(IntegratedSessionActive):
        ic.standalone(c.update_config, {"state": 8})
    assert isinstance(c.session.source, ClassifierStateSource)


def test_live_normalization_and_supported_vision_changes_still_work(rig):
    e, c, ic, app = rig()
    with TestClient(app) as cl:
        assert cl.post("/api/integrated/start", headers=HDR).status_code == 200
        s = ic.session
        r = cl.patch("/api/integrated/config", headers=HDR, json={"normalization": {"edge": {"lo": 0.0, "hi": 0.4}}})
        assert r.status_code == 200 and s.norm.edge.hi == 0.4
        v1 = s.vision_session_id
        r = cl.patch("/api/config", headers=HDR, json={"source": {"kind": "synthetic", "synthetic": {"scene": "uniform"}}})
        assert r.status_code == 200 and s.vision_session_id != v1 and v1 in s.vision_sessions
        r = cl.patch("/api/config", headers=HDR, json={"grid": {"mode": "6x4"}})  # same grid: compatible
        assert r.status_code == 200
        wait(lambda: s.applications and s.applications[-1]["vision_session_id"] == s.vision_session_id)
        r = cl.post("/api/integrated/restart", headers=HDR)
        assert r.status_code == 200 and ic.session is not s and ic.session.state == "running"
        assert cl.post("/api/integrated/stop", headers=HDR).status_code == 200


def test_standalone_configuration_works_without_integrated_ownership(rig):
    e, c, ic, app = rig()
    with TestClient(app) as cl:
        assert cl.patch("/api/config", headers=HDR, json={"grid": {"mode": "4x4"}}).status_code == 200
        assert e.config.grid.mode == "4x4"
        assert cl.patch("/api/comms/config", headers=HDR, json={"pattern": "fill", "state": 8}).status_code == 200
        assert cl.post("/api/comms/start", headers=HDR).status_code == 200
        assert cl.post("/api/comms/send", headers=HDR).status_code == 200
        assert cl.post("/api/comms/stop", headers=HDR).status_code == 200
        assert cl.post("/api/control/start", headers=HDR).status_code == 200
        assert cl.post("/api/control/stop", headers=HDR).status_code == 200


# ============================================================================================ 2. motor admission
def test_unprovenanced_receiver_applied_packets_never_drive_motors(rig):
    """In-process bypass of the API (not a supported workflow, TD-16): a standalone fill source is swapped into the
    running integrated comms session. The receiver accepts and applies its wire-state-8 packets, but the final
    admission refuses them: they carry no integrated classification provenance."""
    e, c, ic, app = rig()
    ic.update_config({"motor": {"command_timeout_us": None}})
    s = ic.start()
    wait(lambda: s.counts["motor_applications"] >= 2)
    n_apps = s.counts["motor_applications"]
    with s.lock:
        last_states = list(s.applications[-1]["states"])
    e.pause()  # no new classification results either
    c.update_config({"pattern": "fill", "state": 8})  # direct engine call: replaces the source
    wait(lambda: s.counts["applications_skipped"] >= 3)
    with s.lock:
        skipped = list(s.skipped)
    assert all("no integrated classification provenance" in x["reason"] for x in skipped)
    assert all(x["states"] == [8] * 24 for x in skipped)  # the receiver really applied them
    assert s.counts["motor_applications"] <= n_apps + 1  # at most one in-flight classified packet
    mapping = s.mapping
    with s.lock:
        for ch, st in zip(s.motors.channels, s.applications[-1]["states"]):
            wc = mapping.command_for_wire_state(st)
            assert ch.off == wc.off and ch.duty == wc.duty  # still the last CLASSIFIED command
        assert 8 not in s.applications[-1]["states"] or last_states == s.applications[-1]["states"]


def test_admission_requires_session_mapping_and_classification_provenance(rig):
    e, c, ic, app = rig()
    s = ic.start()
    wait(lambda: s.counts["motor_applications"] >= 1)
    with s.lock:
        good = dict(s.applications[-1])
    rec = c.packet(s.comms.id, good["packet_seq"])
    base = {"index": 10_000, "packet_seq": 999, "wire_frame_id": 999, "vt_applied_us": 1e12, "states": [8] * 24,
            "basis": "receiver", "frame_provenance": "single"}
    src = rec["source_frame"]
    cases = {
        "no integrated classification provenance": None,
        "no integrated classification provenance for this session": {**src, "integrated_session_id": "other"},
        "does not name a classification result": {**src, "result_seq": None},
        "different classifier": {**src, "classifier_id": "x"},
        "different mapping": {**src, "mapping_id": "x"},
        "not a receiver observation": src,
        "mixed-packet": src,
    }
    for want, sf in cases.items():
        ev = {**base, "source_frame": sf}
        if want == "not a receiver observation":
            ev["basis"] = "host_inferred"
        if want == "mixed-packet":
            ev["frame_provenance"] = "mixed"
        n = s.counts["applications_skipped"]
        ic._apply_one(s, ev)
        assert s.counts["applications_skipped"] == n + 1
        assert want in s.skipped[-1]["reason"], (want, s.skipped[-1]["reason"])


# ============================================================================================ 3. failed start
def test_failed_start_retains_and_retries_the_provisional_comms_session(rig):
    if native_host.find_executable()[0] is None:
        pytest.skip("native host unavailable")
    e, c, ic, app = rig(join_timeout_s=1.0, close_grace_s=0.3)
    hold, hosts = threading.Event(), []

    def before_promotion(cs):  # real native EOF before promotion, with the stdout reader held in its exit path
        h = cs.host
        hosts.append(h)
        h.test_hooks["reader_before_exit"] = lambda stream: stream == "stdout" and hold.wait(30)
        h.proc.kill()
        h.proc.wait(5)
        wait(lambda: h.readers["stdout"].body_done and h.failed is not None, 3)
    c._test_hooks["comms_before_promotion"] = before_promotion
    try:
        with TestClient(app) as cl:
            assert cl.patch("/api/integrated/config", headers=HDR, json={"profile": "legacy16"}).status_code == 200
            r = cl.post("/api/integrated/start", headers=HDR)
            assert r.status_code == 500 and r.json()["error"] == "start_rollback_incomplete"
            c._test_hooks.clear()
            cs, h = c.session, hosts[0]
            assert cs is not None and cs.state == "start_failed" and not h.released
            assert ic.session is not None and ic.session.comms is cs and ic.session.state == "start_failed"
            st = cl.get("/api/integrated/status").json()
            assert st["current"] and st["state"] == "start_failed"
            r = cl.post("/api/integrated/stop", headers=HDR)  # reader still held: incomplete, still owned
            assert r.status_code == 500 and r.json()["error"] == "stop_incomplete"
            assert ic.session is not None and c.session is cs and h.readers["stdout"].alive
            assert cl.post("/api/integrated/start", headers=HDR).status_code == 409
            assert cl.post("/api/comms/stop", headers=HDR).json()["error"] == "integrated_session_active"
            hold.set()
            r = cl.post("/api/integrated/stop", headers=HDR)  # retried by the integrated session itself
            assert r.status_code == 200 and ic.session is None and c.session is None and e.session is None
            assert h.released and not h.alive and not any(rec.alive for rec in h.readers.values())
            assert h.proc.stdin.closed and h.proc.stdout.closed and h.proc.stderr.closed
            r = cl.post("/api/integrated/start", headers=HDR)
            assert r.status_code == 200 and r.json()["state"] == "running"
            assert cl.post("/api/integrated/stop", headers=HDR).status_code == 200
    finally:
        hold.set()


def test_normal_startup_and_shutdown_regression(rig):
    e, c, ic, app = rig()
    with TestClient(app) as cl:
        for _ in range(2):
            assert cl.post("/api/integrated/start", headers=HDR).json()["state"] == "running"
            wait(lambda: ic.session.counts["motor_applications"] >= 1)
            assert cl.post("/api/integrated/stop", headers=HDR).status_code == 200
            assert ic.session is None and e.session is None and c.session is None


# ============================================================================================ 4. TD-15
def test_receiver_event_loss_marks_the_trajectory_incomplete(rig, monkeypatch):
    monkeypatch.setattr(comms_runtime, "RX_APPLIED_LOG", 2)
    e, c, ic, app = rig()
    held = threading.Event()
    held.set()
    orig = ic._apply_receiver_events
    monkeypatch.setattr(ic, "_apply_receiver_events", lambda s: None if held.is_set() else orig(s))
    s = ic.start()
    wait(lambda: s.comms.rx_applied_total >= 8)
    held.clear()
    wait(lambda: s.counts["rx_events_lost"] > 0 and s.counts["motor_applications"] >= 1)
    sn = ic.snapshot()
    assert sn["trajectory"]["complete"] is False and sn["trajectory"]["lost_events"] >= 5
    assert "incomplete" in sn["trajectory"]["note"]
    total = s.comms.rx_applied_total
    # every application is a retained, genuinely receiver-applied event: nothing fabricated for the lost ones
    for a in s.applications:
        rec = c.packet(s.comms.id, a["packet_seq"])
        assert rec["result"] == "accepted" and rec["decoded_states"] == a["states"]
    assert s.counts["motor_applications"] + s.counts["rx_events_lost"] + s.counts["applications_skipped"] <= total
