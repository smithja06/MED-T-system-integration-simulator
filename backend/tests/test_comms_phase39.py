"""Phase 3.9: complete IPC framing, recoverable (exactly-once) transport accounting, unique packet outcomes, snapshot
integrity and Snapshot/Advance coherence. Real native children and real pipes where it matters (a physical-pipe
proxy around the authentic host); the reader is also exercised directly over scripted text streams. No sleeps for
correctness (events, joins and hooks only)."""
import io
import json
import math
import random
import sys
import threading
from pathlib import Path

import pytest

from medt_sim.comms import native_host
from medt_sim.comms.native_host import (MAX_REPLY_CHARS, NativeFirmwareHost, NativeHostError, NativeProtocolError,
                                        _OVERSIZE, _TRUNCATED, _UNDECODABLE, _Reader)
from medt_sim.comms.runtime import CommsAccountingError, CommsAccountingOutstanding, CommsEngine

from conftest import wait_for

PROXY = Path(__file__).resolve().parents[2] / "scripts" / "fw_ipc_proxy.py"
PIPES = ("stdin", "stdout", "stderr")
TERMINAL = ("rejected", "accepted", "accepted_not_observed", "incomplete", "native_host_failed", "receiver_failed",
            "receiver_unresolved", "not_delivered", "dropped", "overflow")


def native_or_skip():
    if native_host.find_executable()[0] is None:
        pytest.skip("native host unavailable")


def released(h):
    p = h.proc
    return p.poll() is not None and all(getattr(p, n).closed for n in PIPES) and h.released


@pytest.fixture
def eng():
    engines = []

    def make(**cfg):
        e = CommsEngine(join_timeout_s=1.0, ipc_timeout_s=1.0, close_grace_s=0.5)
        engines.append(e)
        if cfg:
            e.update_config(cfg)
        return e

    yield make
    for e in engines:
        for _ in range(3):
            try:
                e.stop()
                break
            except Exception:
                pass
        r = e.shutdown()
        assert r["released"], r
    assert [t.name for t in threading.enumerate() if t.name.startswith(("fw-", "comms-tx-"))] == []


def via_proxy(monkeypatch, mode):
    native_or_skip()
    real = native_host.subprocess.Popen

    def popen(args, *a, **k):
        if args and str(args[0]).endswith(("medt_fw_host.exe", "medt_fw_host")):
            args = [sys.executable, str(PROXY), mode, str(args[0])]
        return real(args, *a, **k)
    monkeypatch.setattr(native_host.subprocess, "Popen", popen)


def conserved(s):
    """Transport conservation + packet-outcome uniqueness + receiver causality for the session's history."""
    c, hist = s.counts, list(s.history)
    assert c["delivered"] == s.uart.frames_delivered and c["bytes_delivered"] == s.uart.bytes_delivered
    assert s.accounted == s.uart.events_issued - len([a for a in s.uart.unacknowledged() if a.seq >= s.accounted])
    by = lambda *rs: sum(1 for r in hist if r["result"] in rs)  # noqa: E731
    assert c["rejected"] == by("rejected")
    assert c["accepted"] == by("accepted", "accepted_not_observed")
    assert c["applied"] == sum(1 for r in hist if r["applied"] is True)
    assert c["incomplete"] == by("incomplete")
    assert c["unresolved"] == by("receiver_unresolved")
    assert c["applied"] <= c["accepted"] <= c["delivered"]
    for r in hist:
        assert r["result"] is None or r["result"] in TERMINAL, r["result"]
        if r["result"] in ("rejected", "accepted", "accepted_not_observed", "receiver_unresolved"):
            assert r["vt_delivered_us"] is not None or r["receiver_events"], r  # never before delivery evidence
        if r["applied"]:
            # vt_delivered_us is the first integer microsecond of the last byte's arrival (ceil); experimental
            # application happens at that byte's EXACT arrival, so compare on the same (integer) basis
            assert r["vt_delivered_us"] is not None and math.ceil(r["vt_applied_us"]) >= r["vt_delivered_us"]
            assert r["receiver_events"] and any(ev["accepted"] for ev in r["receiver_events"])
        if r["result"] == "not_delivered":
            assert r["vt_delivered_us"] is None
        for ev in r["receiver_events"]:
            assert ev["delivery_event"] < s.accounted


# ============================================================================================ A: physical-pipe truncation
def test_a_truncated_run_reply_through_a_physical_pipe(eng, monkeypatch):
    via_proxy(monkeypatch, "truncate-run")
    e = eng(profile="legacy16", pattern="fill", state=10)
    s = e.start()
    h = s.host
    with pytest.raises(NativeProtocolError, match="truncated: EOF before the message terminator"):
        e.send_once()
    rec = s.history[0]
    assert rec["applied"] is None and rec["result"] == "native_host_failed" and rec["vt_applied_us"] is None
    assert rec["stage"] == "delivered" and s.counts["delivered"] == 1 and s.counts["applied"] == 0  # transport kept
    assert h.failed and s.state == "error" and h._model.now == 0  # last confirmed firmware state preserved
    with pytest.raises(NativeHostError):
        h.run(100_000)
    with pytest.raises(RuntimeError, match="no running comms session"):
        e.send_once()
    e.stop()
    assert e.session is None and released(h)
    monkeypatch.undo()
    e.update_config({"profile": "legacy16"})
    s2 = e.start()  # replacement host over plain pipes
    assert e.send_once()["result"] == "accepted" and s2.host is not h


def test_a_complete_reply_then_child_exit_keeps_the_completed_operation(eng, monkeypatch):
    via_proxy(monkeypatch, "exit-after-run")
    e = eng(profile="legacy16", pattern="fill", state=10)
    s = e.start()
    r = e.send_once()  # the complete RUN reply arrived before EOF: a genuinely completed operation
    assert r["result"] == "accepted" and r["vt_applied_us"] == 52_000
    s.host.readers["stdout"].thread.join(5)
    assert s.state == "error" and "output ended unexpectedly" in s.error  # never advertised as healthy afterwards
    assert s.history[0]["result"] == "accepted" and s.counts["applied"] == 1  # history not erased
    assert e.snapshot()["output"] is None
    with pytest.raises(RuntimeError):
        e.advance_once()
    e.stop()
    assert released(s.host)


def test_a_crlf_framing_over_a_physical_pipe(eng, monkeypatch):
    via_proxy(monkeypatch, "crlf")
    e = eng(profile="legacy16", pattern="fill", state=10)
    s = e.start()
    for _ in range(3):
        assert e.send_once()["result"] == "accepted"
    assert s.state == "running" and s.host.failed is None


# ============================================================================================ B: framing matrix
def reader_over(data, closing=False):
    """Run the REAL stdout reader over a scripted stream configured exactly like the Popen stdout (strict UTF-8,
    Phase 3.10 newline="\\n": lines end only at LF and keep their actual terminator)."""
    h = NativeFirmwareHost(Path("unused"), owner="t39-reader", timeout_s=0.5)

    class P:
        stdout = io.TextIOWrapper(io.BytesIO(data.encode() if isinstance(data, str) else data), encoding="utf-8",
                                  errors="strict", newline="\n")
    h.proc = P
    h.readers["stdout"] = _Reader("stdout", threading.Thread(target=lambda: None))
    if closing:
        h._closing.set()
    h._read_stdout()
    items = []
    while not h._replies.empty():
        items.append(h._replies.get_nowait())
    return h, items


FRAMES = {  # Phase 3.10: the reader publishes the validated frame CONTENT (terminator removed)
    "LF": ('{"a":1}\n', ['{"a":1}', None]),
    "CRLF": ('{"a":1}\r\n', ['{"a":1}', None]),
    "exact maximum content": ("x" * MAX_REPLY_CHARS + "\n", ["x" * MAX_REPLY_CHARS, None]),
    "exact maximum content, CRLF": ("x" * MAX_REPLY_CHARS + "\r\n", ["x" * MAX_REPLY_CHARS, None]),
    "one character over": ("x" * (MAX_REPLY_CHARS + 1) + "\n", [_OVERSIZE, None]),
    "one character over, CRLF": ("x" * (MAX_REPLY_CHARS + 1) + "\r\n", [_OVERSIZE, None]),
    "far over, then a valid frame": ("y" * (5 * MAX_REPLY_CHARS) + '\n{"b":2}\n', [_OVERSIZE, '{"b":2}', None]),
    "unterminated valid JSON": ('{"ok":true,"cmd":"run"}', [_TRUNCATED, None]),
    "unterminated malformed JSON": ('{"ok":tr', [_TRUNCATED, None]),
    "complete then partial": ('{"a":1}\n{"b"', ['{"a":1}', _TRUNCATED, None]),
    "empty EOF": ("", [None]),
}


@pytest.mark.parametrize("name", list(FRAMES))
def test_b_framing_matrix_reader(name):
    text, expected = FRAMES[name]
    h, items = reader_over(text)
    assert items == expected
    assert h.failed is not None  # every EOF outside cleanup fails the host (no further reply is possible)
    if _TRUNCATED in expected:
        assert "truncated" in h.failed


def test_b_cleanup_time_eof_is_normal():
    h, items = reader_over('{"a":1}\n', closing=True)
    assert items == ['{"a":1}', None] and h.failed is None


@pytest.mark.parametrize("marker,match", [(_TRUNCATED, "truncated"), (_OVERSIZE, "exceeds"),
                                          (_UNDECODABLE, "not valid UTF-8")])
def test_b_markers_fail_closed_for_requests_and_startup(marker, match):
    h = NativeFirmwareHost(Path("unused"), owner="t39-m", timeout_s=0.5)
    h._replies.put(marker)
    with pytest.raises(NativeProtocolError, match=match):
        h._wait_reply()
    assert h.failed
    h2 = NativeFirmwareHost(Path("unused"), owner="t39-m2", timeout_s=0.5)
    h2._replies.put(marker)
    with pytest.raises(NativeHostError, match="malformed startup handshake"):
        h2.handshake()  # a truncated / oversized READY never starts a session


def test_b_oversized_open_line_is_reported_immediately_with_bounded_reads():
    """The OVERSIZE marker is published as soon as the bound is exceeded, while the line is still open (no
    terminator yet), so a pending request fails at once instead of at its timeout. Reads stay bounded."""
    gate, sizes = threading.Event(), []

    class Stream:
        def __init__(self):
            self.n = 0

        def readline(self, limit):
            sizes.append(limit)
            self.n += 1
            if self.n == 1:
                return "z" * limit  # over the bound, no terminator
            gate.wait(10)  # the line stays open until the test releases it
            return "" if self.n > 2 else "tail\n"

    h = NativeFirmwareHost(Path("unused"), owner="t39-open", timeout_s=2.0)

    class P:
        stdout = Stream()
    h.proc = P
    h.readers["stdout"] = _Reader("stdout", threading.Thread(target=h._read_stdout, daemon=True))
    h.readers["stdout"].thread.start()
    h.readers["stdout"].started = True
    with pytest.raises(NativeProtocolError, match="exceeds"):
        h._wait_reply()  # immediately: the line has not ended
    assert h.readers["stdout"].thread.is_alive()  # the reader still owns the open stream
    gate.set()
    h.readers["stdout"].thread.join(5)
    assert not h.readers["stdout"].thread.is_alive() and set(sizes) == {MAX_REPLY_CHARS + 2}


def test_b_eof_while_idle_fails_host_and_halts_session(eng):
    native_or_skip()
    e = eng(profile="legacy16", pattern="fill", state=10)
    s = e.start()
    e.send_once()
    s.host.proc.kill()
    s.host.proc.wait(5)
    s.host.readers["stdout"].thread.join(5)
    snap = e.snapshot()
    assert snap["state"] == "error" and snap["native_host"]["failed"] and snap["output"] is None
    assert s.history[0]["result"] == "accepted"  # completed history preserved
    e.stop()
    assert released(s.host)


# ============================================================================================ C/E: accounting handoff
def inject_on_entry(e, times=1):
    real, n = e._on_arrivals, {"k": 0}

    def flaky(s, arrivals):
        if n["k"] < times:
            n["k"] += 1
            raise RuntimeError("injected failure on entry to transport accounting")
        return real(s, arrivals)
    e._on_arrivals = flaky
    return n


@pytest.mark.parametrize("profile", ["legacy16", "experimental24"])
@pytest.mark.parametrize("mode", ["manual", "continuous"])
def test_c_accounting_handoff_failure_is_reconciled_and_halts(eng, profile, mode):
    if profile == "legacy16":
        native_or_skip()
    e = eng(profile=profile, pattern="fill", state=10)
    s = e.start()
    inject_on_entry(e)
    if mode == "manual":
        with pytest.raises(CommsAccountingError, match="reconciled exactly once"):
            e.send_once()
    else:
        e.set_continuous(True)
        w = s.workers[0]
        w.thread.join(5)
        assert "transport accounting failed" in (w.error or "")
    bytes_per = 15 if profile == "legacy16" else 19
    assert s.uart.frames_delivered == s.counts["delivered"] == 1  # nothing lost ...
    assert s.counts["bytes_delivered"] == s.uart.bytes_delivered == bytes_per  # ... and nothing twice
    assert s.uart.unacknowledged() == () and s.accounted == bytes_per
    rec = s.history[0]
    assert rec["vt_delivered_us"] is not None and rec["result"] == "receiver_unresolved" and rec["applied"] is None
    assert s.state == "error" and "transport accounting failed" in s.error  # never silently healthy
    snap = e.snapshot()
    assert snap["state"] == "error" and snap["transport_events_outstanding"] == 0
    for op in (e.send_once, e.advance_once):
        with pytest.raises(RuntimeError):
            op()
    if mode == "continuous":
        e.set_continuous(False)
    e.stop()
    assert s.history[0]["result"] == "receiver_unresolved"  # Stop never turns a delivery into not_delivered
    assert s.counts["abandoned"] == 0
    conserved(s)
    e.__dict__.pop("_on_arrivals", None)
    e.update_config({"profile": profile})
    e.start()
    assert e.send_once()["result"] == "accepted"  # replacement session


def test_e_unreconciled_obligations_are_retained_and_reconciled_by_stop(eng):
    e = eng(profile="experimental24", pattern="fill", state=10)
    s = e.start()
    e.send_once()
    inject_on_entry(e, times=2)  # the tick's attempt AND its immediate reconciliation fail
    with pytest.raises(CommsAccountingError, match="remain outstanding"):
        e.send_once()
    assert s.counts["delivered"] == 1 and s.uart.frames_delivered == 2  # the second delivery is owned, not lost
    assert e.snapshot()["transport_events_outstanding"] == 19
    rec = s.history[1]
    assert rec["result"] is None and rec["vt_delivered_us"] is None  # not yet accounted: no fabricated outcome
    e.stop()  # reconciles the retained events first (the injection is spent)
    assert s.counts["delivered"] == 2 and s.uart.unacknowledged() == ()
    assert rec["vt_delivered_us"] is not None and rec["result"] == "receiver_unresolved"
    conserved(s)


def test_e_stop_with_permanently_failing_accounting_never_reports_not_delivered(eng):
    e = eng(profile="experimental24", pattern="fill", state=10)
    s = e.start()
    n = inject_on_entry(e, times=10**9)
    with pytest.raises(CommsAccountingError):
        e.send_once()
    # Phase 3.10 (supersedes the 3.9 TD-09 policy): physical release does not retire a session that still owns
    # unaccounted delivery events; it stays current in "unreconciled" until a Stop can reconcile them.
    with pytest.raises(CommsAccountingOutstanding):
        e.stop()
    assert e.session is s and s.state == "unreconciled" and any("remain outstanding" in x for x in s.cleanup_errors)
    rec = s.history[0]
    assert rec["result"] == "receiver_unresolved" and rec["vt_delivered_us"] is None
    assert len(s.uart.unacknowledged()) == 19  # still owned by the current session's UART journal
    n["k"] = 10**9  # the fault clears
    e.stop()
    assert e.session is None and s.state == "stopped" and rec["vt_delivered_us"] is not None


# ============================================================================================ D: partial accounting
def test_d_partial_accounting_failure_resumes_without_loss_or_duplication(eng):
    def run(fail_at):
        e = eng(profile="experimental24", pattern="fill", state=10, uart={"delivery_delay_us": 40_000})
        s = e.start()
        for _ in range(3):  # three packets whose bytes all arrive within ONE later advancement
            e._generate(s, s.cfg, s.vt_us, 0)
        if fail_at is not None:  # Phase 3.10: inject while the batch is being prepared, at its fail_at-th event
            n = {"k": 0}

            def flaky(a):
                n["k"] += 1
                if n["k"] == fail_at:
                    raise RuntimeError("injected while earlier events of the batch were already prepared")
            e._test_hooks["acct_prepare_event"] = flaky
            with pytest.raises(CommsAccountingError, match="reconciled exactly once"):
                e.advance_once()
        else:
            e.advance_once()
        return e, s

    control_e, control = run(None)
    for fail_at in (2, 20, 57):  # after the first event, mid-packet-2, the very last event
        e, s = run(fail_at)
        assert s.counts["bytes_delivered"] == control.counts["bytes_delivered"] == 57
        assert s.counts["delivered"] == control.counts["delivered"] == 3
        assert [r["vt_delivered_us"] for r in s.history] == [r["vt_delivered_us"] for r in control.history]
        assert [r["packet_seq"] for r in s.history] == [0, 1, 2] and s.accounted == 57
        assert s.state == "error"
        e.stop()
        conserved(s)


# ============================================================================================ F/G: unique outcomes
def test_f_experimental_corruption_seed_23_is_one_rejection(eng):
    e = eng(profile="experimental24", pattern="fill", state=10, uart={"corrupt_probability": 1.0, "seed": 23})
    s = e.start()
    r = e.send_once()
    assert s.counts["delivered"] == 1 and s.counts["rejected"] == 1
    assert s.counts["accepted"] == s.counts["applied"] == 0
    assert r["result"] == "rejected" and r["reason"] == "length: shorter than header + CRC"  # first = primary
    assert [ev["reason"] for ev in r["receiver_events"]] == ["length: shorter than header + CRC", "version: 24 != 1"]
    assert all(ev["basis"] == "receiver" for ev in r["receiver_events"])
    assert len({ev["delivery_event"] for ev in r["receiver_events"]}) == 2
    conserved(s)


def test_f_decoder_events_of_one_packet_split_across_ticks(eng):
    """The embedded delimiter arrives in one advancement, the real one in the next: still one packet outcome."""
    probe = eng(profile="experimental24", pattern="fill", state=10, uart={"corrupt_probability": 1.0, "seed": 23})
    ps = probe.start()
    probe.send_once()
    first = ps.history[0]["receiver_events"][0]["byte_index"]
    probe.stop()
    byte_us = 10 * 1e6 / 115200
    delay = int(50_000 - (first + 1) * byte_us) - 1  # bytes 0..first arrive by 50 ms, the rest after
    e = eng(profile="experimental24", pattern="fill", state=10,
            uart={"corrupt_probability": 1.0, "seed": 23, "delivery_delay_us": delay})
    s = e.start()
    e.send_once()
    assert s.counts["rejected"] == 1 and s.counts["delivered"] == 0 and len(s.history[0]["receiver_events"]) == 1
    e.advance_once()
    rec = s.history[0]
    assert s.counts["rejected"] == 1 and s.counts["delivered"] == 1 and len(rec["receiver_events"]) == 2
    assert rec["reason"] == "length: shorter than header + CRC"
    conserved(s)


def test_g_legacy_duplicate_rejection_counts_once(eng):
    native_or_skip()
    e = eng(profile="legacy16", pattern="fill", state=10, uart={"corrupt_probability": 1.0, "seed": 94})
    s = e.start()
    r = e.send_once()
    assert s.counts["delivered"] == 1 and s.counts["rejected"] == 1 and s.counts["applied"] == 0
    assert r["result"] == "rejected" and r["reason_basis"] == "host_inferred"  # never presented as firmware-observed
    assert len(r["receiver_events"]) == 2 and all(ev["basis"] == "host_inferred" for ev in r["receiver_events"])
    out = e.snapshot()["output"]
    assert out["depth"] == [0] * 16  # the firmware applied nothing (an actual firmware observation)
    conserved(s)


def test_acceptance_supersedes_an_earlier_rejection_of_the_same_packet(eng):
    """Outcome planner unit: a packet first rejected then accepted ends in exactly one terminal counter."""
    e = eng(profile="experimental24")
    s = e.start()
    rec = {"packet_seq": 7, "result": "rejected", "receiver_events": [], "receiver_events_dropped": 0}
    s.counts["rejected"] = 1
    props = [(rec, {"result": "rejected", "reason": "crc"}, "rejected", {"rejected": 1}, False, False, {"n": 1}),
             (rec, {"result": "accepted", "reason": None, "applied": True}, "accepted", {"accepted": 1, "applied": 1},
              True, True, {"n": 2}),
             (rec, {"result": "accepted"}, "accepted", {"accepted": 1, "applied": 1}, True, True, {"n": 3})]
    commits, deltas, la, lp = e._plan_outcomes(s, props)
    assert deltas == {"rejected": -1, "accepted": 1, "applied": 1} and (la, lp) == (7, 7)
    e._commit_outcomes(s, commits, deltas, la, lp)
    assert rec["result"] == "accepted" and s.counts["rejected"] == 0 and len(rec["receiver_events"]) == 3


# ============================================================================================ H: event identity property
@pytest.mark.parametrize("profile", ["experimental24", "legacy16"])
@pytest.mark.parametrize("seed", range(5))
def test_h_receiver_event_identity_property(eng, profile, seed):
    if profile == "legacy16":
        native_or_skip()
    rng = random.Random(seed)
    e = eng(profile=profile, pattern="random", seed=seed,
            uart={"corrupt_probability": rng.choice([0.3, 1.0]), "truncate_probability": rng.choice([0.0, 0.3]),
                  "drop_probability": 0.1, "delivery_delay_us": rng.choice([0, 30_000, 70_000]), "seed": seed})
    s = e.start()
    s.wire_id = 0xFFFE  # frame-id wraparound within the run
    for i in range(40):
        if i % 7 == 3:
            s.wire_id = 5  # repeated frame ids: identity must come from packet_seq, never the wire id
        (e.send_once if rng.random() < 0.75 else e.advance_once)()
        conserved(s)
    for r in s.history:
        assert r["receiver_events_dropped"] == 0
    decoder_events = sum(len(r["receiver_events"]) for r in s.history)
    packet_outcomes = s.counts["rejected"] + s.counts["accepted"]
    assert decoder_events >= packet_outcomes  # decoder events and packet outcomes are distinct totals
    assert len({r["packet_seq"] for r in s.history}) == len(s.history)
    e.stop()
    conserved(s)
    assert all(r["result"] is not None for r in s.history)


# ============================================================================================ I: snapshot integrity
def test_i_returned_data_never_alias_runtime_state(eng):
    e = eng(profile="experimental24", pattern="fill", state=10, uart={"corrupt_probability": 1.0, "seed": 23})
    s = e.start()
    r = e.send_once()
    snap1 = e.snapshot()
    pk = e.packet(s.id, 0)
    before = json.dumps(list(s.history), sort_keys=True), json.dumps(s.last_output, sort_keys=True)
    r["states"][0] = 99
    r["receiver_events"].append({"x": 1})
    pk["receiver_events"][0]["reason"] = "tampered"
    pk["states"].clear()
    snap1["output"]["states"][0] = 99
    snap1["packets"][0]["result"] = "accepted"
    snap1["counts"]["rejected"] = 0
    snap1["session"]["worker_log"].append({"id": -1})
    assert (json.dumps(list(s.history), sort_keys=True), json.dumps(s.last_output, sort_keys=True)) == before
    snap2 = e.snapshot()
    assert snap2["counts"]["rejected"] == 1 and snap2["packets"][0]["result"] == "rejected"
    assert e.packet(s.id, 0)["receiver_events"][0]["reason"].startswith("length")


def test_i_native_output_does_not_alias_ipc_replies(eng):
    native_or_skip()
    e = eng(profile="legacy16", pattern="fill", state=10)
    s = e.start()
    e.send_once()
    out = e.snapshot()["output"]
    out["depth"][0] = 1
    out["tail"].clear()
    assert s.last_output["depth"][0] == 100 and s.receiver.last["depth"][0] == 100 and s.last_output["tail"]


# ============================================================================================ J: Snapshot/Advance
@pytest.mark.parametrize("profile", ["experimental24", "legacy16"])
def test_j_mid_tick_snapshot_is_coherent(eng, profile):
    if profile == "legacy16":
        native_or_skip()
    e = eng(profile=profile, pattern="fill", state=10, uart={"delivery_delay_us": 20_000})
    s = e.start()
    seen = []

    def take():
        snap = e.snapshot()
        hist = [e.packet(s.id, p["packet_seq"]) for p in snap["packets"]]
        seen.append((snap, hist))
    e._test_hooks["comms_after_transport"] = take
    for _ in range(4):
        e.send_once()
    for snap, hist in seen:
        vt = snap["session"]["vt_us"]
        assert all(h["vt_delivered_us"] is None or h["vt_delivered_us"] <= vt for h in hist)
        assert snap["counts"]["delivered"] == sum(1 for h in hist if h["vt_delivered_us"] is not None)
        assert snap["transport_events_outstanding"] == 0
        # FIFO occupancy evaluated at the snapshot's own time equals the undelivered bytes of the records shown
        assert snap["fifo_bytes"] == sum(h["wire_bytes"] for h in hist if h["vt_delivered_us"] is None
                                         and h["stage"] in ("queued", "transmitting"))


def test_j_snapshot_never_waits_for_native_ipc_and_stays_coherent_under_concurrency(eng):
    native_or_skip()
    e = eng(profile="legacy16", pattern="random", seed=3)
    s = e.start()
    in_ipc, done = threading.Event(), threading.Event()

    def hold():
        in_ipc.set()
        done.wait(5)
    e._test_hooks["comms_before_ipc"] = hold
    t = threading.Thread(target=e.send_once)
    t.start()
    assert in_ipc.wait(5)
    snap = e.snapshot()  # the tick holds op_lock inside IPC; the snapshot must not wait for it
    assert snap["counts"]["delivered"] == s.uart.frames_delivered and snap["session"]["vt_us"] == 50_000
    done.set()
    t.join(5)
    e._test_hooks.clear()
    errors, stop = [], threading.Event()

    def reader():
        while not stop.is_set():
            try:
                sn = e.snapshot()
                assert sn["counts"]["delivered"] <= sn["counts"]["enqueued"]
                assert sn["transport_events_outstanding"] == 0
            except Exception as ex:  # pragma: no cover - reported below
                errors.append(repr(ex))
    rt = threading.Thread(target=reader)
    rt.start()
    e.set_continuous(True)
    assert wait_for(lambda: s.ticks >= 15)
    e.set_continuous(False)
    stop.set()
    rt.join(5)
    assert errors == []
    conserved(s)
