"""Phase 3.1 remediation: B-02 (receiver delivery/application timing) and B-03 (continuous worker ownership).

All delivery tests are deterministic: virtual time advances exactly one send period per tick (send_once /
advance_once), independent of host timing. Concurrency tests use events/barriers, not sleeps.
"""
import threading

import pytest

from medt_sim.comms import native_host
from medt_sim.comms.runtime import CommsBusy, CommsEngine, CommsStopTimeout

from conftest import wait_for

DELAY = 1_000_000  # Codex reproduction: 1 s delivery delay at 20 Hz
NATIVE_INITIAL = None


def native_or_skip():
    exe, why = native_host.find_executable()
    if exe is None:
        pytest.skip(f"native host unavailable: {why}")


@pytest.fixture
def ce():
    e = CommsEngine(join_timeout_s=0.5, ipc_timeout_s=1.0)
    yield e
    e._test_hooks.clear()
    try:
        e.shutdown()
    except Exception:
        pass


def start(ce, profile, **uart):
    if profile == "legacy16":
        native_or_skip()
    ce.update_config({"profile": profile, "pattern": "fill", "state": 10, "uart": {"delivery_delay_us": 0, **uart}})
    return ce.start()


def rec(ce, s, seq):
    return ce.packet(s.id, seq)


def receiver_applied(s):
    if s.host is None:
        return s.receiver.applied_frames
    return s.receiver.last is not None and s.receiver.last["depth"] == [100] * 16


# ------------------------------------------------------------------------------------------- B-02
@pytest.mark.parametrize("profile,nbytes", [("legacy16", 15), ("experimental24", 19)])
def test_b02_one_second_delay_reproduction(ce, profile, nbytes):
    s = start(ce, profile, delivery_delay_us=DELAY)
    r = ce.send_once()  # tick (0, 50 000]
    assert r["result"] is None and r["stage"] == "queued" and not receiver_applied(s)
    assert s.vt_us == 50_000 and ce.snapshot()["fifo_bytes"] == nbytes and ce.snapshot()["in_flight"] == 1
    end = DELAY + nbytes * 10_000_000 / 115200  # exact scheduled delivery of the last byte
    for _ in range(19):  # up to vt = 1 000 000: still before the first bit
        ce.advance_once()
        assert rec(ce, s, 0)["stage"] == "queued" and not receiver_applied(s)
    assert s.vt_us == 1_000_000
    ce.advance_once()  # (1 000 000, 1 050 000] contains the delivery
    p = rec(ce, s, 0)
    assert p["result"] == "accepted" and p["stage"] == "applied" and p["vt_delivered_us"] == int(-(-end // 1))
    assert receiver_applied(s)
    if profile == "experimental24":
        assert p["vt_receiver_us"] == pytest.approx(end) and p["receiver_time_basis"] == "exact_delimiter_arrival"
    else:
        fw_now = s.receiver.last["now_us"]
        assert p["reason_basis"] == "firmware_observed" and p["vt_applied_us"] == fw_now >= 1_050_000 > p["vt_delivered_us"]


@pytest.mark.parametrize("profile", ["legacy16", "experimental24"])
def test_b02_partial_delivery_is_not_applied(ce, profile):
    s = start(ce, profile, baud=1200)  # 8333.3 us per byte: 6 bytes arrive per 50 ms tick
    n = 15 if profile == "legacy16" else 19
    ce.send_once()
    p = rec(ce, s, 0)
    assert p["stage"] == "transmitting" and p["result"] is None and not receiver_applied(s)
    assert ce.snapshot()["counts"]["bytes_delivered"] == 6
    ticks = 1
    while (ticks + 1) * 6 < n:  # every tick that still leaves bytes outstanding: partial, never applied
        ce.advance_once()
        ticks += 1
        assert rec(ce, s, 0)["stage"] == "transmitting" and not receiver_applied(s)
        assert ce.snapshot()["counts"]["bytes_delivered"] == 6 * ticks
    ce.advance_once()
    assert rec(ce, s, 0)["result"] == "accepted" and receiver_applied(s)


def test_b02_native_consumption_time_is_the_firmware_clock(ce):
    """A frame whose last byte arrives exactly at the tick horizon (49 999.08 us -> readable from 50 000 us).
    The sketch also calls receiveDepthData() inside its row multiplex loop (sketch line 179), and RUN finishes the
    loop() in progress, so the firmware reads the byte after the horizon but never before its arrival. The decode
    and application times are therefore the firmware's own clock at the end of the window, not the horizon."""
    s = start(ce, "legacy16", delivery_delay_us=48_697)
    ce.send_once()
    p = rec(ce, s, 0)
    fw_now = s.receiver.last["now_us"]
    assert p["vt_delivered_us"] == 50_000 and fw_now > 50_000
    assert p["result"] == "accepted" and p["vt_receiver_us"] == p["vt_applied_us"] == fw_now
    assert p["receiver_time_basis"] == "firmware_consumed_by_window_end"


def test_b02_native_awaiting_until_firmware_consumes(ce, monkeypatch):
    """If the firmware has not read the delimiter yet (rx_pending > 0), the packet is delivered but not decoded."""
    s = start(ce, "legacy16")
    real_run = s.receiver.run_until

    def run_without_consuming(until):  # report the firmware still holding the bytes (no RUN issued)
        out = s.host.state()
        s.receiver.last = out
        return out

    monkeypatch.setattr(s.receiver, "run_until", run_without_consuming)
    ce.send_once()
    p = rec(ce, s, 0)
    assert p["stage"] == "delivered" and p["result"] is None and ce.snapshot()["awaiting_receiver"] == 1
    monkeypatch.setattr(s.receiver, "run_until", real_run)
    ce.advance_once()
    assert rec(ce, s, 0)["result"] == "accepted" and ce.snapshot()["awaiting_receiver"] == 0


@pytest.mark.parametrize("profile", ["legacy16", "experimental24"])
def test_b02_multiple_queued_packets_apply_in_order(ce, profile):
    s = start(ce, profile, delivery_delay_us=DELAY)
    ce.update_config({"pattern": "sequential"})
    for _ in range(3):
        ce.send_once()
    snap = ce.snapshot()
    assert snap["in_flight"] == 3 and all(rec(ce, s, i)["result"] is None for i in range(3))
    while rec(ce, s, 2)["result"] is None:
        ce.advance_once()
        if s.vt_us > 2 * DELAY:
            pytest.fail("never delivered")
    starts = [rec(ce, s, i)["vt_tx_start_us"] for i in range(3)]
    assert starts == sorted(starts) and all(rec(ce, s, i)["result"] == "accepted" for i in range(3))
    assert ce.snapshot()["last_applied_seq"] == 2


@pytest.mark.parametrize("profile", ["legacy16", "experimental24"])
def test_b02_back_to_back_ordering(ce, profile):
    s = start(ce, profile, baud=1200, fifo_bytes=4096)  # frames longer than a tick queue behind each other
    for _ in range(4):
        ce.send_once()
    r = [rec(ce, s, i) for i in range(4)]
    for a, b in zip(r, r[1:]):
        assert b["vt_tx_start_us"] == pytest.approx(a["vt_rx_complete_us"])
    for _ in range(20):
        ce.advance_once()
    assert [rec(ce, s, i)["result"] for i in range(4)] == ["accepted"] * 4
    d = [rec(ce, s, i)["vt_delivered_us"] for i in range(4)]
    assert d == sorted(d)


@pytest.mark.parametrize("profile", ["legacy16", "experimental24"])
def test_b02_rejection_only_after_actual_delivery(ce, profile):
    s = start(ce, profile, delivery_delay_us=DELAY, corrupt_probability=1.0, seed=3)
    ce.send_once()
    assert rec(ce, s, 0)["result"] is None
    for _ in range(19):
        ce.advance_once()
        assert rec(ce, s, 0)["result"] is None
    for _ in range(2):
        ce.advance_once()
    assert rec(ce, s, 0)["result"] in ("rejected", "incomplete") and rec(ce, s, 0)["vt_delivered_us"] > DELAY
    assert not receiver_applied(s)


@pytest.mark.parametrize("profile", ["legacy16", "experimental24"])
def test_b02_stop_with_bytes_in_fifo(ce, profile):
    s = start(ce, profile, delivery_delay_us=DELAY)
    ce.send_once()
    ce.stop()
    p = rec(ce, s, 0)
    assert p["result"] == "not_delivered" and p["stage"] == "abandoned"
    assert s.counts["abandoned"] == 1 and s.counts["delivered"] == 0 and not receiver_applied(s)
    assert ce.snapshot()["output"] is None


@pytest.mark.parametrize("profile", ["legacy16", "experimental24"])
def test_b02_replacement_with_pending_packets(ce, profile):
    s1 = start(ce, profile, delivery_delay_us=DELAY)
    for _ in range(3):
        ce.send_once()
    ce.stop()
    s2 = ce.start()
    assert s2.id != s1.id and s2.uart is not s1.uart and s2.receiver is not s1.receiver
    for _ in range(25):  # the new session's timeline never delivers the old session's bytes
        ce.advance_once()
    assert s2.counts["bytes_delivered"] == 0 and not receiver_applied(s2)
    assert all(rec(ce, s1, i) is None or rec(ce, s1, i)["result"] == "not_delivered" for i in range(3))


def test_b02_continuous_with_delay_never_applies_early(ce):
    s = start(ce, "experimental24", delivery_delay_us=200_000)
    ce.set_continuous(True)
    assert wait_for(lambda: s.counts["applied"] >= 3, 10)
    ce.set_continuous(False)
    hist = list(s.history)
    for p in hist:
        if p["result"] == "accepted":
            assert p["vt_applied_us"] >= p["vt_enqueue_us"] + 200_000 + 19 * 10_000_000 / 115200
    pending = [p for p in hist if p["result"] is None]
    assert pending and all(p["vt_enqueue_us"] > s.vt_us - 200_000 - 50_000 for p in pending)


@pytest.mark.parametrize("profile", ["legacy16", "experimental24"])
def test_b02_counters_are_distinct_and_consistent(ce, profile):
    s = start(ce, profile, delivery_delay_us=120_000)
    for i in range(12):
        ce.send_once() if i < 6 else ce.advance_once()
        c, snap = s.counts, ce.snapshot()
        assert c["generated"] == c["enqueued"] + c["dropped"] + c["overflow"]
        assert c["enqueued"] == c["delivered"] + snap["in_flight"]
        assert c["delivered"] == c["accepted"] + c["rejected"] + c["incomplete"] + snap["awaiting_receiver"]
        assert c["applied"] <= c["accepted"]
        queued = [p for p in s.history if p["stage"] in ("queued", "transmitting")]
        assert len(queued) == snap["in_flight"]
    assert c["delivered"] == c["accepted"] == c["applied"] == 6 and c["bytes_enqueued"] == c["bytes_delivered"]


# ------------------------------------------------------------------------------------------- B-03
def comms_threads(s):
    return [t for t in threading.enumerate() if t.name.startswith(f"comms-tx-{s.id[:8]}") and t.is_alive()]


def test_b03_on_starts_exactly_one_worker_and_is_idempotent(ce):
    s = start(ce, "experimental24")
    for _ in range(3):
        ce.set_continuous(True)
    assert len(s.workers) == 1 and len(comms_threads(s)) == 1 and s.continuous
    ce.set_continuous(False)
    ce.set_continuous(False)
    assert s.workers == [] and comms_threads(s) == [] and not s.continuous


def test_b03_off_stops_generation(ce):
    s = start(ce, "experimental24")
    ce.set_continuous(True)
    w = s.workers[0]
    assert wait_for(lambda: s.counts["generated"] >= 3, 5)
    ce.set_continuous(False)
    assert not w.alive and w.state == "exited"
    n = s.counts["generated"]
    ce.advance_once()  # the session is idle and owns no worker; only explicit calls tick
    assert s.counts["generated"] == n


def test_b03_off_then_on_never_overlaps(ce):
    s = start(ce, "experimental24")
    ce.set_continuous(True)
    w1 = s.workers[0]
    ce.set_continuous(False)
    ce.set_continuous(True)
    w2 = s.workers[0]
    assert w2.id == w1.id + 1 and not w1.alive and len(comms_threads(s)) == 1
    ce.set_continuous(False)


def test_b03_blocked_ipc_reproduction(ce):
    """Codex: hold the worker before native IPC, Off, On, release -> previously two workers generated packets."""
    s = start(ce, "legacy16")
    gate, reached = threading.Event(), threading.Event()
    calls = {"n": 0}

    def hook():
        calls["n"] += 1
        if calls["n"] == 1:
            reached.set()
            gate.wait(10)

    ce._test_hooks["comms_before_ipc"] = hook
    ce.set_continuous(True)
    w1 = s.workers[0]
    assert reached.wait(5)
    with pytest.raises(CommsStopTimeout, match=r"worker\(s\) \[1\].*retiring"):
        ce.set_continuous(False)
    assert w1.state == "retiring" and w1.alive and s.workers == [w1]
    snap = ce.snapshot()["session"]
    assert [{k: x[k] for k in ("id", "state", "alive")} for x in snap["workers"]] == [{"id": 1, "state": "retiring", "alive": True}]
    assert snap["continuous"] is False
    with pytest.raises(CommsBusy, match="still retiring"):
        ce.set_continuous(True)
    with pytest.raises(CommsBusy):
        ce.send_once()
    generated = s.counts["generated"]
    gate.set()
    assert wait_for(lambda: not w1.alive, 5)
    assert s.counts["generated"] == generated  # the cancelled worker generated nothing after release
    # Phase 3.2: the dead worker stays owned until a lifecycle operation confirms termination and reaps it
    assert comms_threads(s) == [] and s.workers == [w1] and not s.continuous
    ce.set_continuous(True)
    assert [w.id for w in s.workers] == [2] and len(comms_threads(s)) == 1
    ce.set_continuous(False)
    seqs = [p["packet_seq"] for p in s.history]
    assert seqs == list(range(len(seqs)))


def test_b03_worker_exception_cleans_up_ownership(ce):
    s = start(ce, "legacy16")
    ce.set_continuous(True)
    w = s.workers[0]
    assert wait_for(lambda: s.counts["generated"] >= 2, 5)
    s.host.proc.kill()
    assert wait_for(lambda: not w.alive, 5)
    assert w.body_done and w.error and s.state == "error" and s.workers == [w]  # owned until reaped
    ce.stop()
    assert ce.session is None and w.state == "exited" and s.workers == [] and s.host.proc.poll() is not None


def test_b03_stop_retires_all_workers_and_replacement_inherits_none(ce):
    s = start(ce, "experimental24")
    ce.set_continuous(True)
    w = s.workers[0]
    ce.stop()
    assert not w.alive and s.workers == [] and comms_threads(s) == []
    s2 = ce.start()
    assert s2.workers == [] and not s2.continuous and comms_threads(s) == []


def test_b03_concurrent_controls_never_overlap_or_duplicate(ce):
    s = start(ce, "experimental24")
    active = {"n": 0, "max": 0}
    lock = threading.Lock()
    real = ce._continuous_loop

    def tracked(sess, w):
        with lock:
            active["n"] += 1
            active["max"] = max(active["max"], active["n"])
        try:
            real(sess, w)
        finally:
            with lock:
                active["n"] -= 1

    ce._continuous_loop = tracked
    barrier = threading.Barrier(4)
    errors = []

    def toggler(k):
        barrier.wait()
        for i in range(25):
            try:
                ce.set_continuous((i + k) % 2 == 0)
            except (CommsBusy, CommsStopTimeout):
                pass
            except Exception as e:  # anything else is a bug
                errors.append(e)

    ts = [threading.Thread(target=toggler, args=(k,)) for k in range(4)]
    for t in ts:
        t.start()
    for t in ts:
        t.join(30)
    ce.set_continuous(False)
    assert not errors and active["max"] <= 1 and active["n"] == 0 and s.workers == []
    seqs = [p["packet_seq"] for p in s.history]
    assert len(seqs) == len(set(seqs)) and seqs == sorted(seqs)


def test_api_advance_and_busy_mapping():
    from fastapi.testclient import TestClient
    from medt_sim.api import create_app
    from medt_sim.engine import Engine
    e, c = Engine(), CommsEngine(join_timeout_s=0.5)
    H = {"X-MEDT-Token": "t", "Origin": "http://127.0.0.1:8765"}
    try:
        with TestClient(create_app(e, serve_frontend=False, token="t", comms=c), base_url="http://127.0.0.1:8765") as tc:
            tc.patch("/api/comms/config", json={"profile": "experimental24", "uart": {"delivery_delay_us": 60_000}}, headers=H)
            tc.post("/api/comms/start", headers=H)
            assert tc.post("/api/comms/send", headers=H).json()["result"] is None
            assert tc.post("/api/comms/advance", headers=H).json()["vt_us"] == 100_000
            sid = c.session.id
            assert tc.get(f"/api/comms/packets/{sid}/0").json()["result"] == "accepted"
            tc.post("/api/comms/continuous?on=true", headers=H)
            r = tc.post("/api/comms/send", headers=H)
            assert r.status_code == 409 and r.json()["error"] == "comms_busy"
            tc.post("/api/comms/stop", headers=H)
    finally:
        c.shutdown()
        e.shutdown()


def test_td03_profile_switch_drops_incompatible_retained_manual_states(ce):
    ce.update_config({"profile": "experimental24", "pattern": "manual", "manual_states": [0] * 24})
    ce.update_config({"pattern": "sequential"})
    new = ce.update_config({"profile": "legacy16"})  # previously 422: "legacy16 needs exactly 16 states, got 24"
    assert new.profile == "legacy16" and new.manual_states is None
    ce.update_config({"profile": "experimental24", "pattern": "manual", "manual_states": [0] * 24})
    with pytest.raises(Exception, match="16 states"):
        ce.update_config({"profile": "legacy16"})  # manual pattern: the mismatch stays explicit
