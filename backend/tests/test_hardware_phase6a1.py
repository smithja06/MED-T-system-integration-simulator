"""Phase 6A.1 operational remediation: (A) one physical-output admission policy for every entry point, (B) atomic
hardware activation under the coordinator's operation gate, (C) the saved hardware configuration is authoritative for
experiments, (D) the PCA9685 effective-output timeline drives the ERM model, (E) the deployment outcome separates
compute, transport and overall.

A physical serial endpoint is stood in for by a recording sink classified ``physical`` (on POSIX the pseudo-terminal
tests use a real tty). None of these are physical hardware tests."""
import json
import math
import os
import socket
import sys
import threading
import time

import cv2
import pytest
from fastapi.testclient import TestClient

from medt_sim import cvthreads
from medt_sim.api import create_app
from medt_sim.comms import v1
from medt_sim.hardware import bridge, deploy, manager as Mg, pca9685 as X, profiles as H, transport as T
from medt_sim.hardware.manager import HardwareBusy
from medt_sim.hardware.output import PcaOutputStage
from medt_sim.perf import container as C
from medt_sim.perf.experiments import ExperimentSpec, compare
from medt_sim.tactile.erm import ErmArray, ErmChannel, ErmParams

TOKEN = "k" * 32
HDR = {"X-MEDT-Token": TOKEN}
NOEXP = ErmParams(command_timeout_us=None)


def frames(n: int, patches: int = 24) -> list[bytes]:
    return [v1.build_packet(i, [v1.LEGACY_VALID_STATES[i % 9]] * patches) for i in range(n)]


class PhysSink(T.Sink):
    """Records every byte; classified as a PHYSICAL serial endpoint (policy stand-in for a real port)."""
    kind = "serial"
    physical = True

    def __init__(self, name: str = "PHYS"):
        self.key = f"serial:{name}"
        self.data = bytearray()

    def write(self, data: bytes) -> int:
        self.data += data
        return len(data)


def phys_factory(monkeypatch, module):
    sink = PhysSink()
    monkeypatch.setattr(module, "parse_target", lambda *a, **k: sink)
    return sink


# ================================================================================================ A. admission policy
@pytest.mark.parametrize("ack", [False, "false", "true", "True", 1, 0, None, [True], {"v": True}])
def test_motor_capable_physical_arm_accepts_only_the_boolean_true(ack):
    sink = PhysSink()
    tr = T.PacketTransport(sink, 24, owner="t")
    tr.connect()
    try:
        with pytest.raises(T.ArmRefused):
            tr.arm(ack)
        for f in frames(3):
            tr.offer(f)
        tr.flush(1.0)
        assert tr.status()["state"] == "connected" and tr.status()["armed_utc"] is None
    finally:
        st = tr.disconnect()
    assert bytes(sink.data) == b"" and st["counts"]["written_packets"] == 0
    assert st["counts"]["refused_not_armed"] == 3


def test_motor_capable_physical_arm_with_true_writes_the_exact_v1_bytes():
    sink = PhysSink()
    tr = T.PacketTransport(sink, 24, owner="t", output_profile="dual_pca9685")
    tr.connect()
    rec = tr.arm(True)
    assert rec["output_class"] == "motor_capable" and rec["acknowledgement_required"] is True
    assert rec["output_shutdown_acknowledged_by_user"] is True and "not an independent" in rec["note"]
    fs = frames(4)
    for f in fs:
        tr.offer(f)
    tr.flush(2.0)
    st = tr.disconnect()
    assert bytes(sink.data) == b"".join(fs) and st["counts"]["written_packets"] == 4
    assert st["arm_admission"]["output_class"] == "motor_capable"


def test_connect_never_transmits():
    sink = PhysSink()
    tr = T.PacketTransport(sink, 16, owner="t")
    tr.connect()
    for f in frames(2, 16):
        tr.offer(f)
    tr.flush(1.0)
    st = tr.disconnect()
    assert bytes(sink.data) == b"" and st["counts"]["refused_not_armed"] == 2


def test_led_output_arms_without_acknowledgement_but_still_rejects_non_boolean_values():
    rec = T.arm_admission(PhysSink(), 16, "legacy_led", None)
    assert rec["output_class"] == "led" and rec["acknowledgement_required"] is False
    assert T.arm_admission(PhysSink(), 16, None, False)["output_class"] == "led"  # profile-only legacy16
    with pytest.raises(T.ArmRefused, match="only the boolean true"):
        T.arm_admission(PhysSink(), 16, "legacy_led", "true")
    sink = PhysSink()
    tr = T.PacketTransport(sink, 16, owner="t", output_profile="legacy_led")
    tr.connect()
    tr.arm()
    fs = frames(2, 16)
    for f in fs:
        tr.offer(f)
    tr.flush(1.0)
    tr.disconnect()
    assert bytes(sink.data) == b"".join(fs)


@pytest.mark.parametrize("expected, profile", [(None, None), (20, None), (16, "direct_erm"), (24, "legacy_led"),
                                               (24, "mystery_output")])
def test_unknown_output_capability_fails_closed_on_a_physical_endpoint(expected, profile):
    with pytest.raises(T.ArmRefused, match="cannot be determined"):
        T.arm_admission(PhysSink(), expected, profile, True)  # even with the acknowledgement


def test_non_physical_endpoints_record_the_policy_without_requiring_the_acknowledgement():
    rec = T.arm_admission(T.SerialSink("loop://"), 24, None, None)
    assert rec["physical_endpoint"] is False and rec["acknowledgement_required"] is False
    with pytest.raises(T.ArmRefused):  # invalid values are rejected everywhere
        T.arm_admission(T.SerialSink("loop://"), 24, None, 1)


def test_send_test_cli_needs_the_explicit_acknowledgement_for_motor_frames(monkeypatch, capsys):
    sink = phys_factory(monkeypatch, T)
    base = ["send-test", "--target", "serial:PHYS", "--profile", "experimental24", "--count", "3",
            "--interval-s", "0", "--arm"]
    assert T.main(base) == 3
    assert "refused" in json.loads(capsys.readouterr().out) and bytes(sink.data) == b""
    assert T.main(base + [T.SHUTDOWN_ACK_FLAG]) == 0
    assert bytes(sink.data) == b"".join(T.test_frames("experimental24", 3))
    capsys.readouterr()
    sink.data.clear()
    assert T.main(["send-test", "--target", "serial:PHYS", "--profile", "legacy16", "--count", "2",
                   "--interval-s", "0", "--arm"]) == 0  # LED (16-patch legacy): no acknowledgement needed
    assert bytes(sink.data) == b"".join(T.test_frames("legacy16", 2))


def test_profile_only_deploy_applies_the_policy(monkeypatch, tmp_path):
    sink = phys_factory(monkeypatch, deploy)
    with pytest.raises(SystemExit):  # 24-patch profile-only: motor-capable, --arm alone is not enough
        deploy.main(["--target", "serial:PHYS", "--profile", "experimental24", "--duration-s", "0.5", "--arm"])
    assert bytes(sink.data) == b""
    out = tmp_path / "d.json"
    assert deploy.main(["--target", "serial:PHYS", "--profile", "experimental24", "--duration-s", "1", "--arm",
                        T.SHUTDOWN_ACK_FLAG, "--out", str(out)]) == 0
    r = json.loads(out.read_text())
    fs = [f for f in bytes(sink.data).split(b"\x00") if f]
    assert fs and all(T.patch_count(f + b"\x00") == 24 for f in fs)  # verbatim 24-patch V1 frames
    assert r["transport"]["counts"]["bytes_written"] == len(sink.data)
    assert r["arm_admission"]["output_class"] == "motor_capable" and r["status"] == "completed"


def test_deploy_from_a_saved_configuration_resolves_the_output_first(monkeypatch, tmp_path):
    sink = phys_factory(monkeypatch, deploy)
    hw = tmp_path / "hw.json"
    hw.write_text(H.HardwareConfig(receiver_mode="physical_esp32", receiver_firmware="user_test_firmware_24",
                                   output="direct_erm", serial={"port": "PHYS"}).model_dump_json())
    with pytest.raises(SystemExit):
        deploy.main(["--hardware-config", str(hw), "--target", "serial:PHYS", "--arm", "--duration-s", "0.5"])
    assert bytes(sink.data) == b""
    led = tmp_path / "led.json"
    led.write_text(H.HardwareConfig(receiver_mode="physical_esp32", output="legacy_led",
                                    serial={"port": "PHYS"}).model_dump_json())
    out = tmp_path / "d.json"
    assert deploy.main(["--hardware-config", str(led), "--target", "serial:PHYS", "--arm", "--duration-s", "1",
                        "--out", str(out)]) == 0
    assert json.loads(out.read_text())["arm_admission"]["output_class"] == "led" and len(sink.data) > 0


def _feeder(payload: bytes):
    srv = socket.create_server(("127.0.0.1", 0))

    def run():
        try:
            c, _ = srv.accept()
            c.sendall(payload)
            time.sleep(0.3)
            c.close()
        except OSError:
            pass
    threading.Thread(target=run, daemon=True).start()
    return srv, srv.getsockname()[1]


class BridgeArgs:
    baud, profile, arm, duration_s, listen, replay, replay_hz, shutdown_ok = 115200, "experimental24", True, 2, \
        None, None, 0, False

    def __init__(self, **kw):
        self.serial = "PHYS"
        self.connect = None
        self.__dict__.update(kw)


@pytest.mark.parametrize("ack", [False, True])
def test_serial_bridge_applies_the_policy_to_forwarded_frames(monkeypatch, ack):
    sink = phys_factory(monkeypatch, bridge)
    fs = frames(4)
    srv, port = _feeder(b"".join(fs))
    try:
        r = bridge.run_serial(BridgeArgs(connect=f"127.0.0.1:{port}", shutdown_ok=ack), threading.Event())
    finally:
        srv.close()
    if ack:
        assert "refused" not in r and bytes(sink.data) == b"".join(fs)
        assert r["transport"]["counts"]["written_packets"] == 4
    else:
        assert "refused" in r and bytes(sink.data) == b"" and r["transport"]["counts"]["written_packets"] == 0


def test_serial_bridge_replay_uses_the_same_policy(monkeypatch, tmp_path, capsys):
    sink = phys_factory(monkeypatch, bridge)
    cap = tmp_path / "cap.v1"
    fs = frames(5)
    cap.write_bytes(b"".join(fs))
    argv = ["serial", "--replay", str(cap), "--serial", "PHYS", "--profile", "experimental24", "--arm",
            "--replay-hz", "0"]
    assert bridge.main(argv) == 3 and bytes(sink.data) == b""
    assert bridge.main(argv + [T.SHUTDOWN_ACK_FLAG]) == 0
    assert bytes(sink.data) == b"".join(fs)
    out = capsys.readouterr().out
    assert "replay (NOT live integration)" in out


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.delenv("MEDT_SIM_CONTAINER", raising=False)
    a = create_app(serve_frontend=False, token=TOKEN, results_dir=tmp_path / "exp", constrained_dir=tmp_path / "con",
                   hardware_dir=tmp_path / "hw")
    with TestClient(a) as client:
        client.patch("/api/config", json={"source": {"kind": "synthetic"}}, headers=HDR)
        yield client, a
        a.state.integration._test_hooks.clear()
        a.state.hardware._test_hooks.clear()
    cv2.setNumThreads(a.state.hardware.auto_threads)


@pytest.mark.parametrize("body, code", [({"output_shutdown_verified": False}, 409),
                                        ({"output_shutdown_verified": "false"}, 422),
                                        ({"output_shutdown_verified": "true"}, 422),
                                        ({"output_shutdown_verified": 1}, 422),
                                        ({"output_shutdown_verified": None}, 409),
                                        ({}, 409),
                                        ({"output_shutdown_verified": True}, 200)])
def test_api_arm_policy_and_bytes(app, monkeypatch, body, code):
    client, a = app
    sink = phys_factory(monkeypatch, Mg)
    cfg = H.HardwareConfig(receiver_mode="physical_esp32", receiver_firmware="user_test_firmware_24",
                           output="direct_erm", serial={"port": "PHYS"}).model_dump(mode="json")
    assert client.put("/api/hardware/active", json=cfg, headers=HDR).status_code == 200
    assert client.post("/api/hardware/transport/connect", json={}, headers=HDR).status_code == 200
    assert bytes(sink.data) == b""  # connecting never transmits
    r = client.post("/api/hardware/transport/arm", json=body, headers=HDR)
    assert r.status_code == code, r.text
    assert client.patch("/api/comms/config", json={"profile": "experimental24"}, headers=HDR).status_code == 200
    assert client.post("/api/comms/start", headers=HDR).status_code == 200
    rec = client.post("/api/comms/send", headers=HDR).json()
    a.state.hardware.transport.flush(2.0)
    if code == 200:
        assert r.json()["arm"]["output_shutdown_acknowledged_by_user"] is True
        assert bytes(sink.data) == bytes.fromhex(rec["wire_hex"])
    else:
        assert bytes(sink.data) == b""
    client.post("/api/comms/stop", headers=HDR)
    client.post("/api/hardware/transport/disconnect", json={}, headers=HDR)


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX pseudo-terminal")
def test_pseudo_terminal_is_physical_and_gets_zero_bytes_without_the_acknowledgement(tmp_path):
    import pty
    import select
    import tty
    m, s = pty.openpty()
    tty.setraw(m)
    tty.setraw(s)
    path = os.ttyname(s)

    def drain():
        data, end = b"", time.monotonic() + 0.5
        while time.monotonic() < end:
            if select.select([m], [], [], 0.05)[0]:
                data += os.read(m, 4096)
        return data
    try:
        base = ["send-test", "--target", f"serial:{path}", "--profile", "experimental24", "--count", "2",
                "--interval-s", "0", "--arm"]
        assert T.main(base) == 3 and drain() == b""
        assert T.main(base + [T.SHUTDOWN_ACK_FLAG]) == 0
        assert drain() == b"".join(T.test_frames("experimental24", 2))
        with pytest.raises(SystemExit):
            deploy.main(["--target", f"serial:{path}", "--profile", "experimental24", "--duration-s", "0.5", "--arm"])
        assert drain() == b""
    finally:
        os.close(m)
        os.close(s)


# ================================================================================================ B. activation
def _cfg(threads, output="direct_erm", module="cm4", ram=1024):
    return H.preset(module, ram, resources={"cv_threads": threads}, output=output).model_dump(mode="json")


def _cfgv(ic):
    """Integration configuration CONTENT (the revision counter is monotonic: a rollback is a new revision)."""
    return ic.config.model_dump(exclude={"revision"})


NEEDS_COUNT_CONTROL = pytest.mark.skipif(
    cvthreads.parallel_framework() == "GCD",
    reason="needs two explicit OpenCV thread counts; the GCD backend (macOS) applies only 1 or automatic (covered by test_cvthreads.py GCD emulation)")


def _other_threads():
    cur = cv2.getNumThreads()
    return (1, 2) if cur not in (1, 2) else (3, 4)


def test_activation_is_atomic_against_a_racing_integrated_start(app):
    _, a = app
    hw, ic = a.state.hardware, a.state.integration
    n1, _ = _other_threads()
    inside, release, reached = threading.Event(), threading.Event(), threading.Event()
    hw._test_hooks["after_integration_config"] = lambda: (inside.set(), release.wait(10))
    ic._test_hooks["before_gate"] = lambda op: reached.set() if op == "integrated_start" else None
    res = {}
    t1 = threading.Thread(target=lambda: res.__setitem__("act", hw.activate(_cfg(n1, "dual_pca9685"))))
    t1.start()
    assert inside.wait(10)  # activation is between the integration update and the thread change, gate held
    t2 = threading.Thread(target=lambda: res.__setitem__("start", ic.start()))
    t2.start()
    assert reached.wait(10)
    t2.join(0.3)
    assert t2.is_alive() and ic._session is None  # Start waits at the operation gate
    release.set()
    t1.join(10)
    t2.join(30)
    try:
        assert res["act"]["active"]["output"] == "dual_pca9685"
        s = res["start"]
        assert s.cfg.output == "dual_pca9685" and cv2.getNumThreads() == n1  # ran with the published config
        assert hw.applied["cv_threads_applied"] == n1
    finally:
        ic.stop()


@NEEDS_COUNT_CONTROL
def test_concurrent_activations_are_serialised(app):
    _, a = app
    hw, ic = a.state.hardware, a.state.integration
    n1, n2 = _other_threads()
    inside, release = threading.Event(), threading.Event()
    seen = []
    first = [True]

    def hook():
        if first[0]:
            first[0] = False
            inside.set()
            release.wait(10)
    hw._test_hooks["after_integration_config"] = hook
    ic._test_hooks["before_gate"] = lambda op: seen.append(op) if op == "hardware_activate" else None
    c1, c2 = _cfg(n1, "direct_erm"), _cfg(n2, "dual_pca9685", "cm5", 2048)
    res = {}
    t1 = threading.Thread(target=lambda: res.__setitem__("a1", hw.activate(c1)))
    t1.start()
    assert inside.wait(10)
    t2 = threading.Thread(target=lambda: res.__setitem__("a2", hw.activate(c2)))
    t2.start()
    for _ in range(200):
        if len(seen) == 2:
            break
        time.sleep(0.01)
    t2.join(0.3)
    assert len(seen) == 2 and t2.is_alive() and "a2" not in res  # the second waits for the first
    release.set()
    t1.join(10)
    t2.join(30)
    assert "a1" in res and "a2" in res
    assert hw.active.config_id() == H.HardwareConfig.model_validate(c2).config_id()
    assert ic.config.output == "dual_pca9685" and cv2.getNumThreads() == n2 == hw.applied["cv_threads_applied"]


def test_activation_is_refused_during_an_integrated_session(app):
    client, a = app
    hw, ic = a.state.hardware, a.state.integration
    n1, _ = _other_threads()
    ic.start()
    try:
        before = (ic.config, cv2.getNumThreads(), hw.active.config_id())
        with pytest.raises(HardwareBusy, match="idle boundary"):
            hw.activate(_cfg(n1, "dual_pca9685"))
        assert client.put("/api/hardware/active", json=_cfg(n1), headers=HDR).status_code == 409
        assert (ic.config, cv2.getNumThreads(), hw.active.config_id()) == before
    finally:
        ic.stop()


def test_activation_is_refused_during_experiment_or_standalone_ownership(app):
    client, a = app
    hw, ic = a.state.hardware, a.state.integration
    n1, _ = _other_threads()
    before = (ic.config, cv2.getNumThreads())
    ic.acquire_experiment("exp-test")
    try:
        with pytest.raises(HardwareBusy, match="experiment"):
            hw.activate(_cfg(n1))
    finally:
        ic.release_experiment("exp-test")
    assert client.post("/api/control/start", headers=HDR).status_code == 200
    try:
        with pytest.raises(HardwareBusy, match="vision session"):
            hw.activate(_cfg(n1))
    finally:
        client.post("/api/control/stop", headers=HDR)
    assert (ic.config, cv2.getNumThreads()) == before
    hw.activate(_cfg(n1))  # idle: succeeds
    assert cv2.getNumThreads() == n1


@NEEDS_COUNT_CONTROL
def test_failed_activation_keeps_the_previous_configuration_and_recovers(app):
    _, a = app
    hw, ic = a.state.hardware, a.state.integration
    n1, n2 = _other_threads()
    hw.activate(_cfg(n1, "direct_erm"))
    before = (_cfgv(ic), cv2.getNumThreads(), hw.active.config_id(), hw.activated_utc, dict(hw.applied))

    def boom():
        raise RuntimeError("injected failure after the integration update")
    hw._test_hooks["after_integration_config"] = boom
    with pytest.raises(RuntimeError, match="injected"):
        hw.activate(_cfg(n2, "dual_pca9685"))
    assert (_cfgv(ic), cv2.getNumThreads(), hw.active.config_id(), hw.activated_utc, dict(hw.applied)) == before
    hw._test_hooks.clear()
    hw.activate(_cfg(n2, "dual_pca9685"))
    assert ic.config.output == "dual_pca9685" and cv2.getNumThreads() == n2


def test_requested_actual_thread_mismatch_is_never_reported_as_success(app, monkeypatch):
    _, a = app
    hw, ic = a.state.hardware, a.state.integration
    n1, _ = _other_threads()
    real = cv2

    class Ignoring:  # an OpenCV build that ignores setNumThreads
        def __getattr__(self, k):
            return getattr(real, k)

        def setNumThreads(self, n):
            pass
    before = (_cfgv(ic), real.getNumThreads(), hw.active.config_id())
    monkeypatch.setattr(Mg, "cv2", Ignoring())
    with pytest.raises(HardwareBusy, match="cv_threads"):
        hw.activate(_cfg(n1, "dual_pca9685"))
    assert (_cfgv(ic), real.getNumThreads(), hw.active.config_id()) == before


# ================================================================================================ C. experiments
def test_experiment_resolution_without_an_activated_configuration_follows_the_specification(app):
    _, a = app
    runner = a.state.experiments
    sp, res = runner.resolve_hardware(ExperimentSpec(profile="legacy16"))
    assert sp.profile == "legacy16" and sp.output is None and res["derived"].output == "legacy_led"
    sp, res = runner.resolve_hardware(ExperimentSpec())
    assert sp.profile == "experimental24" and sp.output == "direct_erm" and res["derived"].output == "direct_erm"


@pytest.mark.parametrize("output, profile, stage", [("legacy_led", "legacy16", None),
                                                    ("direct_erm", "experimental24", "direct_erm"),
                                                    ("dual_pca9685", "experimental24", "dual_pca9685")])
def test_activated_configuration_decides_profile_and_output(app, output, profile, stage):
    client, a = app
    runner = a.state.experiments
    assert client.put("/api/hardware/active", json=_cfg(None, output), headers=HDR).status_code == 200
    sp, res = runner.resolve_hardware(ExperimentSpec())
    assert (sp.profile, sp.output) == (profile, stage) and res["source"] == "active hardware configuration"
    assert sp.integration_patch()["profile"] == profile
    sp2, _ = runner.resolve_hardware(ExperimentSpec(profile=profile))  # a compatible explicit override is accepted
    assert sp2.profile == profile
    wrong = "experimental24" if profile == "legacy16" else "legacy16"
    with pytest.raises(ValueError, match="contradicts the active hardware"):
        runner.resolve_hardware(ExperimentSpec(profile=wrong))
    if stage is not None:
        other = "direct_erm" if stage == "dual_pca9685" else "dual_pca9685"
        with pytest.raises(ValueError, match="contradicts"):
            runner.resolve_hardware(ExperimentSpec(output=other))
    r = client.post("/api/experiments/run", json={"runs": [{"name": "x", "profile": wrong}]}, headers=HDR)
    assert 400 <= r.status_code < 500 and "contradicts" in r.text


def _run(client, runs):
    r = client.post("/api/experiments/run", json={"runs": runs}, headers=HDR)
    assert r.status_code == 200, r.text
    eid = r.json()["queued"][0]
    for _ in range(400):
        time.sleep(0.1)
        g = client.get(f"/api/experiments/{eid}")
        if g.status_code == 200 and g.json().get("status") not in (None, "running", "queued"):
            return g.json()
    raise AssertionError("experiment did not finish")


@pytest.mark.parametrize("output", ["legacy_led", "dual_pca9685"])
def test_experiment_runs_the_saved_output_without_a_run_override(app, output):
    client, a = app
    assert client.put("/api/hardware/active", json=_cfg(None, output), headers=HDR).status_code == 200
    rec = _run(client, [{"name": "c", "warmup_s": 0, "measure_s": 1}])
    assert rec["status"] == "completed", rec.get("reason")
    ah = rec["applied_hardware"]
    assert rec["hardware"]["output"] == output == ah["output_profile"] and ah["consistent_with_hardware"] is True
    want_profile = "legacy16" if output == "legacy_led" else "experimental24"
    assert rec["applied"]["integration"]["profile"] == want_profile == ah["tactile_profile"]
    assert ah["grid"] == ("4x4" if output == "legacy_led" else rec["applied"]["vision"]["grid"]["mode"])
    if output == "dual_pca9685":
        assert rec["applied"]["integration"]["output"] == "dual_pca9685" and ah["pca9685"] is not None


def test_comparison_conditions_use_the_applied_output():
    def rec(i, op):
        return {"id": i, "status": "completed", "spec": {"measure_s": 1}, "input": {"reproducible": True},
                "hardware": {"output": "direct_erm"}, "applied_hardware": {"output_profile": op}}
    cmp = compare([rec("a", "legacy_led"), rec("b", "direct_erm")])
    cond = {c["field"]: c for c in cmp["conditions"]}
    assert cond["output"]["values"] == ["legacy_led", "direct_erm"] and cond["output"]["equal"] is False


# ================================================================================================ D. PCA timeline
def _stage(**kw):
    st = PcaOutputStage(H.Pca9685Settings(**kw), NOEXP)
    return st, ErmArray(24, NOEXP)


def _ref(points, until):
    """Analytic oracle: the existing ERM channel driven directly by the expected effective-input timeline."""
    ch = ErmChannel(NOEXP)
    for t, d in points:
        ch.command(t, d)
    ch.advance_to(until)
    return ch


def test_queued_writes_apply_each_duty_at_its_own_stop_time():
    st, intent = _stage(i2c_hz=100_000)
    t0 = 10_000
    st.sync(intent, t0)
    intent.channels[0].command(t0, 0.25)
    st.after_command(intent, t0)
    w1 = st.hw.bus.log[-1]
    intent.channels[0].command(t0 + 10, 0.75)
    st.after_command(intent, t0 + 10)
    w2 = st.hw.bus.log[-1]
    assert t0 < w1.end_us < w2.end_us  # the second write is queued behind the first on the bus
    st.sync(intent, w1.end_us - 1)
    assert st.driven.channels[0].duty == 0.0  # nothing before the first STOP
    st.sync(intent, w1.end_us)
    assert st.driven.channels[0].duty == 0.25 == st.hw.effective(0)  # not the later 0.75
    st.sync(intent, w2.end_us - 1)
    assert st.driven.channels[0].duty == 0.25
    st.sync(intent, w2.end_us)
    assert st.driven.channels[0].duty == 0.75
    end = w2.end_us + 200_000
    st.sync(intent, end)
    ref = _ref([(w1.end_us, 0.25), (w2.end_us, 0.75)], end)
    assert math.isclose(st.driven.channels[0].omega_rpm, ref.omega_rpm, rel_tol=1e-12)
    # closed form: two first-order spin-up segments
    tau, wm = NOEXP.tau_up_s, NOEXP.omega_max_rpm
    w_a = 0.25 * wm * (1 - math.exp(-((w2.end_us - w1.end_us) / 1e6) / tau))
    w_b = 0.75 * wm + (w_a - 0.75 * wm) * math.exp(-((end - w2.end_us) / 1e6) / tau)
    assert math.isclose(st.driven.channels[0].omega_rpm, w_b, rel_tol=1e-9)


def _fail_second_write(policy):
    st, intent = _stage(failure_policy=policy)
    st.sync(intent, 5_000)
    intent.channels[1].command(5_000, 0.5)
    st.after_command(intent, 5_000)
    st.sync(intent, 9_000)
    st.hw.bus.fail_transactions.add(st.hw.bus.seq + 1)
    intent.channels[1].command(9_000, 0.9)
    st.after_command(intent, 9_000)
    fail = st.hw.bus.log[-1]
    assert not fail.ok
    return st, intent, fail


def test_disable_outputs_zeroes_the_motor_input_at_the_failure_time():
    st, intent, fail = _fail_second_write("disable_outputs")
    st.sync(intent, fail.end_us - 1)
    assert st.driven.channels[1].duty == 0.5  # still the previous output until the failure is detected
    st.sync(intent, fail.end_us)
    assert st.driven.channels[1].duty == 0.0 == st.hw.effective(1)
    snap = st.snapshot(NOEXP.omega_max_rpm)
    assert snap["channels"][1]["effective_duty"] == 0.0 and not snap["controllers"][0]["output_enabled"]
    end = fail.end_us + 100_000
    st.sync(intent, end)
    ok = [t for t in st.hw.bus.log if t.ok and t.end_us > 5_000][0]  # the acknowledged 0.5 write
    ref = _ref([(ok.end_us, 0.5), (fail.end_us, 0.0)], end)
    assert math.isclose(st.driven.channels[1].omega_rpm, ref.omega_rpm, rel_tol=1e-12)


def test_hold_policy_preserves_the_previous_input():
    st, intent, fail = _fail_second_write("hold")
    st.sync(intent, fail.end_us + 50_000)
    assert st.driven.channels[1].duty == 0.5 == st.hw.effective(1)
    assert st.hw.status[0] == "write_failed"


def test_output_enable_and_recovery_reach_the_motor_at_their_times():
    st, intent = _stage()
    st.sync(intent, 1_000)
    intent.channels[3].command(1_000, 0.6)
    st.after_command(intent, 1_000)
    st.sync(intent, 20_000)
    q = X.registers_duty(*X.duty_to_registers(0.6))
    assert st.driven.channels[3].duty == q
    st.hw.set_oe(False, 0, 30_000)  # OE de-asserted at 30 ms
    st.refresh_outputs(29_999)
    assert st.driven.channels[3].duty == q
    st.refresh_outputs(30_000)
    assert st.driven.channels[3].duty == 0.0 == st.hw.effective(3)
    end = st.hw.recover(40_000)  # reset + re-init: OE back on, channels full off until written again
    st.init_done_us = end
    st.refresh_outputs(40_000)
    assert st.driven.channels[3].duty == 0.0
    st.after_command(intent, 40_000)
    st.sync(intent, st.hw.bus.busy_until_us)
    assert st.driven.channels[3].duty == q and st.hw.snapshot()["pending_events"] == 0
    ch = st.snapshot(NOEXP.omega_max_rpm)["channels"][3]
    assert ch["effective_duty"] == st.driven.channels[3].duty  # diagnostics == the ERM input


# ================================================================================================ E. deployment outcome
def _res(status="completed"):
    return {"status": status, "reason": None}


def _st(written=0, error=None, no_peer=0, errors=0, timeouts=0):
    return {"error": error, "counts": {"written_packets": written, "no_peer": no_peer, "write_errors": errors,
                                       "write_timeouts": timeouts}}


@pytest.mark.parametrize("res, st, armed, sent, overall, transport", [
    (_res(), _st(), False, 0, "completed", "not_required"),
    (_res(), _st(written=20), True, 20, "completed", "written"),
    (_res(), _st(error="no_peer", no_peer=20), True, 20, "failed", "failed"),
    (_res(), _st(written=0), True, 20, "failed", "failed"),
    (_res(), _st(written=19, errors=1), True, 20, "failed", "failed"),
    (_res("cancelled"), _st(written=5), True, 5, "cancelled", "written"),
    (_res("failed"), _st(written=5), True, 5, "failed", "written"),
])
def test_deployment_outcome_policy(res, st, armed, sent, overall, transport):
    d = deploy.outcome(res, st, armed, {"sent_to_transport": sent})
    assert d["overall"] == overall and d["transport"].startswith(transport) and d["compute"] == res["status"]


def test_armed_deployment_without_a_peer_fails_and_the_launcher_agrees(tmp_path):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    out = tmp_path / "d.json"
    rc = deploy.main(["--target", f"tcp-listen:127.0.0.1:{port}", "--profile", "legacy16", "--duration-s", "1",
                      "--arm", "--wait-peer-s", "0.3", "--out", str(out)])
    r = json.loads(out.read_text())
    assert rc == 1 and r["status"] == "failed" and "no_peer" in r["reason"]
    assert r["deployment"] == {**r["deployment"], "compute": "completed", "transport": "failed", "overall": "failed"}
    assert r["workload"]["status"] == "completed" and r["transport"]["counts"]["written_packets"] == 0
    st, why, _ = C.classify(state={"ExitCode": rc}, result=r, requested_stop=None, kernel_end=None,
                            oom_event_count=0)
    assert st == "failed" and "no_peer" in why


def test_compute_only_deployment_stays_completed(tmp_path):
    out = tmp_path / "d.json"
    assert deploy.main(["--target", "none", "--profile", "legacy16", "--duration-s", "0.5", "--out", str(out)]) == 0
    r = json.loads(out.read_text())
    assert r["status"] == "completed" and r["deployment"]["transport"].startswith("not_required")


# ================================================================================================ Phase 6A.2
@pytest.mark.parametrize("port, kind, physical", [
    ("COM5", "serial", True), ("/dev/ttyUSB0", "serial", True),
    ("loop://", "serial_loopback_test_endpoint", False), ("LOOP://?logging=debug", "serial_loopback_test_endpoint", False),
    ("socket://127.0.0.1:9761", "serial_url_tcp_endpoint", False),
    ("spy:///dev/ttyUSB0", "serial_spy_wrapped_device", True), ("SPY://COM5", "serial_spy_wrapped_device", True),
    ("spy://loop://", "serial_spy_wrapped_device", True),  # a wrapper is never inspected: always physical
])
def test_serial_endpoint_classification_is_an_explicit_allowlist(port, kind, physical):
    sink = T.SerialSink(port)
    assert (sink.kind, sink.physical) == (kind, physical)


@pytest.mark.parametrize("port", ["alt:///dev/ttyUSB0?class=Serial", "rfc2217://127.0.0.1:2217", "hwgrep://USB",
                                  "cp2110://0001:0002:00", "foo:///dev/ttyUSB0", "/dev/tty://x"])
def test_unsupported_serial_url_handlers_fail_closed(port, capsys):
    with pytest.raises(T.TransportError, match="unsupported serial URL handler"):
        T.parse_target(f"serial:{port}")
    assert T.main(["send-test", "--target", f"serial:{port}", "--profile", "experimental24", "--count", "1",
                   "--interval-s", "0", "--arm"]) == 3
    assert "unsupported serial URL handler" in capsys.readouterr().out
    with pytest.raises(SystemExit):
        deploy.main(["--target", f"serial:{port}", "--profile", "experimental24", "--duration-s", "0.5", "--arm"])


@pytest.mark.parametrize("path", ["/dev/ttyUSB0", "COM5", "com12.log", "NUL", r"\.\COM3", "//./COM3", "CON"])
def test_capture_file_target_refuses_device_paths(path):
    with pytest.raises(T.TransportError, match="is a device"):
        T.parse_target(f"file:{path}")


def test_capture_file_target_accepts_regular_files(tmp_path):
    p = tmp_path / "cap.v1"
    assert T.parse_target(f"file:{p}").physical is False
    p.write_bytes(b"")
    assert T.parse_target(f"file:{p}").kind == "capture_file"


def test_loop_virtual_endpoint_still_arms_and_writes(capsys):
    assert T.main(["send-test", "--target", "serial:loop://", "--profile", "experimental24", "--count", "3",
                   "--interval-s", "0", "--arm"]) == 0
    assert json.loads(capsys.readouterr().out)["counts"]["written_packets"] == 3


def test_dry_run_target_cannot_be_armed(tmp_path, capsys):
    tr = T.PacketTransport(T.NullSink(), 16, owner="t")
    tr.connect()
    with pytest.raises(T.ArmRefused, match="dry-run"):
        tr.arm()
    tr.disconnect()
    out = tmp_path / "d.json"
    with pytest.raises(SystemExit):
        deploy.main(["--target", "none", "--profile", "legacy16", "--duration-s", "0.5", "--arm", "--out", str(out)])
    assert not out.exists()  # rejected before execution
    assert T.main(["send-test", "--target", "none", "--count", "1", "--interval-s", "0", "--arm"]) == 3
    capsys.readouterr()


def test_compute_only_dry_run_writes_nothing(tmp_path):
    out = tmp_path / "d.json"
    assert deploy.main(["--target", "none", "--profile", "legacy16", "--duration-s", "0.5", "--out", str(out)]) == 0
    r = json.loads(out.read_text())
    c = r["transport"]["counts"]
    assert r["status"] == "completed" and c["written_packets"] == 0 and c["bytes_written"] == 0
    assert r["scheduler"]["prepared"] > 0  # packets were generated, and counted apart from writes


def test_written_packets_count_only_complete_writes():
    class Partial(T.Sink):
        kind, key = "partial_test", "partial:x"

        def write(self, data):
            return len(data) - 1
    tr = T.PacketTransport(Partial(), 16, owner="t")
    tr.connect()
    tr.arm()
    fs = frames(3, 16)
    for f in fs:
        tr.offer(f)
    tr.flush(1.0)
    st = tr.disconnect()
    c = st["counts"]
    assert c["written_packets"] == 0 and c["short_writes"] == 3 and c["bytes_written"] == sum(len(f) - 1 for f in fs)
    assert "incomplete write" in st["error"]
    assert deploy.outcome({"status": "completed", "reason": None}, st, True, {"sent_to_transport": 3})["overall"] == \
        "failed"


def test_armed_file_deploy_counts_match_the_bytes_written(tmp_path):
    cap, out = tmp_path / "cap.v1", tmp_path / "d.json"
    assert deploy.main(["--target", f"file:{cap}", "--profile", "legacy16", "--duration-s", "1", "--arm",
                        "--out", str(out)]) == 0
    c = json.loads(out.read_text())["transport"]["counts"]
    data = cap.read_bytes()
    assert c["written_packets"] == len([f for f in data.split(b"\x00") if f]) > 0 and c["bytes_written"] == len(data)


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX pseudo-terminal")
@pytest.mark.parametrize("fmt", ["serial:spy://{p}", "serial:alt://{p}?class=Serial", "file:{p}", "serial:{p}"])
def test_wrapped_or_aliased_pseudo_terminal_cannot_bypass_admission(fmt):
    import pty
    import select
    import tty
    m, s = pty.openpty()
    tty.setraw(m)
    tty.setraw(s)
    path = os.ttyname(s)

    def drain():
        data, end = b"", time.monotonic() + 0.5
        while time.monotonic() < end:
            if select.select([m], [], [], 0.05)[0]:
                data += os.read(m, 4096)
        return data
    try:
        target = fmt.format(p=path)
        assert T.main(["send-test", "--target", target, "--profile", "experimental24", "--count", "1",
                       "--interval-s", "0", "--arm"]) == 3
        assert drain() == b""
        if fmt.startswith(("serial:spy", "serial:/")):  # supported physical forms: the acknowledgement works
            assert T.main(["send-test", "--target", target, "--profile", "experimental24", "--count", "1",
                           "--interval-s", "0", "--arm", T.SHUTDOWN_ACK_FLAG]) == 0
            assert drain() == b"".join(T.test_frames("experimental24", 1))
    finally:
        os.close(m)
        os.close(s)


def test_api_spy_wrapped_port_needs_the_acknowledgement_and_unknown_handlers_are_refused(app, monkeypatch):
    client, a = app
    # no device is opened here (spy:// wraps a real port; the pseudo-terminal tests cover the real open on POSIX)
    monkeypatch.setattr(T.SerialSink, "open", lambda self: None)
    monkeypatch.setattr(T.SerialSink, "close", lambda self: None)

    def activate(port):
        cfg = H.HardwareConfig(receiver_mode="physical_esp32", receiver_firmware="user_test_firmware_24",
                               output="direct_erm", serial={"port": port}).model_dump(mode="json")
        assert client.put("/api/hardware/active", json=cfg, headers=HDR).status_code == 200
    activate("spy:///dev/ttyUSB7")
    assert client.post("/api/hardware/transport/connect", json={}, headers=HDR).status_code == 200
    assert a.state.hardware.transport.sink.physical is True
    assert client.post("/api/hardware/transport/arm", json={}, headers=HDR).status_code == 409
    r = client.post("/api/hardware/transport/arm", json={"output_shutdown_verified": True}, headers=HDR)
    assert r.status_code == 200 and r.json()["arm"]["physical_endpoint"] is True
    client.post("/api/hardware/transport/disconnect", json={}, headers=HDR)
    activate("alt:///dev/ttyUSB7?class=Serial")
    r = client.post("/api/hardware/transport/connect", json={}, headers=HDR)
    assert r.status_code >= 400 and "unsupported serial URL handler" in r.text
    assert a.state.hardware.transport is None or a.state.hardware.transport.state == "disconnected"


# ================================================================================================ Phase 6A.3 (file capture)
def _capture(target, capsys):
    rc = T.main(["send-test", "--target", f"file:{target}", "--profile", "experimental24", "--count", "1",
                 "--interval-s", "0", "--arm"])
    out = capsys.readouterr().out
    return rc, (json.loads(out) if out.strip().startswith("{") else {})


@pytest.mark.parametrize("variant", ["new.v1", "./new.v1", "sub/../new.v1", ".//new.v1"])
def test_new_capture_file_is_created_and_holds_exactly_the_v1_bytes(tmp_path, monkeypatch, capsys, variant):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "sub").mkdir()
    rc, st = _capture(variant, capsys)
    data = (tmp_path / "new.v1").read_bytes()
    assert rc == 0 and data == b"".join(T.test_frames("experimental24", 1))
    assert st["counts"]["written_packets"] == 1 and st["counts"]["bytes_written"] == len(data)


def test_existing_capture_file_is_appended_never_truncated(tmp_path, capsys):
    p = tmp_path / "cap.v1"
    p.write_bytes(b"previous")
    rc, _ = _capture(str(p), capsys)
    assert rc == 0 and p.read_bytes() == b"previous" + b"".join(T.test_frames("experimental24", 1))


def test_capture_targets_that_are_not_regular_files_are_refused(tmp_path, capsys):
    (tmp_path / "adir").mkdir()
    (tmp_path / "plain.v1").write_bytes(b"")
    for target in (tmp_path / "adir", f"{tmp_path / 'adir'}/", f"{tmp_path / 'plain.v1'}/x"):
        with pytest.raises(T.TransportError):
            T.parse_target(f"file:{target}")
        assert _capture(target, capsys)[0] == 3
    assert (tmp_path / "plain.v1").read_bytes() == b""


def test_opened_descriptor_must_be_the_validated_regular_file(tmp_path, monkeypatch):
    import stat as _stat
    p = tmp_path / "cap.v1"
    p.write_bytes(b"")
    sink = T.FileSink(str(p))
    real = os.fstat

    class Fake:  # what fstat would report if a device had been substituted after validation
        def __init__(self, st):
            self.st_mode, self.st_dev, self.st_ino = _stat.S_IFCHR | 0o666, st.st_dev, st.st_ino
    monkeypatch.setattr(os, "fstat", lambda fd: Fake(real(fd)))
    with pytest.raises(T.TransportError, match="not the validated regular file"):
        sink.open()
    assert sink.fd is None and p.read_bytes() == b""
    monkeypatch.setattr(os, "fstat", real)
    q = tmp_path / "other.v1"
    q.write_bytes(b"")
    sink = T.FileSink(str(p))
    real_open = os.open

    def swapping_open(path, flags, mode=0o777):  # the file is replaced between open_capture's lstat and its open
        os.replace(q, p)
        return real_open(path, flags, mode)
    monkeypatch.setattr(os, "open", swapping_open)
    with pytest.raises(T.TransportError, match="replaced"):
        sink.open()
    monkeypatch.setattr(os, "open", real_open)
    assert sink.fd is None and p.read_bytes() == b""


def test_armed_capture_deploy_counts_match_the_file(tmp_path):
    cap, out = tmp_path / "cap.v1", tmp_path / "d.json"
    assert deploy.main(["--target", f"file:{cap}", "--profile", "experimental24", "--duration-s", "1", "--arm",
                        "--out", str(out)]) == 0
    r = json.loads(out.read_text())
    data = cap.read_bytes()
    fs = [f for f in data.split(b"\x00") if f]
    assert r["status"] == "completed" and r["transport"]["counts"]["written_packets"] == len(fs) > 0
    assert r["transport"]["counts"]["bytes_written"] == len(data)
    assert all(T.patch_count(f + bytes(1)) == 24 for f in fs)


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX symlinks, pseudo-terminals, FIFOs and sockets")
def test_symlinked_and_special_capture_targets_never_reach_a_device(tmp_path, monkeypatch, capsys):
    import pty
    import select
    import tty
    monkeypatch.chdir(tmp_path)
    m, s = pty.openpty()
    tty.setraw(m)
    tty.setraw(s)
    dev = os.ttyname(s)

    def drain():
        data, end = b"", time.monotonic() + 0.4
        while time.monotonic() < end:
            if select.select([m], [], [], 0.05)[0]:
                data += os.read(m, 4096)
        return data
    os.symlink(dev, "relative")
    os.symlink(dev, tmp_path / "absl")
    os.symlink(tmp_path / "nowhere.v1", "dangle")
    (tmp_path / "sub").mkdir()
    os.mkfifo("fifo")
    srv = socket.socket(socket.AF_UNIX)
    srv.bind("sock")  # relative to tmp_path (the cwd): macOS temp paths exceed the AF_UNIX path limit
    try:
        for target in (dev, f"{dev}/", "relative", "relative/", "relative/.", "sub/../relative/", ".//relative//",
                       str(tmp_path / "absl"), f"{tmp_path / 'absl'}/", "dangle", "fifo", "sock", "/dev/null"):
            rc, _ = _capture(target, capsys)
            assert rc == 3, target
            assert drain() == b"", target
        assert not (tmp_path / "nowhere.v1").exists()  # a dangling symlink is not followed to create a file
        with pytest.raises(SystemExit):  # the original armed deployment reproduction
            deploy.main(["--target", "file:relative/", "--profile", "experimental24", "--duration-s", "0.5", "--arm",
                         "--out", str(tmp_path / "d.json")])
        assert drain() == b"" and not (tmp_path / "d.json").exists()
    finally:
        srv.close()
        os.close(m)
        os.close(s)
