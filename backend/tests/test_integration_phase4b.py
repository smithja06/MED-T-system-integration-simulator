"""Phase 4B: operational end-to-end tests of the integrated vision -> classification -> V1 -> virtual UART ->
receiver -> receiver-authorized tactile output pipeline (real threads, real vision engine, real comms runtime, the
real native firmware host for the legacy profile). Each test checks linked provenance on actual records rather than
re-running the accepted component matrices."""
import math
import os
import time

import cv2
import numpy as np
import pytest
from fastapi.testclient import TestClient

from medt_sim.api import create_app
from medt_sim.comms import native_host
from medt_sim.comms.runtime import CommsEngine
from medt_sim.engine import Engine
from medt_sim.integration import (EXPERIMENTAL_MAPPINGS, IntegrationBusy, IntegrationConfig, IntegrationCoordinator,
                                  mapping_wire_states)

TOKEN = "t" * 32


def wait(pred, timeout=8.0, step=0.02):
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        v = pred()
        if v:
            return v
        time.sleep(step)
    raise AssertionError("condition not reached in time")


def native_or_skip():
    if native_host.find_executable()[0] is None:
        pytest.skip("native host unavailable")


@pytest.fixture
def rig():
    made = []

    def make(scene="global_translation", source=None, **cfg):
        e, c = Engine(), CommsEngine(join_timeout_s=2.0)
        ic = IntegrationCoordinator(e, c)
        made.append((ic, e, c))
        e.update_config({"source": source or {"kind": "synthetic", "synthetic": {"scene": scene}}})
        if cfg:
            ic.update_config(cfg)
        return ic, e, c

    yield make
    for ic, e, c in made:
        ic.stop()
        assert ic.session is None and e.session is None and c.session is None  # everything retired
        ic.shutdown()
        r = c.shutdown()
        assert r["released"] and r["retired"]
        e.shutdown()
    assert native_procs() == 0


def native_procs():
    if os.name != "nt":
        return 0
    import subprocess
    out = subprocess.run(["tasklist"], capture_output=True, text=True).stdout
    return out.count("medt_fw_host")


def snap(ic):
    return ic.snapshot()


# ============================================================================================ A: basic pipeline
def test_a_synthetic_pipeline_is_receiver_authorized_with_linked_provenance(rig):
    ic, e, c = rig()
    s = ic.start()
    wait(lambda: snap(ic)["counts"]["motor_applications"] >= 4)
    ic.engine.pause()  # freeze new results so the last application is stable
    time.sleep(0.3)
    sn = snap(ic)
    assert sn["state"] == "running" and sn["session"]["mapping_id"] == EXPERIMENTAL_MAPPINGS[
        "example_nine_state_off_separate"].config_id()
    cs = s.comms
    assert set(cs.valid_nibbles) == mapping_wire_states(s.mapping)  # receiver contract pinned to the mapping
    for app in sn["applications"]:
        rec = c.packet(cs.id, app["packet_seq"])
        assert rec["result"] == "accepted" and rec["applied"] is True and rec["reason_basis"] == "receiver"
        assert rec["decoded_states"] == app["states"] == rec["states"]  # what the receiver applied
        src = rec["source_frame"]
        assert src["integrated_session_id"] == s.id and src["result_seq"] == app["result_seq"]
        assert src["vision_session_id"] in s.vision_sessions and src["frame_id"] == app["frame_id"]
        assert src["mapping_id"] == s.mapping_id and src["classifier_id"] == s.clf.config_id()
        assert src["grid_mode"] == "6x4" and rec["patch_count"] == 24
        assert app["vt_motor_us"] == math.ceil(rec["vt_applied_us"])  # receiver virtual time, not sender time
        assert rec["vt_applied_us"] > rec["vt_enqueue_us"]
    # the motors hold exactly the last receiver-applied command under the pinned mapping
    last = sn["applications"][0]
    for ch, st in zip(sn["motors"]["channels"], last["states"]):
        wc = s.mapping.command_for_wire_state(st)
        assert ch["off"] == wc.off and ch["duty"] == wc.duty
    # packets and results are linked: every transmitted result was actionable
    sent = {p["result_seq"] for p in sn["comms"]["packets"]}
    assert sent and all(isinstance(x, int) for x in sent)


def test_a_recorded_video_runs_end_to_end(rig, tmp_path, monkeypatch):
    path = tmp_path / "clip.avi"
    w = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"MJPG"), 20, (320, 240))
    rng = np.random.default_rng(3)
    base = (rng.random((240, 320)) * 255).astype(np.uint8)
    for i in range(40):
        w.write(cv2.cvtColor(np.roll(base, 3 * i, axis=1), cv2.COLOR_GRAY2BGR))
    w.release()
    monkeypatch.setenv("MEDT_SIM_MEDIA_DIR", str(tmp_path))
    ic, e, c = rig(source={"kind": "video", "video": {"file": "clip.avi", "loop": True}})
    s = ic.start()
    wait(lambda: snap(ic)["counts"]["motor_applications"] >= 2)
    sn = snap(ic)
    assert sn["classification"]["provenance"]["source_kind"] == "video"
    rec = c.packet(s.comms.id, sn["applications"][0]["packet_seq"])
    assert rec["source_frame"]["source_kind"] == "video" and rec["result"] == "accepted"


# ============================================================================================ B: both profiles
def test_b_native_legacy_profile_drives_the_actual_firmware(rig):
    native_or_skip()
    ic, e, c = rig(profile="legacy16")
    s = ic.start()
    sn = wait(lambda: (lambda x: x if x["comms"]["counts"]["applied"] >= 2 and x["comms"]["output"] else None)(snap(ic)))
    assert sn["session"]["rows"] == 4 and sn["session"]["cols"] == 4 and s.motors is None
    assert sn["classification"]["grid_rows"] == 4 and [p["patch_id"] for p in sn["classification"]["patches"]] == list(range(16))
    assert all(p["row"] * 4 + p["col"] == p["patch_id"] for p in sn["classification"]["patches"])  # canonical order
    applied = [p for p in sn["comms"]["packets"] if p["result"] == "accepted" and p["vt_applied_us"] is not None]
    assert applied
    rec = c.packet(s.comms.id, applied[0]["packet_seq"])
    assert rec["patch_count"] == 16 and rec["source_frame"]["legacy_mapping_id"] == s.legacy_id
    assert rec["reason_basis"] == "firmware_observed"  # applied is a firmware observation, not host inference
    out = sn["comms"]["output"]
    assert len(out["depth"]) == 16 and sn["comms"]["output_authority"] == "current"


def test_b_experimental_profile_uses_the_canonical_6x4_grid(rig):
    ic, e, c = rig()
    s = ic.start()
    sn = wait(lambda: (lambda x: x if x["classification"] and x["classification"]["patches"] else None)(snap(ic)))
    pts = sn["classification"]["patches"]
    assert len(pts) == 24 and [p["patch_id"] for p in pts] == list(range(24))
    assert all(p["row"] * 4 + p["col"] == p["patch_id"] for p in pts)
    assert len(s.motors.channels) == 24


# ============================================================================================ C: delay
def test_c_delayed_packet_applies_only_at_receiver_time(rig):
    ic, e, c = rig(uart={"delivery_delay_us": 300_000})
    s = ic.start()
    wait(lambda: snap(ic)["counts"]["motor_applications"] >= 2)
    sn = snap(ic)
    first = sn["applications"][-1]
    rec = c.packet(s.comms.id, first["packet_seq"])
    assert rec["vt_applied_us"] >= rec["vt_enqueue_us"] + 300_000
    before = [v for t, v in sn["motors"]["trace"] if t < first["vt_motor_us"]]
    assert all(x == 0.0 for row in before for x in row)  # no motor response before the receiver applied anything


# ============================================================================================ D: drop / no command
def test_d_dropped_packets_apply_nothing_and_motors_keep_evolving(rig):
    ic, e, c = rig(uart={"drop_probability": 1.0})
    ic.start()
    sn = wait(lambda: (lambda x: x if x["comms"]["counts"]["dropped"] >= 5 else None)(snap(ic)))
    t1 = sn["motors"]["t_us"]
    time.sleep(0.3)
    sn = snap(ic)
    assert sn["counts"]["motor_applications"] == 0 and sn["comms"]["counts"]["accepted"] == 0
    assert sn["motors"]["t_us"] > t1  # virtual time advances; the motors are not frozen
    assert all(ch["off"] and ch["speed_norm"] == 0.0 for ch in sn["motors"]["channels"])  # never an implied command


def test_d_no_new_command_lets_the_configured_expiry_happen(rig):
    ic, e, c = rig(motor={"command_timeout_us": 200_000})
    ic.start()
    wait(lambda: snap(ic)["counts"]["motor_applications"] >= 2)
    ic.pause()  # no new frames -> no new results -> no new packets (nothing re-sent as fresh)
    time.sleep(0.25)  # frames finished before the pause are still classified and may be sent once
    n0 = snap(ic)["comms"]["counts"]["generated"]
    sn = wait(lambda: (lambda x: x if all(ch["expired"] for ch in x["motors"]["channels"]) else None)(snap(ic)), 5)
    assert sn["comms"]["counts"]["generated"] == n0  # nothing is re-sent while no new result exists
    assert sn["counts"]["no_new_command_ticks"] > 0
    assert all(not ch["off"] for ch in sn["motors"]["channels"])  # expired, NOT an explicit off
    assert sn["comms"]["no_command_reason"].startswith("no new classification result")


# ============================================================================================ E: corruption / truncation
@pytest.mark.parametrize("fault", [{"corrupt_probability": 1.0, "seed": 7}, {"truncate_probability": 1.0, "seed": 3}])
def test_e_corrupted_or_truncated_packets_never_drive_motors(rig, fault):
    ic, e, c = rig(uart=fault)
    s = ic.start()
    sn = wait(lambda: (lambda x: x if x["comms"]["counts"]["generated"] >= 8 else None)(snap(ic)))
    time.sleep(0.3)
    sn = snap(ic)
    applied_seqs = {a["packet_seq"] for a in sn["applications"]}
    for p in sn["comms"]["packets"]:
        if p["packet_seq"] in applied_seqs:  # only a genuine single-packet receiver acceptance may be applied
            assert p["result"] == "accepted" and p["frame_provenance"] == "single"
    bad = [p for p in sn["comms"]["packets"] if p["result"] in ("rejected", "incomplete")]
    assert bad, "the fault produced no receiver rejection / incomplete outcome"
    assert not applied_seqs & {p["packet_seq"] for p in bad}
    accepted_single = {p["packet_seq"] for p in s.comms.history if p["result"] == "accepted"
                       and p["frame_provenance"] != "mixed"}
    assert applied_seqs <= accepted_single
    for a in sn["applications"]:  # the applied states are the RECEIVED ones (never the intended ones)
        rec = c.packet(s.comms.id, a["packet_seq"])
        assert a["states"] == rec["decoded_states"]


# ============================================================================================ F: non-actionable
def test_f_non_actionable_classification_sends_nothing(rig):
    ic, e, c = rig(normalization={"motion_source": "motion_comp_px"})  # compensation disabled: motion unavailable
    ic.start()
    sn = wait(lambda: (lambda x: x if x["counts"]["not_actionable"] >= 5 and x["comms"]["counts"]["no_command"] >= 5
                       else None)(snap(ic)))
    assert sn["comms"]["counts"]["generated"] == 0 and sn["counts"]["motor_applications"] == 0
    cl = sn["classification"]
    assert cl["actionable"] is False and "unavailable" in cl["reason"] and cl["states"] is None
    assert all(p["category"] is None and p["reasons"] for p in cl["patches"])  # diagnostics preserved
    assert "not actionable" in sn["comms"]["no_command_reason"]
    assert all(ch["off"] and ch["command_t_us"] is None for ch in sn["motors"]["channels"])  # no fabricated off


# ============================================================================================ G: explicit off
def test_g_explicit_off_is_a_received_command_not_a_missing_one(rig):
    ic, e, c = rig(scene="uniform")  # no texture, no motion -> e0_m0 -> the mapping's explicit off (wire 15)
    s = ic.start()
    wait(lambda: snap(ic)["counts"]["motor_applications"] >= 2)
    sn = snap(ic)
    a = sn["applications"][0]
    assert a["states"] == [15] * 24 and c.packet(s.comms.id, a["packet_seq"])["result"] == "accepted"
    assert all(ch["off"] and ch["command_t_us"] is not None for ch in sn["motors"]["channels"])  # commanded off
    assert all(p["command"]["off"] for p in sn["classification"]["patches"])


# ============================================================================================ H: configuration
def test_h_pinned_configuration_and_restart_with_a_new_mapping(rig):
    ic, e, c = rig()
    s1 = ic.start()
    wait(lambda: snap(ic)["counts"]["motor_applications"] >= 2)
    with pytest.raises(IntegrationBusy, match="pinned"):
        ic.update_config({"strategy": "combined_weighted"})
    with pytest.raises(IntegrationBusy, match="pinned"):
        ic.update_config({"uart": {"drop_probability": 0.5}})
    ic.update_config({"normalization": {"edge": {"lo": 0.0, "hi": 0.5}}})  # live-editable
    n2 = wait(lambda: (lambda x: x if x["classification"]["provenance"]["normalization_id"] == s1.norm.config_id()
                       else None)(snap(ic)))
    assert n2["session"]["normalization_id"] == s1.norm.config_id()
    old_comms, old_mapping = s1.comms, s1.mapping_id
    ic.stop()
    ic.update_config({"strategy": "combined_weighted"})  # default mapping follows: five-level example
    s2 = ic.start()
    wait(lambda: snap(ic)["counts"]["motor_applications"] >= 2)
    sn = snap(ic)
    assert s2.comms is not old_comms and s2.mapping_id != old_mapping
    assert set(s2.comms.valid_nibbles) == mapping_wire_states(s2.mapping)
    for a in sn["applications"]:  # nothing from the old session is ever interpreted under the new mapping
        rec = c.packet(s2.comms.id, a["packet_seq"])
        assert rec is not None and rec["source_frame"]["mapping_id"] == s2.mapping_id
        assert rec["source_frame"]["integrated_session_id"] == s2.id
    assert c.packet(old_comms.id, 0) is None or c.packet(old_comms.id, 0)["source_frame"]["mapping_id"] == old_mapping


def test_h_vision_source_change_keeps_the_integrated_session(rig):
    ic, e, c = rig()
    s = ic.start()
    wait(lambda: snap(ic)["counts"]["motor_applications"] >= 1)
    v1 = s.vision_session_id
    ic.update_vision({"source": {"kind": "synthetic", "synthetic": {"scene": "uniform"}}})
    assert s.vision_session_id != v1 and s.vision_sessions == [v1, s.vision_session_id]
    sn = wait(lambda: (lambda x: x if x["applications"] and x["applications"][0]["vision_session_id"] ==
                       s.vision_session_id else None)(snap(ic)))
    assert sn["applications"][0]["states"] == [15] * 24
    with pytest.raises(IntegrationBusy, match="pins the 6x4"):
        ic.update_vision({"grid": {"mode": "4x4"}})


# ============================================================================================ I: lifecycle
def test_i_start_stop_restart_and_standalone_exclusion(rig):
    ic, e, c = rig()
    s1 = ic.start()
    wait(lambda: snap(ic)["counts"]["motor_applications"] >= 1)
    with pytest.raises(IntegrationBusy):
        ic.start()
    s2 = ic.restart()
    assert s2 is not s1 and s1.state == "stopped" and s2.state == "running"
    assert e.session.id in s2.vision_sessions and c.session is s2.comms
    ic.stop()
    assert ic.session is None and e.session is None and c.session is None
    assert snap(ic)["current"] is False  # the last session stays visible as history, never as current


def test_i_refuses_to_start_over_a_running_standalone_session(rig):
    ic, e, c = rig()
    e.start()
    with pytest.raises(IntegrationBusy, match="standalone vision"):
        ic.start()
    assert ic.session is None and e.session is not None
    e.stop()


def test_i_startup_failure_rolls_back_everything_it_acquired(rig):
    ic, e, c = rig()

    def boom(s):
        raise RuntimeError("injected failure before the comms start")
    ic._test_hooks["before_comms_start"] = boom
    with pytest.raises(RuntimeError, match="injected"):
        ic.start()
    assert ic.session is None and e.session is None and c.session is None
    assert "injected" in snap(ic)["error"]
    ic._test_hooks.clear()
    s = ic.start()  # a later start works
    assert s.state == "running"


def test_i_native_failure_is_shown_and_never_authoritative(rig):
    native_or_skip()
    ic, e, c = rig(profile="legacy16")
    s = ic.start()
    wait(lambda: snap(ic)["comms"]["output"] is not None)
    h = s.comms.host
    h.proc.kill()
    sn = wait(lambda: (lambda x: x if x["state"] == "error" else None)(snap(ic)), 6)
    assert sn["comms"]["output"] is None and sn["comms"]["output_authority"] != "current"
    assert "native" in sn["error"] or "comms session" in sn["error"]
    ic.stop()
    assert h.released and ic.session is None


# ============================================================================================ API + publication
def test_api_routes_guard_standalone_control_and_publish(tmp_path):
    e, c = Engine(), CommsEngine(join_timeout_s=2.0)
    ic = IntegrationCoordinator(e, c)
    app = create_app(e, serve_frontend=False, token=TOKEN, comms=c, integration=ic)
    hdr = {"X-MEDT-Token": TOKEN}
    try:
        with TestClient(app) as cl:
            assert cl.post("/api/integrated/start").status_code == 403  # token required
            r = cl.post("/api/integrated/start", headers=hdr)
            assert r.status_code == 200 and r.json()["state"] == "running"
            for path in ("/api/comms/start", "/api/comms/send", "/api/control/start", "/api/control/stop"):
                rr = cl.post(path, headers=hdr)
                assert rr.status_code == 409 and rr.json()["error"] == "integrated_session_active", path
            assert cl.patch("/api/comms/config", headers=hdr, json={"send_hz": 10}).status_code == 409
            r = cl.patch("/api/integrated/config", headers=hdr, json={"strategy": "edge_only"})
            assert r.status_code == 409 and r.json()["error"] == "integration_busy"
            r = cl.patch("/api/config", headers=hdr, json={"grid": {"mode": "4x4"}})  # pinned by the profile
            assert r.status_code == 409
            wait(lambda: cl.get("/api/integrated/status").json()["counts"]["motor_applications"] >= 1)
            with cl.websocket_connect("/ws/integrated", headers=hdr) as ws:
                m = ws.receive_json()
                assert m["type"] == "integrated" and m["session"]["profile"] == "experimental24"
            r = cl.post("/api/integrated/stop", headers=hdr)
            assert r.status_code == 200 and r.json()["current"] is False
            assert cl.post("/api/comms/start", headers=hdr).status_code == 200  # standalone available again
            assert cl.post("/api/comms/stop", headers=hdr).status_code == 200
    finally:
        ic.shutdown()
        c.shutdown()
        e.shutdown()


def test_config_validation_rejects_unknown_mappings():
    with pytest.raises(ValueError):
        IntegrationConfig(experimental_mapping="nope")
    assert IntegrationConfig(strategy="edge_only").exp_mapping().name == "example_edge_three_level"
