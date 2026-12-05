"""Phase 6A: hardware profiles, resource configuration, OpenCV threads (Mode A), virtual PCA9685 / I2C, the
dual-PCA9685 output stage, the V1 transport boundary, the deployment runner, bridges, the hardware API and
experiment provenance. Hardware-free: pyserial test URLs (loop://, socket://), real loopback TCP, capture files and
(on POSIX) a pseudo-terminal. None of these are physical hardware tests."""
import json
import os
import socket
import sys
import threading
import time

import cv2
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from medt_sim import cvthreads
from medt_sim.api import create_app
from medt_sim.comms import native_host, v1
from medt_sim.comms.runtime import CommsEngine
from medt_sim.engine import Engine
from medt_sim.hardware import bridge, deploy, pca9685 as X, profiles as H, transport as T
from medt_sim.hardware.output import PcaOutputStage
from medt_sim.integration import IntegrationConfig, IntegrationCoordinator
from medt_sim.perf.embedded import EmbeddedSpec, Workload
from medt_sim.perf.experiments import ExperimentSpec, compare
from medt_sim.tactile.contracts import PatternSpec
from medt_sim.tactile.erm import ErmArray, ErmParams

TOKEN = "h" * 32
HDR = {"X-MEDT-Token": TOKEN}
MOTOR = ErmParams(command_timeout_us=250_000)


def wait(pred, timeout=8.0, step=0.02):
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        v = pred()
        if v:
            return v
        time.sleep(step)
    raise AssertionError("condition not reached in time")


# ------------------------------------------------------------------------------------------------ profiles
def test_registry_matches_published_modules():
    m = H.MODULES
    assert m["pi_zero"].cores == 1 and m["pi_zero"].ram_options_mib == (512,) and "ARMv6" in m["pi_zero"].isa
    assert m["pi_zero_2_w"].cores == 4 and m["pi_zero_2_w"].cpu == "Cortex-A53" and m["pi_zero_2_w"].ram_options_mib == (512,)
    assert m["cm4"].cpu == "Cortex-A72" and m["cm4"].ram_options_mib == (1024, 2048, 4096, 8192)
    assert m["cm5"].cpu == "Cortex-A76" and 1024 not in m["cm5"].ram_options_mib and 2048 in m["cm5"].ram_options_mib
    for k, cfg in H.presets().items():
        assert cfg.config_id() == H.HardwareConfig.model_validate(cfg.model_dump()).config_id(), k


@pytest.mark.parametrize("bad, msg", [
    (dict(module="cm5", ram_mib=1024), "not offered"),
    (dict(module="pi_zero_2_w", ram_mib=1024), "not offered"),
    (dict(module="custom", ram_mib=1024), "custom"),
    (dict(module="cm4", ram_mib=1024, custom={"name": "x", "cores": 2}), "only for module"),
    (dict(module="cm4", ram_mib=1024, resources={"app_memory_mib": 2000}), "exceeds nominal RAM"),
    (dict(module="pi_zero", ram_mib=512, resources={"cpu_quota": 2}), "exceeds the nominal 1 cores"),
    (dict(resources={"cpuset": "0;1"}), "cpuset"),
    (dict(resources={"cv_threads": 0}), "greater than or equal"),
    (dict(serial={"baud": 12345}), "baud"),
    (dict(pca9685={"address_a": 0x41, "address_b": 0x41}), "collision"),
    (dict(pca9685={"address_b": 0x70}), "reserved"),
    (dict(pca9685={"carrier_hz": 5000}), "outside 3..255"),
    (dict(receiver_mode="physical_esp32", output="direct_erm"), "incompatible with the physical receiver firmware"),
    (dict(receiver_mode="physical_esp32", receiver_firmware="user_test_firmware_24", output="legacy_led"),
     "incompatible"),
])
def test_invalid_configurations_are_rejected_clearly(bad, msg):
    with pytest.raises(ValidationError, match=msg):
        H.HardwareConfig(**bad)


def test_budgets_are_independent_of_the_nominal_hardware():
    c = H.preset("cm4", 2048)
    d = c.describe()
    assert d["nominal"]["ram_mib"] == 2048 and d["requested"]["app_memory_mib"] == 1536  # 75 % illustrative default
    assert d["requested"]["reserved_mib"] == 512 and "illustrative" in d["requested"]["app_memory_basis"]
    small = H.preset("cm4", 2048, resources={"app_memory_mib": 300, "cpu_quota": 1.5, "cv_threads": 2})
    assert small.module == "cm4" and small.ram_mib == 2048  # a smaller budget never changes the selected model
    assert small.docker_profile() == {"cpus": 1.5, "memory_mib": 300, "cpuset": None, "swap": "disabled"}
    assert small.config_id() != c.config_id()
    custom = H.HardwareConfig(module="custom", ram_mib=3000, custom={"name": "Bench SBC", "cores": 6,
                                                                       "architecture": "aarch64"})
    assert custom.cores == 6 and custom.cpu_quota == 6 and custom.describe()["nominal"]["name"] == "Bench SBC"


# ------------------------------------------------------------------------------------------------ PCA9685
@pytest.mark.parametrize("hz, pre", [(1000, 5), (200, 30), (1526, 3), (24, 253), (50, 121)])
def test_prescaler_follows_the_datasheet_equation(hz, pre):
    assert X.prescale_for(hz) == pre
    assert X.effective_carrier_hz(pre) == pytest.approx(25e6 / (4096 * (pre + 1)))


def test_requested_and_effective_carrier_differ_and_range_is_enforced():
    pre = X.prescale_for(1000)
    assert X.effective_carrier_hz(pre) == pytest.approx(1017.2526, abs=1e-3)
    assert X.prescale_for(1600) == 3  # rounds into range: effective 1525.9 Hz (datasheet maximum)
    for hz in (1800, 23):
        with pytest.raises(ValueError, match="outside 3..255"):
            X.prescale_for(hz)
    assert X.prescale_for(1000, osc_hz=26e6) == 5 and X.effective_carrier_hz(5, 26e6) != X.effective_carrier_hz(5)


def test_duty_quantization_full_on_full_off_and_no_4096_count():
    assert X.duty_to_registers(0.0) == bytes((0, 0, 0, X.FULL))
    assert X.duty_to_registers(1.0) == bytes((0, X.FULL, 0, 0))
    for d in (1e-9, 0.3, 0.5, 0.9999, 0.99999999):
        r = X.duty_to_registers(d)
        off = r[2] | (r[3] & 0x0F) << 8
        assert 1 <= off <= 4095 and not r[1] & X.FULL and not r[3] & X.FULL
        assert X.registers_duty(*r) == off / 4096
    assert X.registers_duty(*X.duty_to_registers(0.3)) == 1229 / 4096
    assert X.registers_duty(0, X.FULL, 0, X.FULL) == 0.0  # full off has precedence over full on
    assert X.registers_duty(0x10, 0x01, 0x10, 0x01) == 0.0  # ON == OFF modeled as off
    assert X.registers_duty(0x00, 0x0C, 0x00, 0x04) == pytest.approx(0.5)  # wraps modulo 4096
    with pytest.raises(ValueError):
        X.duty_to_registers(1.01)


def test_register_model_prescale_sleep_oe_invert_and_all_led():
    c = X.Pca9685(0x40)
    assert c.sleeping and c.prescale == 0x1E and all(c.output(ch) == 0.0 for ch in range(16))
    c.write(X.MODE1, bytes((X.M1_AI,)))  # wake
    c.write(X.PRE_SCALE, bytes((5,)))
    assert c.prescale == 0x1E and c.ignored_prescale_writes == 1  # blocked while awake
    c.write(X.MODE1, bytes((X.M1_SLEEP | X.M1_AI,)))
    c.write(X.PRE_SCALE, bytes((1,)))
    assert c.prescale == 3  # hardware minimum
    c.write(X.MODE1, bytes((X.M1_AI,)))
    c.write(X.LED0 + 4 * 2, X.duty_to_registers(0.25) + X.duty_to_registers(1.0))  # auto-increment burst ch 2, 3
    assert c.output(2) == 0.25 and c.output(3) == 1.0 and c.output(4) == 0.0
    c.oe_high = True
    assert c.output(3) == 0.0  # OUTNE 00: outputs 0 while disabled
    c.write(X.MODE2, bytes((X.M2_OUTDRV | 0x01,)))
    assert c.output(3) == 1.0  # OUTNE 01 + totem pole: 1
    c.write(X.MODE2, bytes((0x01,)))
    assert c.output(3) is None  # open drain: high impedance (undefined)
    c.oe_high = False
    c.write(X.MODE2, bytes((X.M2_OUTDRV | X.M2_INVRT,)))
    assert c.output(2) == 0.75
    c.write(X.ALL_LED, bytes((0, 0, 0, X.FULL)))
    assert all(c.pwm_duty(ch) == 0.0 for ch in range(16))
    c.write(X.MODE1, bytes((0,)))  # AI off: every byte hits the same register
    c.write(X.LED0, bytes((1, 2, 3)))
    assert c.regs[X.LED0] == 3 and c.regs[X.LED0 + 1] == 0


def test_i2c_transaction_timing_is_modeled_from_its_structure():
    bus = X.I2cBus(hz=400_000, devices={0x40: X.Pca9685(0x40)})
    tx = bus.write(100, 0x40, X.LED0, bytes(4))
    assert tx.ok and tx.start_us == 100 and tx.end_us - tx.start_us == -(-(9 * 6 + 2) * 1_000_000 // 400_000)
    tx2 = bus.write(100, 0x40, X.LED0, bytes(8))  # serialised behind the first
    assert tx2.start_us == tx.end_us
    nack = bus.write(0, 0x41, X.LED0, bytes(4))
    assert not nack.ok and "no device" in nack.error and nack.end_us - nack.start_us == -(-11 * 1_000_000 // 400_000)
    assert bus.stats["nack"] == 1 and bus.stats["ok"] == 2


def test_all_24_channels_map_to_two_controllers_and_spares_stay_off():
    hw = X.DualPca9685(H.Pca9685Settings())
    t = hw.init(0)
    assert hw.status == ["ready", "ready"] and t > 0
    for p in range(24):
        ctl, ch = X.patch_location(p)
        assert (ctl, ch) == ((0, p) if p < 16 else (1, p - 16))
    with pytest.raises(ValueError):
        X.patch_location(24)
    duties = {p: (p + 1) / 25 for p in range(24)}
    t_end, out = hw.set_duties(t, duties)
    assert len(out) == 24 and all(ok for _, _, ok in out)
    hw.advance(t_end)  # Phase 6A.1: writes take effect at their STOP times
    for p, d in duties.items():
        v = hw.channel_view(p)
        assert v["address"] == ("0x40" if p < 16 else "0x41") and v["channel"] == p % 16
        assert v["effective_duty"] == X.registers_duty(*X.duty_to_registers(d))
    assert all(hw.chips[1].output(ch) == 0.0 and hw.chips[1].counts(ch)["full_off"] for ch in range(8, 16))
    assert hw.bus.stats["transactions"] == 10 + 2  # init (5 per chip) + one burst per controller


@pytest.mark.parametrize("missing", [0, 1])
def test_unavailable_controller_and_injected_failures_never_report_output(missing):
    s = H.Pca9685Settings()
    present = (missing != 0, missing != 1)
    hw = X.DualPca9685(s, present)
    hw.advance(hw.init(0))
    assert hw.status[missing] == "init_failed" and hw.status[1 - missing] == "ready"
    t1, out = hw.set_duties(10_000, {0: 0.5, 20: 0.5})
    hw.advance(t1)
    ok = {p: k for p, _, k in out}
    bad, good = (0, 20) if missing == 0 else (20, 0)
    assert ok[bad] is False and ok[good] is True and hw.applied_ok[bad] is False
    assert hw.effective(bad) == 0.0 and hw.channel_view(bad)["requested_duty"] == 0.5  # requested, NOT applied
    hw.set_present(missing, True)
    hw.advance(hw.recover(20_000))
    assert hw.status == ["ready", "ready"]
    hw.advance(hw.set_duties(30_000, {0: 0.5, 20: 0.5})[0])
    assert hw.effective(0) == hw.effective(20) == 0.5


def test_failure_holds_previous_output_unless_the_explicit_policy_disables_it():
    for policy, expect in (("hold", 0.5), ("disable_outputs", 0.0)):
        hw = X.DualPca9685(H.Pca9685Settings(failure_policy=policy))
        t = hw.init(0)
        hw.advance(hw.set_duties(t, {1: 0.5})[0])
        hw.bus.fail_transactions.add(hw.bus.seq + 1)
        t2, out = hw.set_duties(t + 1000, {1: 0.9})
        hw.advance(t2)
        assert out[0][2] is False and hw.failed_writes == 1 and hw.status[0] == "write_failed"
        assert hw.effective(1) == expect  # hold = what the chip does; disable = explicit controller policy (OE)
        assert hw.chips[0].oe_high is (policy == "disable_outputs")


# ------------------------------------------------------------------------------------------------ output stage
def test_motor_response_is_driven_by_the_effective_quantized_output():
    stage = PcaOutputStage(H.Pca9685Settings(), MOTOR)
    intent = ErmArray(24, MOTOR)
    t = 2000
    stage.sync(intent, t)
    intent.channels[3].command(t, 0.3)
    intent.channels[21].command(t, 0.7, PatternSpec(kind="pulse", on_ms=60, off_ms=60))
    stage.after_command(intent, t)
    stage.sync(intent, 50_000)
    eff3 = X.registers_duty(*X.duty_to_registers(0.3))
    assert stage.driven.channels[3].duty == eff3 != 0.3  # the motor sees 1229/4096, not the requested 0.3
    assert stage.hw.channel_view(21)["requested_duty"] == 0.7
    stage.sync(intent, 90_000)  # pulse off-phase: the pattern edge became a write of 0 (carrier is not the pattern)
    assert stage.hw.requested[21] == 0.0 and stage.driven.channels[21].duty == 0.0
    stage.sync(intent, 300_000)  # command expiry (250 ms) in the command model -> written as 0
    assert stage.hw.requested[3] == 0.0 and stage.driven.channels[3].duty == 0.0
    snap = stage.snapshot(9000)
    assert snap["writes"] >= 4 and snap["i2c"]["failed_writes"] == 0 and len(snap["channels"]) == 24


def test_output_disable_stops_the_modeled_drive_and_recovery_restores_it():
    stage = PcaOutputStage(H.Pca9685Settings(), MOTOR)
    intent = ErmArray(24, ErmParams())
    intent.channels[5].command(1000, 1.0)
    stage.after_command(intent, 1000)
    stage.sync(intent, 100_000)
    assert stage.driven.channels[5].omega_rpm > 7000
    stage.hw.set_oe(False)
    stage.refresh_outputs(100_000)
    stage.sync(intent, 600_000)
    assert stage.driven.channels[5].omega_rpm < 100  # OE de-asserted: the modeled output is 0
    stage.hw.set_oe(True)
    stage.refresh_outputs(600_000)
    stage.sync(intent, 700_000)
    assert stage.driven.channels[5].omega_rpm > 7000


# ------------------------------------------------------------------------------------------------ transport
def frames(n, patches=16):
    return [v1.build_packet(i, [v1.LEGACY_VALID_STATES[i % 9]] * patches) for i in range(n)]


def test_loopback_serial_carries_exact_v1_bytes_and_arming_gates_output():
    sink = T.SerialSink("loop://")
    tr = T.PacketTransport(sink, 16, owner="t1")
    tr.connect()
    try:
        fs = frames(3)
        assert tr.offer(fs[0]) == "refused_not_armed"  # connection is not output
        tr.arm()
        for f in fs:
            assert tr.offer(f) == "queued"
        assert tr.offer(frames(1, 24)[0]) == "refused_incompatible"  # never resized for a 16-patch receiver
        assert tr.flush(2)
        got = sink.ser.read(sum(map(len, fs)))
        assert got == b"".join(fs)
        st = tr.status()
        assert st["counts"]["written_packets"] == 3 and st["counts"]["bytes_written"] == len(got)
        assert st["sink"]["physical"] is False and "NOT evidence" in st["evidence"]
    finally:
        tr.disconnect()
    assert "serial:loop://" not in T.claims()


def test_exclusive_ownership_bounded_queue_and_clean_disconnect():
    a = T.PacketTransport(T.NullSink(), None, owner="a")
    a.connect()
    with pytest.raises(T.TransportError, match="already owned"):
        T.PacketTransport(T.NullSink(), None, owner="b").connect()
    a.disconnect()

    class Slow(T.Sink):
        key = "slow"

        def write(self, data):
            time.sleep(0.05)
            return len(data)
    tr = T.PacketTransport(Slow(), None, owner="s", queue_max=4)
    tr.connect()
    tr.arm()
    for f in frames(40):
        tr.offer(f)
    st = tr.status()
    assert st["queue_depth"] <= 4 and st["counts"]["dropped_queue_full"] > 0
    st = tr.disconnect()
    assert st["state"] == "disconnected" and tr.thread is None and "slow" not in T.claims()


def test_failed_open_and_device_loss_are_reported_not_hidden():
    tr = T.PacketTransport(T.SerialSink("COM250" if os.name == "nt" else "/dev/ttyMEDTnone"), 16, owner="x")
    with pytest.raises(T.TransportError, match="cannot open"):
        tr.connect()
    assert tr.state == "disconnected" and tr.error and not T.claims()

    class Gone(T.Sink):
        key = "gone"

        def write(self, data):
            raise OSError("device unplugged")
    tr = T.PacketTransport(Gone(), None, owner="g")
    tr.connect()
    tr.arm()
    tr.offer(frames(1)[0])
    wait(lambda: tr.state == "failed")
    assert tr.status()["counts"]["write_errors"] == 1 and tr.status()["counts"]["written_packets"] == 0
    tr.disconnect()


@pytest.mark.skipif(os.name == "nt", reason="pseudo-terminals are POSIX only")
def test_pseudo_terminal_serial_device():
    import pty
    master, slave = pty.openpty()
    tr = T.PacketTransport(T.SerialSink(os.ttyname(slave)), 16, owner="pty")
    tr.connect()
    tr.arm()
    f = frames(1)[0]
    tr.offer(f)
    tr.flush(2)
    assert os.read(master, 64) == f
    tr.disconnect()


def _collector():
    srv = socket.create_server(("127.0.0.1", 0))
    got = bytearray()

    def run():
        s, _ = srv.accept()
        while (b := s.recv(4096)):
            got.extend(b)
        s.close()
    th = threading.Thread(target=run, daemon=True)
    th.start()
    return srv.getsockname()[1], got, th, srv


def test_tcp_and_file_targets_and_parsing(tmp_path):
    port, got, th, srv = _collector()
    tr = T.PacketTransport(T.parse_target(f"tcp:127.0.0.1:{port}"), 24, owner="tcp")
    tr.connect()
    tr.arm()
    fs = frames(5, 24)
    for f in fs:
        tr.offer(f)
    tr.flush(2)
    tr.disconnect()
    th.join(2)
    srv.close()
    assert bytes(got) == b"".join(fs)
    p = tmp_path / "cap.v1"
    tr = T.PacketTransport(T.parse_target(f"file:{p}"), 16, owner="f")
    tr.connect()
    tr.arm()
    tr.offer(frames(1)[0])
    tr.flush(2)
    tr.disconnect()
    assert p.read_bytes() == frames(1)[0]
    for bad in ("bogus", "tcp:nohost", "serial:"):
        with pytest.raises(ValueError):
            T.parse_target(bad)
    assert T.parse_target("serial:COM5").physical and not T.parse_target("serial:loop://").physical


def test_send_test_cli_requires_arm(capsys):
    assert T.main(["send-test", "--target", "serial:loop://", "--count", "2", "--interval-s", "0"]) == 0
    st = json.loads(capsys.readouterr().out)
    assert st["counts"]["offered"] == 2 and st["counts"]["written_packets"] == 0
    assert T.main(["send-test", "--target", "serial:loop://", "--count", "2", "--interval-s", "0", "--arm"]) == 0
    assert json.loads(capsys.readouterr().out)["counts"]["written_packets"] == 2


# ------------------------------------------------------------------------------------------------ deployment
def test_deploy_runner_writes_production_v1_bytes_in_real_time(tmp_path):
    cap, out = tmp_path / "cap.v1", tmp_path / "dep.json"
    assert deploy.main(["--target", f"file:{cap}", "--profile", "legacy16", "--duration-s", "1.5", "--arm",
                        "--out", str(out)]) == 0
    r = json.loads(out.read_text())
    assert r["status"] == "completed" and r["workload"]["benchmark_mode"] == "realtime"
    data = cap.read_bytes()
    fs = [f for f in data.split(b"\x00") if f]
    assert fs and all(v1.decode_frame(f, expected_patches=16).accepted for f in fs)
    assert r["transport"]["counts"]["bytes_written"] == len(data)
    sch = r["scheduler"]
    assert 0 <= sch["prepared"] - sch["sent_to_transport"] - sch["superseded_unsent"] <= 1  # one may be pending
    assert sch["sent_to_transport"] <= sch["ticks"]  # at most one packet per 20 Hz tick


def test_deploy_without_arm_sends_nothing_and_motor_output_needs_verified_shutdown(tmp_path):
    cap, out = tmp_path / "cap.v1", tmp_path / "dep.json"
    assert deploy.main(["--target", f"file:{cap}", "--profile", "experimental24", "--duration-s", "0.5",
                        "--out", str(out)]) == 0
    r = json.loads(out.read_text())
    assert cap.read_bytes() == b"" and r["transport"]["counts"]["written_packets"] == 0
    assert r["transport"]["counts"]["refused_not_armed"] > 0
    hw = tmp_path / "hw.json"
    hw.write_text(H.HardwareConfig(receiver_mode="physical_esp32", receiver_firmware="user_test_firmware_24",
                                   output="dual_pca9685", serial={"port": "COM250"}).model_dump_json())
    with pytest.raises(SystemExit):
        deploy.main(["--hardware-config", str(hw), "--target", "serial:COM250", "--arm", "--duration-s", "1"])
    with pytest.raises(SystemExit):  # profile contradicting the configuration
        deploy.main(["--hardware-config", str(hw), "--profile", "legacy16", "--target", "none"])


def test_bridge_forwards_exact_bytes_from_a_listening_runner_to_serial():
    up = socket.create_server(("127.0.0.1", 0))  # the "container" side (tcp-listen) is played by a socket here
    port = up.getsockname()[1]
    sport, got, th, srv = _collector()  # pyserial socket:// endpoint standing in for the serial device
    fs = frames(6)

    def runner():
        s, _ = up.accept()
        for f in fs:
            s.sendall(f[:3])
            s.sendall(f[3:])  # split across TCP segments
        s.sendall(frames(1, 24)[0])  # a 24-patch frame must not reach a 16-patch receiver
        s.close()
    threading.Thread(target=runner, daemon=True).start()

    class A:
        serial, baud, profile, arm, duration_s = f"socket://127.0.0.1:{sport}", 115200, "legacy16", True, 5
        connect, listen = f"127.0.0.1:{port}", None
    res = bridge.run_serial(A, threading.Event())
    th.join(2)
    srv.close()
    up.close()
    assert bytes(got) == b"".join(fs)
    assert res["rx"]["frames_in"] == 7 and res["transport"]["counts"]["refused_incompatible"] == 1


def test_virtual_receiver_endpoint_and_labelled_replay(tmp_path):
    vr = bridge.VirtualReceiver("experimental24")
    for f in frames(4, 24):
        vr.feed(f)
    vr.feed(frames(1, 16)[0])
    s = vr.snapshot()
    assert s["counts"]["frames_accepted"] == 4 and s["counts"]["frames_rejected"] == 1
    cap = tmp_path / "c.v1"
    cap.write_bytes(b"".join(frames(3, 24)))

    class A:
        replay, profile = str(cap), "experimental24"
    r = bridge.run_receiver(A, threading.Event())
    assert r["mode"].startswith("replay") and r["receiver"]["counts"]["frames_accepted"] == 3


def test_native_legacy_receiver_accepts_deployed_frames():
    if native_host.find_executable()[0] is None:
        pytest.skip("native host unavailable")
    vr = bridge.VirtualReceiver("legacy16")
    try:
        for f in frames(9):
            vr.feed(f)
        s = vr.snapshot()
        assert s["counts"]["frames_accepted"] == 9 and "host-inferred" in s["evidence"]
    finally:
        vr.close()


def test_workload_sink_sees_every_prepared_packet_outside_the_timed_boundary():
    got = []
    w = Workload(EmbeddedSpec(mode="throughput", warmup_frames=2, measure_frames=6, trace_frames=0),
                 sink=lambda wire, fid: got.append(wire))
    res = w.run()
    assert res["counts"]["packets_prepared"] <= len(got) <= res["counts"]["packets_prepared"] + 2  # + warm-up
    assert all(v1.decode_frame(g[:-1], expected_patches=24, valid=w.valid).accepted for g in got)
    assert EmbeddedSpec(source="webcam").source == "webcam"
    with pytest.raises(ValidationError):
        EmbeddedSpec(source="webcam", mode="throughput")


# ------------------------------------------------------------------------------------------------ integrated output
@pytest.fixture
def rig():
    made = []

    def make(**cfg):
        e, c = Engine(), CommsEngine(join_timeout_s=2.0)
        ic = IntegrationCoordinator(e, c)
        made.append((ic, e, c))
        e.update_config({"source": {"kind": "synthetic", "synthetic": {"scene": "translating_object"}}})
        ic.update_config(cfg)
        return ic, e, c
    yield make
    for ic, e, c in made:
        ic.stop()
        ic.shutdown()
        c.shutdown()
        e.shutdown()


def test_integrated_dual_pca9685_output_and_fault_controls(rig):
    ic, e, c = rig(output="dual_pca9685")
    ic.start()
    wait(lambda: ic.snapshot()["counts"]["motor_applications"] >= 6)
    m = ic.snapshot()["motors"]
    p = m["pca9685"]
    assert m["output"] == "dual_pca9685" and p["i2c"]["transactions"] > 10
    for ch in p["channels"]:
        if ch["applied"] and ch["effective_duty"] is not None and 0 < ch["requested_duty"] < 1:
            assert ch["effective_duty"] == X.registers_duty(*X.duty_to_registers(ch["requested_duty"]))
    assert all(c_["status"] == "ready" for c_ in p["controllers"])
    r = ic.pca_control("present", controller=1, value=False)
    wait(lambda: ic.snapshot()["motors"]["pca9685"]["controllers"][1]["status"] in ("write_failed", "ready"))
    ic.pca_control("present", controller=1, value=True)
    r = ic.pca_control("recover")
    assert all(c_["status"] == "ready" for c_ in r["controllers"])
    r = ic.pca_control("output_enable", value=False)
    assert all(not c_["output_enabled"] for c_ in r["controllers"])
    with pytest.raises(ValueError):
        ic.pca_control("explode")


def test_dual_pca9685_requires_experimental24_and_default_output_is_unchanged():
    assert IntegrationConfig().output == "direct_erm"
    with pytest.raises(ValidationError, match="needs profile experimental24"):
        IntegrationConfig(profile="legacy16", output="dual_pca9685")
    assert ExperimentSpec(profile="legacy16").integration_patch()["output"] == "direct_erm"
    assert "output" not in ExperimentSpec().integration_patch()


# ------------------------------------------------------------------------------------------------ API + threads
@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.delenv("MEDT_SIM_CONTAINER", raising=False)  # classify as a desktop process (the test image sets it)
    a = create_app(serve_frontend=False, token=TOKEN, results_dir=tmp_path / "exp", constrained_dir=tmp_path / "con",
                   hardware_dir=tmp_path / "hw")
    with TestClient(a) as client:
        yield client, a
    cv2.setNumThreads(a.state.hardware.auto_threads)


@pytest.mark.skipif(cvthreads.parallel_framework() == "GCD", reason="explicit 2 OpenCV threads: the GCD backend (macOS) applies only 1 or automatic (covered by test_cvthreads.py GCD emulation)")
def test_api_activation_applies_threads_at_an_idle_boundary(app):
    client, a = app
    hw = a.state.hardware
    st = client.get("/api/hardware").json()
    assert st["active"]["compute_mode"] == "virtual_desktop" and "intended target only" in st["enforcement"]
    cfg = H.preset("cm4", 1024, resources={"cv_threads": 2}, output="dual_pca9685").model_dump(mode="json")
    assert client.put("/api/hardware/active", json=cfg).status_code == 403  # token required
    r = client.put("/api/hardware/active", json=cfg, headers=HDR)
    assert r.status_code == 200, r.text
    assert cv2.getNumThreads() == 2 and r.json()["applied"]["cv_threads_requested"] == 2
    assert a.state.integration.config.output == "dual_pca9685"
    prov = hw.provenance()
    assert prov["cv_threads"] == {"requested": 2, "applied": 2, "auto_default": hw.auto_threads}
    assert prov["execution_class"] == "virtual_desktop" and "NOT enforced" in prov["execution_note"]
    # busy: a running comms session blocks activation (never reconfigured underneath)
    assert client.patch("/api/comms/config", json={"profile": "experimental24"}, headers=HDR).status_code == 200
    assert client.post("/api/comms/start", headers=HDR).status_code == 200
    r = client.put("/api/hardware/active", json=H.HardwareConfig().model_dump(mode="json"), headers=HDR)
    assert r.status_code == 409 and r.json()["error"] == "hardware_busy" and cv2.getNumThreads() == 2
    assert client.post("/api/comms/stop", headers=HDR).status_code == 200
    r = client.put("/api/hardware/active", json=H.HardwareConfig().model_dump(mode="json"), headers=HDR)
    assert r.status_code == 200 and cv2.getNumThreads() == hw.auto_threads  # automatic default restored
    bad = {**cfg, "ram_mib": 1000}
    r = client.post("/api/hardware/validate", json=bad, headers=HDR)
    assert r.status_code == 422


def test_provenance_classifies_container_and_physical_processes(app, monkeypatch):
    _, a = app
    monkeypatch.setenv("MEDT_SIM_CONTAINER", "1")
    p = a.state.hardware.provenance()
    assert p["execution_class"] == "container" and "launcher" in p["execution_note"]
    assert p["output_evidence"].startswith("modeled")


def test_api_saved_configurations_round_trip(app):
    client, _ = app
    cfg = H.preset("cm5", 2048, name="Bench CM5 2GB").model_dump(mode="json")
    r = client.post("/api/hardware/saved", json=cfg, headers=HDR)
    assert r.status_code == 200 and r.json()["file"] == "Bench_CM5_2GB"
    assert client.post("/api/hardware/saved", json={**cfg, "ram_mib": 1024}, headers=HDR).status_code == 422
    lst = client.get("/api/hardware/saved").json()["saved"]
    assert [x["file"] for x in lst] == ["Bench_CM5_2GB"] and lst[0]["valid"]
    assert client.get("/api/hardware/saved/Bench_CM5_2GB").json() == cfg
    assert client.get("/api/hardware/saved/nothing").status_code == 404
    assert client.delete("/api/hardware/saved/Bench_CM5_2GB", headers=HDR).json() == {"deleted": True}


def test_api_capability_matrix_is_honest_without_hardware(app):
    client, _ = app
    cfg = H.HardwareConfig(receiver_mode="physical_esp32", output="legacy_led").model_dump(mode="json")
    v = client.post("/api/hardware/validate", json=cfg, headers=HDR).json()
    combos = {c["id"]: c for c in v["capabilities"]["combinations"]}
    assert set(combos) == set("ABCDEF") and combos["A"]["status"] == "available"
    assert combos["C"]["status"] == "requires_configuration" and combos["C"]["selected"]
    assert combos["F"]["status"] == "requires_hardware"
    assert all("connected" != c["status"] for c in combos.values())
    cfg2 = H.HardwareConfig(receiver_mode="physical_esp32", output="legacy_led", serial={"port": "COM250"})
    combos = {c["id"]: c for c in client.post("/api/hardware/validate", json=cfg2.model_dump(mode="json"),
                                              headers=HDR).json()["capabilities"]["combinations"]}
    assert combos["C"]["status"] == "requires_hardware"


def test_api_physical_transport_lifecycle_over_a_loopback_endpoint(app, monkeypatch):
    client, a = app
    from medt_sim.hardware import manager as Mg

    def physical_loop(target, baud=115200, wt=0.2):  # a loop:// endpoint CLASSIFIED physical (policy stand-in)
        sink = T.SerialSink("loop://", baud, wt)
        sink.physical = True
        return sink
    monkeypatch.setattr(Mg, "parse_target", physical_loop)
    cfg = H.HardwareConfig(receiver_mode="physical_esp32", receiver_firmware="user_test_firmware_24",
                           output="direct_erm", serial={"port": "loop://"}).model_dump(mode="json")
    assert client.put("/api/hardware/active", json=cfg, headers=HDR).status_code == 200
    r = client.post("/api/hardware/transport/connect", headers=HDR, json={})
    assert r.status_code == 200 and r.json()["status"]["state"] == "connected"
    # connected: the active configuration cannot change; motor output cannot be armed without a verified shutdown
    assert client.put("/api/hardware/active", json=cfg, headers=HDR).status_code == 409
    assert client.post("/api/hardware/transport/arm", headers=HDR, json={}).status_code == 409
    caps = {c["id"]: c for c in client.get("/api/hardware").json()["capabilities"]["combinations"]}
    assert caps["C"]["status"] == "connected"
    assert client.patch("/api/comms/config", json={"profile": "experimental24"}, headers=HDR).status_code == 200
    assert client.post("/api/comms/start", headers=HDR).status_code == 200
    client.post("/api/comms/send", headers=HDR)  # not armed: refused at the transport, virtual path unaffected
    r = client.post("/api/hardware/transport/arm", headers=HDR, json={"output_shutdown_verified": True})
    assert r.status_code == 200 and r.json()["arm"]["output_shutdown_acknowledged_by_user"] is True
    rec = client.post("/api/comms/send", headers=HDR).json()
    tr = a.state.hardware.transport
    tr.flush(2)
    got = tr.sink.ser.read(64)
    assert got == bytes.fromhex(rec["wire_hex"])  # the comms runtime's encoded bytes, unchanged
    c = client.get("/api/hardware").json()["transport"]["status"]["counts"]
    assert c["refused_not_armed"] == 1 and c["written_packets"] == 1
    assert client.post("/api/comms/stop", headers=HDR).status_code == 200
    r = client.post("/api/hardware/transport/disconnect", headers=HDR, json={})
    assert r.json()["final"]["state"] == "disconnected" and a.state.comms.packet_tap is None


def test_experiment_records_and_comparisons_carry_hardware_provenance(app):
    _, a = app
    runner = a.state.experiments
    rec = runner._base("e1", ExperimentSpec(), "b", "2026-12-05T00:00:00+00:00", {"key": [0]})
    assert rec["hardware"]["config_id"] == a.state.hardware.active.config_id()
    assert rec["hardware"]["output_evidence"].startswith("modeled")
    r1 = {**rec, "id": "a", "status": "completed", "spec": {"measure_s": 10}, "input": {"reproducible": True}}
    r2 = json.loads(json.dumps(r1))
    r2.update(id="b")
    r2["hardware"]["config_id"] = "other"
    cmp = compare([r1, r2])
    assert any("not enforced" in w for w in cmp["warnings"])
    assert {c["field"] for c in cmp["conditions"]} >= {"hardware", "cv_threads_applied", "execution", "output"}


def test_listening_runner_waits_for_its_bridge_and_bridge_survives_an_early_proxy_close(tmp_path):
    """Docker Desktop's port proxy accepts before the container listens, then closes: the bridge reconnects, and the
    listening runner waits (bounded) for its peer before the workload starts, so no start-up packet is dropped."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    sport, got, th, srv = _collector()
    out = tmp_path / "dep.json"

    class A:
        serial, baud, profile, arm, duration_s = f"socket://127.0.0.1:{sport}", 115200, "legacy16", True, 20
        connect, listen = f"127.0.0.1:{port}", None
    proxy = socket.create_server(("127.0.0.1", port))  # plays the proxy: accept once and close at once
    res = {}

    def bridge_side():
        res["b"] = bridge.run_serial(A, threading.Event())
    tb = threading.Thread(target=bridge_side, daemon=True)
    tb.start()
    c, _ = proxy.accept()
    c.close()
    proxy.close()
    rc = deploy.main(["--target", f"tcp-listen:127.0.0.1:{port}", "--profile", "legacy16", "--duration-s", "1.5",
                      "--arm", "--wait-peer-s", "15", "--out", str(out)])
    tb.join(30)
    th.join(5)
    srv.close()
    r = json.loads(out.read_text())
    assert rc == 0 and r["peer_wait"]["peer"] and r["transport"]["counts"]["no_peer"] == 0
    assert res["b"]["rx"]["reconnects"] >= 1
    fs = [f for f in bytes(got).split(b"\x00") if f]
    assert len(fs) == r["transport"]["counts"]["written_packets"] > 0
    assert all(v1.decode_frame(f, expected_patches=16).accepted for f in fs)
