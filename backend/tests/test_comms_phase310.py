"""Phase 3.10: communications transaction integrity and lifecycle consistency.

A  actual IPC terminators (real OS pipes and the physical-pipe proxy around the authentic native host)
B  transactional startup promotion (deterministic barriers on both sides of every boundary)
C  atomic delivery-event accounting: the fault-injection matrix, compared with an untouched control
D  ownership of outstanding accounting obligations across Stop / Shutdown / replacement Start
E  atomic enqueue publication (barriers inside and outside the transaction, recoverable enqueue failures)
P2 monotonic packet stage; mixed-frame decoder-event provenance
Shared invariants (``invariants``) are checked after every scenario instead of many near-identical tests.
No sleeps for correctness: events, joins, locks and hooks only."""
import os
import sys
import threading
from pathlib import Path

import pytest

from medt_sim.comms import native_host
from medt_sim.comms.native_host import (MAX_REPLY_CHARS, NativeFirmwareHost, NativeHostError, NativeProtocolError,
                                        _BARE_CR, _OVERSIZE, _TRUNCATED, _UNDECODABLE, _Reader)
from medt_sim.comms.runtime import (STAGE_RANK, CommsAccountingError, CommsAccountingOutstanding, CommsEngine,
                                    TransportLedger)

PROXY = Path(__file__).resolve().parents[2] / "scripts" / "fw_ipc_proxy.py"
PIPES = ("stdin", "stdout", "stderr")
TERMINAL = ("rejected", "accepted", "accepted_not_observed", "incomplete", "native_host_failed", "receiver_failed",
            "receiver_unresolved", "not_delivered", "dropped", "overflow")
BYTES = {"legacy16": 15, "experimental24": 19}


def native_or_skip():
    if native_host.find_executable()[0] is None:
        pytest.skip("native host unavailable")


def need(profile):
    if profile == "legacy16":
        native_or_skip()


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
        e._test_hooks.clear()
        for k in [k for k in e.__dict__ if k.startswith("_") and callable(e.__dict__[k])]:
            e.__dict__.pop(k)  # instance-level fault injections
        for _ in range(3):
            try:
                e.stop()
                break
            except Exception:
                pass
        r = e.shutdown()
        assert r["released"] and r["retired"], r
    assert [t.name for t in threading.enumerate() if t.name.startswith(("fw-", "comms-tx-"))] == []


def via_proxy(monkeypatch, mode):
    native_or_skip()
    real = native_host.subprocess.Popen

    def popen(args, *a, **k):
        if args and str(args[0]).endswith(("medt_fw_host.exe", "medt_fw_host")):
            args = [sys.executable, str(PROXY), mode, str(args[0])]
        return real(args, *a, **k)
    monkeypatch.setattr(native_host.subprocess, "Popen", popen)


def invariants(s):
    """Shared transaction invariants for one session (called under no lock; the session must be idle)."""
    led, uart = s.ledger, s.uart
    journal = uart.unacknowledged()
    outstanding = [a for a in journal if a.seq >= led.accounted]
    # event conservation: every genuine delivery event is committed exactly once or explicitly outstanding
    assert led.accounted + len(outstanding) == uart.events_issued
    assert [a.seq for a in outstanding] == list(range(led.accounted, uart.events_issued))
    assert led.bytes_delivered == led.accounted  # one byte per event: the cursor cannot disagree with the counters
    assert uart.bytes_delivered == uart.events_issued
    assert led.packets_delivered == uart.frames_delivered - sum(1 for a in outstanding if a.last)
    if not led.unprojected:  # projected counters equal the authoritative ledger
        assert (s.counts["bytes_delivered"], s.counts["delivered"]) == (led.bytes_delivered, led.packets_delivered)
    hist, c = list(s.history), s.counts
    by = lambda *rs: sum(1 for r in hist if r["result"] in rs)  # noqa: E731
    assert c["rejected"] == by("rejected") and c["incomplete"] == by("incomplete")
    assert c["accepted"] == by("accepted", "accepted_not_observed")
    assert c["unresolved"] == by("receiver_unresolved")
    assert c["generated"] == s.packet_seq == len({r["packet_seq"] for r in hist}) or len(hist) == 200
    for r in hist:
        assert r["result"] is None or r["result"] in TERMINAL, r["result"]
        assert r["stage"] in STAGE_RANK or r["stage"] in ("dropped", "overflow", "abandoned"), r["stage"]
        if r["result"] == "not_delivered":
            assert r["vt_delivered_us"] is None
        if r["vt_delivered_us"] is not None and r["stage"] in STAGE_RANK:
            assert STAGE_RANK[r["stage"]] >= STAGE_RANK["delivered"]  # transport progress never hidden ...
        if r["result"] in ("rejected", "accepted", "accepted_not_observed"):
            assert r["stage"] in ("decoded", "applied")  # ... and a receiver stage never erased by it
        for ev in r["receiver_events"]:
            assert ev["delivery_event"] < led.accounted
            if ev["sources"] is not None:
                assert r["packet_seq"] in ev["sources"] and ev["mixed"] == (len(ev["sources"]) > 1)


def reconcile_is_idempotent(e, s):
    before = (s.ledger, dict(s.counts))
    for _ in range(3):
        with s.lock:
            e._account_transport(s)
    assert (s.ledger, dict(s.counts)) == before


# ============================================================================================ A: actual terminators
def reader_pipe(data: bytes, closing=False, keep_open=None):
    """Run the REAL stdout reader over a real OS pipe, opened exactly like the Popen stdout after launch() (strict UTF-8
    text, newline="\\n": lines end only at LF and keep their actual terminator)."""
    r, w = os.pipe()
    h = NativeFirmwareHost(Path("unused"), owner="t310-reader", timeout_s=0.5)

    class P:
        stdout = open(r, "r", encoding="utf-8", errors="strict", newline="\n")
    h.proc = P
    rec = _Reader("stdout", threading.Thread(target=h._read_stdout, daemon=True))
    h.readers["stdout"] = rec
    if closing:
        h._closing.set()
    rec.thread.start()
    rec.started = True
    with open(w, "wb", buffering=0) as wf:
        wf.write(data)
        if keep_open is not None:
            keep_open(h, rec)
    rec.thread.join(5)
    P.stdout.close()
    items = []
    while not h._replies.empty():
        items.append(h._replies.get_nowait())
    return h, items


M = MAX_REPLY_CHARS
PIPE_FRAMES = {
    "1 LF": (b'{"a":1}\n', ['{"a":1}', None], None),
    "2 complete CRLF": (b'{"a":1}\r\n', ['{"a":1}', None], None),
    "3 CR then EOF": (b'{"a":1}\r', [_TRUNCATED, None], "truncated"),
    "4 valid JSON then EOF": (b'{"ok":true,"cmd":"run"}', [_TRUNCATED, None], "truncated"),
    "5 malformed JSON then EOF": (b'{"ok":tr', [_TRUNCATED, None], "truncated"),
    "7 CR followed by a non-LF character": (b'{"a":1}\rX\n', [_BARE_CR, None], None),
    "7b lone CR inside, then LF": (b'{"a":1}\r{"b":2}\n', [_BARE_CR, None], None),
    "8 exact maximum, LF": (b"x" * M + b"\n", ["x" * M, None], None),
    "8b exact maximum, CRLF": (b"x" * M + b"\r\n", ["x" * M, None], None),
    "9 one over, LF": (b"x" * (M + 1) + b"\n", [_OVERSIZE, None], None),
    "9b one over, CRLF": (b"x" * (M + 1) + b"\r\n", [_OVERSIZE, None], None),
    "10 invalid UTF-8": (b'{"a":"\xff"}\n{"b":2}\n', [_UNDECODABLE, None], "not valid UTF-8"),
    "complete frames then CR at EOF": (b'{"a":1}\r\n{"b":2}\n\r', ['{"a":1}', '{"b":2}', _TRUNCATED, None], "truncated"),
    "exact maximum then CR at EOF": (b"x" * M + b"\r", [_TRUNCATED, None], "truncated"),
}


@pytest.mark.parametrize("name", list(PIPE_FRAMES))
def test_a_framing_matrix_over_real_pipes(name):
    data, expected, reason = PIPE_FRAMES[name]
    h, items = reader_pipe(data)
    assert items == expected
    assert h.failed is not None  # every EOF outside cleanup fails the host
    if reason:
        assert reason in h.failed


def test_a_cr_then_delayed_lf_over_a_real_pipe_is_one_complete_frame():
    r, w = os.pipe()
    h = NativeFirmwareHost(Path("unused"), owner="t310-cr", timeout_s=0.5)

    class P:
        stdout = open(r, "r", encoding="utf-8", errors="strict", newline="\n")
    h.proc = P
    rec = _Reader("stdout", threading.Thread(target=h._read_stdout, daemon=True))
    h.readers["stdout"] = rec
    rec.thread.start()
    rec.started = True
    os.write(w, b'{"a":1}\r')
    assert rec.thread.is_alive() and h._replies.empty()  # still waiting for the rest of the terminator
    os.write(w, b"\n")
    assert h._replies.get(timeout=5) == '{"a":1}'
    os.close(w)
    rec.thread.join(5)
    P.stdout.close()


def test_a_oversized_open_message_over_a_real_pipe_is_reported_while_open():
    def check(h, rec):
        assert h._replies.get(timeout=5) is _OVERSIZE  # published before the line ends
        assert rec.thread.is_alive()  # the reader still owns the open stream
    h, items = reader_pipe(b"z" * (3 * M), keep_open=check)
    assert items == [_TRUNCATED, None] or items == [None]  # the open tail then ends at EOF (discarded)


def test_a_cleanup_time_eof_is_normal_over_a_real_pipe():
    h, items = reader_pipe(b'{"a":1}\r\n', closing=True)
    assert items == ['{"a":1}', None] and h.failed is None


def test_a_bare_cr_marker_fails_requests_closed():
    h = NativeFirmwareHost(Path("unused"), owner="t310-m", timeout_s=0.5)
    h._replies.put(_BARE_CR)
    with pytest.raises(NativeProtocolError, match="CR not followed by LF"):
        h._wait_reply()
    assert h.failed


@pytest.mark.parametrize("mode,outcome", [("lf-run", "accepted"), ("crlf", "accepted"), ("cr-delayed-lf", "accepted"),
                                          ("cr-eof-run", "truncated"), ("truncate-run", "truncated"),
                                          ("cr-x-run", "CR not followed by LF")])
def test_a_run_framing_through_a_physical_pipe(eng, monkeypatch, mode, outcome):
    via_proxy(monkeypatch, mode)
    e = eng(profile="legacy16", pattern="fill", state=10)
    s = e.start()
    if outcome == "accepted":
        r = e.send_once()
        assert r["result"] == "accepted" and r["applied"] is True and s.state == "running"
    else:
        with pytest.raises(NativeProtocolError, match=outcome):
            e.send_once()
        rec = s.history[0]
        assert rec["applied"] is not True and rec["vt_applied_us"] is None and rec["result"] == "native_host_failed"
        assert s.state == "error" and e.snapshot()["output"] is None
    e.stop()
    assert released(s.host)
    invariants(s)


@pytest.mark.parametrize("mode,match", [("eof-at-start", "exited unexpectedly|output ended"),
                                        ("partial-ready", "malformed startup handshake \\(truncated")])
def test_a_startup_ready_framing_through_a_physical_pipe(eng, monkeypatch, mode, match):
    via_proxy(monkeypatch, mode)
    e = eng(profile="legacy16")
    with pytest.raises(NativeHostError, match=match):
        e.start()
    assert e.session is None and e.snapshot()["state"] == "error"  # rolled back and released: nothing to own
    monkeypatch.undo()
    e.start()  # a replacement is admitted only because everything was released
    assert e.send_once()["result"] == "accepted"


# ============================================================================================ B: startup promotion
def kill_and_join(s):
    s.host.proc.kill()
    s.host.proc.wait(5)
    s.host.readers["stdout"].thread.join(5)


def record_publications(e):
    seen, real = [], e._commit_locked

    def commit(snap):
        seen.append((snap["state"], (snap.get("native_host") or {}).get("alive")))
        return real(snap)
    e._commit_locked = commit
    return seen


def assert_no_dead_running(seen):
    assert not [x for x in seen if x == ("running", False)], seen


@pytest.mark.parametrize("barrier", ["3 after READY, before handshake consumption", "4 after handshake, before promotion",
                                     "4b failure recorded while the process still lives"])
def test_b_failure_before_promotion_refuses_start(eng, monkeypatch, barrier):
    native_or_skip()
    if barrier.startswith("3"):
        via_proxy(monkeypatch, "ready-then-eof")
    e = eng(profile="legacy16")
    seen = record_publications(e)
    if barrier.startswith("3"):
        e._test_hooks["comms_before_handshake"] = lambda s: s.host.readers["stdout"].thread.join(5)
    elif barrier.startswith("4b"):
        e._test_hooks["comms_before_promotion"] = lambda s: e._host_eof(s, "injected reader EOF report")
    else:
        e._test_hooks["comms_before_promotion"] = kill_and_join
    with pytest.raises(NativeHostError, match="before the session became operational"):
        e.start()
    assert e.session is None and e.snapshot()["state"] == "error"
    assert_no_dead_running(seen)
    assert "running" not in [st for st, _ in seen]
    e._test_hooks.clear()
    monkeypatch.undo()
    s = e.start()  # replacement admitted: the failed provisional session released everything
    assert s.state == "running" and s.host.alive


def test_b_failure_during_the_promotion_boundary(eng):
    """The reader's EOF callback races the promotion: whichever takes the session lock second sees the other."""
    native_or_skip()
    e = eng(profile="legacy16")
    real = e._startup_failure
    cb = {}

    def inside(s):  # runs INSIDE the promotion's lock section
        why = real(s)
        cb["t"] = threading.Thread(target=e._host_eof, args=(s, "injected EOF during promotion"))
        cb["t"].start()  # blocks on the session lock until the promotion has committed
        return why
    e._startup_failure = inside
    s = e.start()
    cb["t"].join(5)
    assert s.state == "error" and "injected EOF during promotion" in s.error  # never a silently healthy session
    with pytest.raises(RuntimeError):
        e.send_once()


def test_b_failure_immediately_after_promotion_and_during_a_request(eng):
    native_or_skip()
    e = eng(profile="legacy16", pattern="fill", state=10)
    seen = record_publications(e)
    e._test_hooks["comms_after_promotion"] = kill_and_join
    s = e.start()
    assert s.state == "error" and s.host_failure and not s.host.alive
    assert seen[-1][0] == "error"  # the post-Start publication shows the failure, not a healthy session
    e._test_hooks.clear()
    with pytest.raises(RuntimeError):
        e.send_once()
    e.stop()
    assert released(s.host)
    s2 = e.start()
    e._test_hooks["comms_before_ipc"] = lambda: s2.host.proc.kill()  # 7: EOF during an operational request
    with pytest.raises(NativeHostError):
        e.send_once()
    s2.host.readers["stdout"].thread.join(5)
    assert s2.state == "error" and s2.history[0]["applied"] is not True
    e._test_hooks.clear()
    e.stop()
    assert released(s2.host)
    invariants(s2)


# ============================================================================================ C: accounting matrix
def once(nth=1, where="injected"):
    n = {"k": 0}

    def h(*a):
        n["k"] += 1
        if n["k"] == nth:
            raise RuntimeError(f"{where} (call {nth})")
    return h, n


def batch_scenario(eng, profile, inject=None):
    """Four packets enqueued together; ALL their delivery events arrive in ONE advancement (one batch)."""
    e = eng(profile=profile, pattern="fill", state=10, uart={"delivery_delay_us": 40_000})
    s = e.start()
    for _ in range(4):
        e._generate(s, s.cfg, s.vt_us, 0)
    err = None
    if inject is not None:
        inject(e, s)
    try:
        e.advance_once()
    except Exception as ex:
        err = ex
    return e, s, err


def transport_facts(s):
    return (s.ledger.accounted, s.ledger.bytes_delivered, s.ledger.packets_delivered, s.counts["bytes_delivered"],
            s.counts["delivered"], [(r["packet_seq"], r["vt_delivered_us"], r["frame_incomplete"]) for r in s.history])


def hook(name, nth=1):
    def inject(e, s):
        e._test_hooks[name], inject.n = once(nth, name)
    return inject


def during_ack(e, s):
    real, fired = s.uart.acknowledge, {"k": 0}

    def ack(upto):
        if fired["k"] == 0:
            fired["k"] = 1
            first = s.uart.unacknowledged()[0].seq if s.uart.unacknowledged() else upto
            real(min(upto, first + 3))  # part of the committed prefix released ...
            raise RuntimeError("injected during acknowledgement")  # ... then the acknowledgement fails
        return real(upto)
    s.uart.acknowledge = ack


MATRIX = {  # brief item -> injection (Phase 3.10 boundaries; see docs/native-firmware-host.md section 12)
    "1 before event application": hook("acct_before_prepare"),
    "2 during byte accounting (first event prepared)": hook("acct_prepare_event", 1),
    "3 during packet-completion accounting (a last byte)": hook("acct_prepare_event", 15),
    "4 after delivery timestamp preparation (batch prepared)": hook("acct_before_commit"),
    "5 after event commit, before projection": hook("acct_after_commit"),
    "5b during projection (second packet)": hook("acct_project", 2),
    "6 after commit and projection, before acknowledgement": hook("acct_before_ack"),
    "7 during acknowledgement": during_ack,
    "8 after acknowledgement": hook("acct_after_ack"),
    "9 between events in a multi-event batch": hook("acct_prepare_event", 30),
    "10 at the final event": hook("acct_prepare_event", 60),
    "11 before receiver planning": hook("rx_before_plan"),
    "12 during receiver outcome planning": hook("rx_plan"),
}


@pytest.mark.parametrize("profile", ["legacy16", "experimental24"])
@pytest.mark.parametrize("where", list(MATRIX))
def test_c_fault_matrix_matches_the_untouched_control(eng, profile, where):
    need(profile)
    _, control, cerr = batch_scenario(eng, profile)
    assert cerr is None and control.ledger.bytes_delivered == 4 * BYTES[profile] and control.counts["delivered"] == 4
    e, s, err = batch_scenario(eng, profile, MATRIX[where])
    assert err is not None, "the injection must fire"
    assert transport_facts(s) == transport_facts(control)  # exactly once: no loss, no replay
    assert s.state == "error"  # never silently healthy after a failed transaction
    if where[:2] in ("11", "12"):
        assert not isinstance(err, CommsAccountingError)  # receiver failure: transport facts already final
        assert all(r["result"] in ("native_host_failed", "receiver_failed") for r in s.history)
    else:
        assert isinstance(err, CommsAccountingError) and "reconciled exactly once" in str(err)
        assert all(r["result"] == "receiver_unresolved" for r in s.history)  # delivered, receiver never given them
    invariants(s)
    reconcile_is_idempotent(e, s)
    e.stop()
    assert e.session is None  # nothing outstanding: retired
    invariants(s)


@pytest.mark.parametrize("profile", ["legacy16", "experimental24"])
def test_c_original_four_packet_reproduction(eng, profile):
    need(profile)
    e, s, err = batch_scenario(eng, profile, hook("acct_after_commit"))
    assert isinstance(err, CommsAccountingError)
    assert (s.counts["bytes_delivered"], s.counts["delivered"]) == ({"legacy16": 60, "experimental24": 76}[profile], 4)


@pytest.mark.parametrize("profile", ["legacy16", "experimental24"])
@pytest.mark.parametrize("where", ["acct_prepare_event", "acct_after_commit", "acct_before_ack"])
def test_c_continuous_mode_fault_conserves_every_event(eng, profile, where):
    need(profile)
    e = eng(profile=profile, pattern="sequential")
    s = e.start()
    e._test_hooks[where], _ = once(40, where)  # fires on some later tick of the worker
    e.set_continuous(True)
    w = s.workers[0]
    w.thread.join(10)
    assert "transport accounting failed" in (w.error or "") and s.state == "error"
    e.set_continuous(False)
    invariants(s)
    assert s.ledger.accounted == s.uart.events_issued  # reconciled: nothing outstanding
    e.stop()
    invariants(s)


def test_c_prepared_ledger_is_pure_and_commit_is_one_assignment(eng):
    e = eng(profile="experimental24", pattern="fill", state=10)
    s = e.start()
    e.send_once()
    led = s.ledger
    assert isinstance(led, TransportLedger) and led.unprojected == ()
    with pytest.raises(Exception):
        led.accounted = 0  # immutable: only replaced as a whole
    with pytest.raises(ValueError, match="out of order"):
        e._prepare_transport(s, [s.uart.unacknowledged()[0]] if s.uart.unacknowledged() else
                             [type("A", (), {"seq": led.accounted + 5, "packet_seq": 0, "last": False})()])
    assert s.ledger is led  # a failed preparation committed nothing


# ============================================================================================ D: retirement
@pytest.mark.parametrize("profile", ["legacy16", "experimental24"])
def test_d_failure_once_recovers_and_retires_normally(eng, profile):
    need(profile)
    e = eng(profile=profile, pattern="fill", state=10)
    s = e.start()
    e._test_hooks["acct_before_prepare"], _ = once(1)
    with pytest.raises(CommsAccountingError, match="reconciled exactly once"):
        e.send_once()
    snap = e.snapshot()
    assert snap["state"] == "error" and snap["accounting_complete"] and snap["transport_events_outstanding"] == 0
    e.stop()
    assert e.session is None and s.state == "stopped"
    e.start()  # replacement admitted
    invariants(s)


@pytest.mark.parametrize("profile", ["legacy16", "experimental24"])
def test_d_persistent_failure_lifecycle_sequence(eng, profile):
    need(profile)
    e = eng(profile=profile, pattern="fill", state=10)
    s = e.start()
    e.send_once()
    fault = {"on": True}

    def persistent():
        if fault["on"]:
            raise RuntimeError("injected persistent accounting failure")
    e._test_hooks["acct_before_prepare"] = persistent
    with pytest.raises(CommsAccountingError, match="remain outstanding"):  # 2. fails persistently
        e.send_once()
    n = BYTES[profile]
    assert e.snapshot()["transport_events_outstanding"] == n
    with pytest.raises(CommsAccountingOutstanding):  # 3. physical release, obligations retained
        e.stop()
    snap = e.snapshot()  # 12. truthful status throughout
    assert snap["state"] == "unreconciled" and not snap["accounting_complete"] and snap["start_permitted"] is False
    assert snap["transport_events_outstanding"] == n and snap["output"] is None
    assert e.session is s and (s.host is None or released(s.host)) and not s.workers  # nothing physical left ...
    rec1 = e.packet(s.id, 1)  # 11. ... and the history stays reachable
    assert rec1["result"] == "receiver_unresolved" and rec1["vt_delivered_us"] is None
    with pytest.raises(CommsAccountingOutstanding):  # 4. repeated Stop while the fault persists
        e.stop()
    assert s.ledger.accounted == n and s.counts["delivered"] == 1  # nothing replayed or invented
    with pytest.raises(CommsAccountingOutstanding, match="Stop to retry"):  # 7. replacement refused
        e.start()
    r = e.shutdown()  # 9. physical release, obligations and retirement reported separately
    assert r["released"] is True and r["retired"] is False and r["accounting_outstanding"] == n and r["error"]
    assert f"{n} delivery event(s) not yet accounted" in r["outstanding"]
    fault["on"] = False  # 5. the fault clears after the physical release
    r = e.shutdown()  # 10. shutdown retry reconciles (6. exactly once)
    assert r == {"released": True, "retired": True, "accounting_outstanding": 0, "error": None, "outstanding": None}
    assert e.session is None and s.state == "stopped"
    rec1 = e.packet(s.id, 1)  # 11. after recovery: reachable, transport facts projected, never not_delivered
    assert rec1["vt_delivered_us"] is not None and rec1["result"] == "receiver_unresolved"
    assert rec1["stage"] == "delivered"
    assert s.ledger.accounted == 2 * n and s.counts["delivered"] == 2 and s.counts["abandoned"] == 0
    invariants(s)
    reconcile_is_idempotent(e, s)
    e.update_config({"profile": profile})
    s2 = e.start()  # 8. replacement after reconciliation
    assert e.send_once()["result"] == "accepted"
    e.stop()
    assert e.session is None and s2.state == "stopped"


def test_d_retried_stop_reconciles_even_when_nothing_physical_remains(eng):
    e = eng(profile="experimental24", pattern="fill", state=10)
    s = e.start()
    fault = {"n": 3}

    def flaky():
        if fault["n"] > 0:
            fault["n"] -= 1
            raise RuntimeError("injected")
    e._test_hooks["acct_before_prepare"] = flaky
    with pytest.raises(CommsAccountingError):
        e.send_once()
    with pytest.raises(CommsAccountingOutstanding):
        e.stop()  # third failure: still outstanding
    e.stop()  # the fault is spent: this Stop reconciles and retires (not a no-op)
    assert e.session is None and s.ledger.accounted == 19 and s.history[0]["vt_delivered_us"] is not None
    invariants(s)


# ============================================================================================ E: enqueue publication
def coherent(snap):
    c, sess = snap["counts"], snap["session"]
    assert c["generated"] == sess["packet_seq_next"] == len(snap["packets"])
    assert c["generated"] == c["enqueued"] + c["dropped"] + c["overflow"]
    assert snap["in_flight"] == c["enqueued"] - c["delivered"]
    assert snap["fifo_bytes"] == 19 * snap["in_flight"]  # the delay keeps every enqueued byte in the FIFO
    return c["generated"]


INSIDE = ["enq_before_alloc", "enq_after_alloc", "enq_before_uart", "enq_after_uart", "enq_prepare_counts",
          "enq_before_commit", "rx_before_plan"]


@pytest.mark.parametrize("barrier", INSIDE)
def test_e_snapshots_never_see_a_partial_enqueue(eng, barrier):
    e = eng(profile="experimental24", pattern="fill", state=10, uart={"delivery_delay_us": 200_000})
    s = e.start()
    e.send_once()
    got = []

    def at_barrier(*a):  # inside the transaction (session lock held): a snapshot must wait for its end
        t = threading.Thread(target=lambda: got.append(e.snapshot()))
        t.start()
        t.join(0.2)
        state["blocked"], state["thread"] = t.is_alive(), t
    state = {}
    e._test_hooks[barrier] = at_barrier
    e.send_once()
    e._test_hooks.clear()
    state["thread"].join(5)
    assert state["blocked"] and len(got) == 1
    assert coherent(got[0]) == 2  # it then sees the WHOLE second enqueue
    invariants(s)


@pytest.mark.parametrize("barrier", ["comms_after_transport", "comms_before_ipc"])
def test_e_snapshots_outside_the_transaction_are_immediate_and_coherent(eng, barrier):
    profile = "legacy16" if barrier == "comms_before_ipc" else "experimental24"
    need(profile)
    e = eng(profile=profile, pattern="fill", state=10, uart={"delivery_delay_us": 200_000})
    s = e.start()
    got = []
    e._test_hooks[barrier] = lambda: got.append(e.snapshot())  # would deadlock if it waited for the tick
    e.send_once()
    c = got[0]["counts"]
    assert c["generated"] == c["enqueued"] == got[0]["session"]["packet_seq_next"] == 1
    assert got[0]["fifo_bytes"] == BYTES[profile] and len(got[0]["packets"]) == 1
    invariants(s)


@pytest.mark.parametrize("where", ["enq_before_alloc", "enq_after_alloc", "enq_before_uart", "enq_after_uart",
                                   "enq_prepare_counts", "enq_before_commit"])
def test_e_failed_enqueue_commits_nothing_and_leaves_no_orphan(eng, where):
    cfg = dict(profile="experimental24", pattern="random", seed=5,
               uart={"corrupt_probability": 0.5, "truncate_probability": 0.3, "seed": 9})
    control = eng(**cfg)
    cs = control.start()
    ref = [control.send_once() for _ in range(3)]
    e = eng(**cfg)
    s = e.start()
    first = e.send_once()
    before = e.snapshot()
    e._test_hooks[where], _ = once(1, where)
    with pytest.raises(RuntimeError, match=where):
        e.send_once()
    after = e.snapshot()
    for k in ("counts", "fifo_bytes", "in_flight", "uart_faults", "transport_events_accounted"):
        assert after[k] == before[k], k
    assert after["session"]["packet_seq_next"] == 1 and after["session"]["wire_id_next"] == 1
    assert len(after["packets"]) == 1 and s.state == "running"  # nothing orphaned; the session is intact
    rest = [e.send_once(), e.send_once()]  # identical to the untouched control: UART RNG and source restored
    key = ("packet_seq", "wire_frame_id", "command_id", "states", "transmitted_hex", "fault", "result")
    assert [{k: r[k] for k in key} for r in [first] + rest] == [{k: r[k] for k in key} for r in ref]
    invariants(s)
    invariants(cs)


# ============================================================================================ P2
def test_p2_stage_never_regresses_across_split_fragments(eng):
    probe = eng(profile="experimental24", pattern="fill", state=10, uart={"corrupt_probability": 1.0, "seed": 23})
    probe.start()
    probe.send_once()
    first = probe.session.history[0]["receiver_events"][0]["byte_index"]
    probe.stop()
    delay = int(50_000 - (first + 1) * (10 * 1e6 / 115200)) - 1
    e = eng(profile="experimental24", pattern="fill", state=10,
            uart={"corrupt_probability": 1.0, "seed": 23, "delivery_delay_us": delay})
    s = e.start()
    e.send_once()
    rec = s.history[0]
    assert (rec["stage"], rec["result"], rec["vt_delivered_us"]) == ("decoded", "rejected", None)
    e.advance_once()  # the rest of the corrupted packet arrives
    assert rec["stage"] == "decoded" and rec["vt_receiver_us"] is not None  # receiver evidence kept
    assert rec["vt_delivered_us"] is not None and len(rec["receiver_events"]) == 2  # transport progress recorded
    invariants(s)


@pytest.mark.parametrize("profile", ["legacy16", "experimental24"])
def test_p2_mixed_frame_provenance(eng, profile):
    need(profile)
    e = eng(profile=profile, pattern="fill", state=10, uart={"truncate_probability": 1.0, "seed": 1})
    s = e.start()
    e.send_once()  # truncated: its bytes stay in the receiver's open frame
    s.uart.cfg = s.uart.cfg.model_copy(update={"truncate_probability": 0.0})
    e.send_once()  # clean: its delimiter ends a frame holding bytes of BOTH packets
    e.send_once()  # clean, alone in its frame
    trunc, clean, alone = s.history[0], s.history[1], s.history[2]
    assert trunc["result"] == "incomplete" and trunc["frame_incomplete"] and not trunc["receiver_events"]
    ev = clean["receiver_events"][-1]
    assert ev["sources"] == [0, 1] and ev["mixed"] is True
    assert ev["basis"] == ("host_inferred" if profile == "legacy16" else "receiver")  # never firmware-observed
    assert clean["frame_provenance"] == "mixed" and clean["frame_sources"] == [0, 1]
    assert "not an independent decode of this packet" in clean["reason"]
    assert alone["result"] == "accepted" and alone["frame_provenance"] == "single"
    assert alone["receiver_events"][0]["sources"] == [2] and alone["receiver_events"][0]["mixed"] is False
    assert s.counts["rejected"] + s.counts["accepted"] + s.counts["incomplete"] == 3  # one outcome per packet
    invariants(s)


@pytest.mark.parametrize("profile", ["experimental24", "legacy16"])
@pytest.mark.parametrize("seed", range(4))
def test_invariants_hold_over_seeded_fault_sequences(eng, profile, seed):
    need(profile)
    import random
    rng = random.Random(seed)
    e = eng(profile=profile, pattern="random", seed=seed,
            uart={"corrupt_probability": 0.4, "truncate_probability": 0.3, "drop_probability": 0.1,
                  "delivery_delay_us": rng.choice([0, 30_000, 70_000]), "seed": seed})
    s = e.start()
    s.wire_id = 0xFFFD  # wire-id wraparound inside the run
    for _ in range(40):
        (e.send_once if rng.random() < 0.75 else e.advance_once)()
        invariants(s)
    e.stop()
    invariants(s)
    assert all(r["result"] is not None for r in s.history)
