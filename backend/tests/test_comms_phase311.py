"""Phase 3.11: focused operational closure of Codex's two Phase 3.10 P1 findings.

L  Stop respects ledger-confirmed deliveries: the authoritative TransportLedger takes precedence over an incomplete
   packet-record projection (both profiles; projection failing before the first record or after some records;
   Stop while the fault persists; retried Stop after it clears; replacement Start before and after reconciliation).
   The complete packet history is checked, not only the counters.
S  Native failure vs startup promotion: the reader records its failure under the host's health_lock, which the
   promotion decision holds (session.lock -> health_lock); the EOF callback is invoked with no host lock held.
   Codex's precise timing is reproduced with the real native process, repeatedly.
"""
import threading
import time

import pytest

from medt_sim.comms import native_host
from medt_sim.comms.native_host import NativeFirmwareHost, NativeHostError
from medt_sim.comms.runtime import CommsAccountingOutstanding
from test_comms_phase310 import (assert_no_dead_running, eng, invariants, native_or_skip, need,  # noqa: F401
                                 record_publications, released)

pytestmark = pytest.mark.filterwarnings("ignore::pytest.PytestUnraisableExceptionWarning")


# ============================================================================================ L: ledger precedence
def ledger_scenario(e, s, variant, fault):
    """Four packets whose bytes all arrive in one advancement; projection then fails persistently."""
    for _ in range(4):
        e._generate(s, s.cfg, s.vt_us, 0)

    def project(seq):
        if fault["on"] and (variant == "first" or fault["n"] >= 2):
            raise RuntimeError("injected projection failure")
        fault["n"] += 1
    e._test_hooks["acct_project"] = project
    with pytest.raises(Exception):
        e.advance_once()
    assert s.ledger.packets_delivered == fault["base"] + 4  # the ledger committed four genuine deliveries
    assert s.ledger.unprojected  # ... and their projection is incomplete


@pytest.mark.parametrize("variant", ["first", "partial"])
@pytest.mark.parametrize("profile", ["legacy16", "experimental24"])
def test_l_stop_respects_ledger_confirmed_deliveries(eng, profile, variant):
    need(profile)
    e = eng(profile=profile, pattern="fill", state=10, uart={"delivery_delay_us": 40_000})
    s = e.start()
    e.send_once()  # a genuine earlier receiver outcome that must survive everything below
    e.advance_once()
    earlier = dict(s.history[0])
    assert earlier["result"] in ("accepted", "accepted_not_observed", "rejected")
    fault = {"on": True, "n": 0, "base": s.ledger.packets_delivered}
    ledger_scenario(e, s, variant, fault)
    new = [r for r in s.history if r["packet_seq"] >= 1]
    for attempt in range(2):  # Stop while the failure persists (twice): never not_delivered, session stays owned
        with pytest.raises(CommsAccountingOutstanding):
            e.stop()
        assert e.session is s and s.state == "unreconciled"
        assert [r["result"] for r in new] == ["receiver_unresolved"] * 4, [r["result"] for r in new]
        assert all(r["stage"] != "abandoned" for r in new)
        assert s.counts["abandoned"] == 0 and s.counts["unresolved"] == 4
        with pytest.raises(CommsAccountingOutstanding):  # replacement Start before reconciliation
            e.start()
    fault["on"] = False
    e.stop()  # retried Stop after the fault cleared: reconciled and retired
    assert e.session is None and s.state == "stopped" and not s.ledger.unprojected
    for r in new:  # the complete packet history, not only the counters
        assert r["result"] == "receiver_unresolved" and r["applied"] is None
        assert r["stage"] == "delivered" and r["vt_delivered_us"] is not None
        assert r["vt_applied_us"] is None and r["receiver_events"] == []  # no receiver evidence fabricated
    assert [r["vt_delivered_us"] for r in new] == sorted(r["vt_delivered_us"] for r in new)
    keep = ("result", "stage", "applied", "vt_delivered_us", "vt_applied_us", "receiver_events")
    assert {k: s.history[0][k] for k in keep} == {k: earlier[k] for k in keep}  # earlier outcome preserved
    assert s.counts["delivered"] == s.ledger.packets_delivered == 5 and s.counts["abandoned"] == 0
    assert s.counts["unresolved"] == 4
    invariants(s)
    s2 = e.start()  # replacement Start after reconciliation
    assert s2.state == "running" and s2 is not s


@pytest.mark.parametrize("profile", ["legacy16", "experimental24"])
def test_l_ledger_confirmed_incomplete_frame_is_incomplete_not_abandoned(eng, profile):
    need(profile)
    e = eng(profile=profile, pattern="fill", state=10,
            uart={"delivery_delay_us": 40_000, "truncate_probability": 1.0, "seed": 1})
    s = e.start()
    fault = {"on": True, "n": 0, "base": 0}
    ledger_scenario(e, s, "first", fault)
    with pytest.raises(CommsAccountingOutstanding):
        e.stop()
    assert [r["result"] for r in s.history] == ["incomplete"] * 4  # a transport fact: needs no receiver
    fault["on"] = False
    e.stop()
    assert all(r["frame_incomplete"] and r["vt_delivered_us"] is not None and r["stage"] == "delivered"
               for r in s.history)
    assert s.counts["incomplete"] == 4 and s.counts["abandoned"] == 0
    invariants(s)


@pytest.mark.parametrize("profile", ["legacy16", "experimental24"])
def test_l_undelivered_packets_are_still_abandoned(eng, profile):
    """The precedence rule is not over-broad: a packet with no confirmed delivery is still not_delivered."""
    need(profile)
    e = eng(profile=profile, pattern="fill", state=10, uart={"delivery_delay_us": 900_000})
    s = e.start()
    e.send_once()
    e.stop()
    r = s.history[0]
    assert r["result"] == "not_delivered" and r["stage"] == "abandoned" and r["vt_delivered_us"] is None
    assert s.counts["abandoned"] == 1 and s.counts["unresolved"] == 0
    invariants(s)


# ============================================================================================ S: startup race
def arm_codex_timing(monkeypatch, e):
    """At the promotion's native-liveness check: the check observes a LIVE process (its real value), then the child
    exits and the reader reaches EOF before the remaining checks (bounded wait; it may be blocked on health_lock)."""
    prop = NativeFirmwareHost.alive
    st = {"on": False, "done": False}

    def alive(self):
        real = prop.fget(self)
        if st["on"] and not st["done"] and real:
            st["done"] = True
            self.proc.kill()
            self.proc.wait(5)
            rec = self.readers["stdout"]
            t0 = time.monotonic()
            while time.monotonic() - t0 < 1.0 and not (rec.body_done and self.failed):
                time.sleep(0.002)
            st["reader_alive"] = rec.alive
        return real
    monkeypatch.setattr(NativeFirmwareHost, "alive", property(alive))
    e._test_hooks["comms_before_promotion"] = lambda s: st.update(on=True)
    return st


@pytest.mark.parametrize("run", range(10))
def test_s_failure_after_liveness_check_prevents_promotion(eng, monkeypatch, run):
    native_or_skip()
    e = eng(profile="legacy16", pattern="fill", state=10)
    seen = record_publications(e)
    promoted = []
    e._test_hooks["comms_after_promotion"] = lambda s: promoted.append(s.state)
    hosts = []
    real_launch = NativeFirmwareHost.launch

    def launch(self):
        hosts.append(self)
        return real_launch(self)
    monkeypatch.setattr(NativeFirmwareHost, "launch", launch)
    st = arm_codex_timing(monkeypatch, e)
    with pytest.raises(NativeHostError, match="before the session became operational"):
        e.start()
    assert st["done"] and st["reader_alive"]  # Codex's timing: the reader was still alive at the decision
    assert promoted == [] and "running" not in [x for x, _ in seen]  # no invalid running state, ever
    assert_no_dead_running(seen)
    assert e.session is None and e.snapshot()["state"] == "error"
    h = hosts[-1]
    h.readers["stdout"].thread.join(5)
    assert released(h) and h.alive_readers() == []  # process exited, pipes closed, readers terminated
    monkeypatch.undo()
    e._test_hooks.clear()
    s = e.start()  # the next Start is unaffected
    assert s.state == "running" and s.host.alive


def test_s_failure_recorded_before_the_decision_is_seen_even_with_a_live_reader(eng, monkeypatch):
    """The failure state is set (as the reader does, under health_lock) while the reader thread is alive and the
    process still lives: the promotion must not rely on reader liveness or process liveness."""
    native_or_skip()
    e = eng(profile="legacy16")
    seen = record_publications(e)
    e._test_hooks["comms_before_promotion"] = lambda s: setattr(s.host, "failed", "recorded before the decision")
    with pytest.raises(NativeHostError, match="recorded before the decision"):
        e.start()
    assert "running" not in [x for x, _ in seen] and e.session is None


def test_s_genuinely_later_failure_moves_running_to_error_without_deadlock(eng):
    """A failure recorded strictly after the decision: promotion commits; the reader, blocked on health_lock, then
    records the EOF and its callback (invoked with no host lock held) moves the running session to error."""
    native_or_skip()
    e = eng(profile="legacy16", pattern="fill", state=10)
    real = e._startup_failure
    box = {}

    def inside(s):  # runs INSIDE session.lock + health_lock: the decision
        why = real(s)
        assert why is None
        box["host"] = s.host
        s.host.proc.kill()  # the child exits now; its reader can only record the failure after the decision
        s.host.proc.wait(5)
        return why
    e._startup_failure = inside
    s = e.start()
    h = box["host"]
    h.readers["stdout"].thread.join(5)  # bounded: proves no lock-order deadlock
    assert not h.readers["stdout"].alive
    assert s.state == "error" and s.host_failure and "unexpectedly" in s.error
    with pytest.raises(RuntimeError):
        e.send_once()
    e.stop()
    assert released(h)


def test_s_health_lock_is_never_held_while_the_eof_callback_runs(eng):
    native_or_skip()
    e = eng(profile="legacy16")
    s = e.start()
    h, held = s.host, []
    real_cb = h.on_unexpected_eof

    def cb(why):
        held.append(h.health_lock.locked())
        return real_cb(why)
    h.on_unexpected_eof = cb
    h.proc.kill()
    h.readers["stdout"].thread.join(5)
    assert held == [False] and s.state == "error"
    e.stop()
    assert released(h)


def test_s_failed_setter_and_promotion_are_serialized():
    """``failed`` writes take health_lock; a writer racing a holder waits for it (no torn decision)."""
    h = NativeFirmwareHost.__new__(NativeFirmwareHost)
    h.health_lock, h._failed = threading.Lock(), None
    order = []
    with h.health_lock:
        t = threading.Thread(target=lambda: (setattr(h, "failed", "late"), order.append("write")))
        t.start()
        t.join(0.2)
        order.append("decision")
        assert h.failed is None and t.is_alive()
    t.join(5)
    assert order == ["decision", "write"] and h.failed == "late"
