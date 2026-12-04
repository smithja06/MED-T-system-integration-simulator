"""Phase 3.10 reproductions of Codex's Phase 3.9 review findings on 19924cf (needs the native host for A and B).

A    a physical-pipe proxy forwards an authentic RUN reply ending with CR alone, then closes stdout: a partial CRLF
     terminator must not complete the frame (nothing applied, the session must not stay running).
B    EOF is processed by the stdout reader after a complete, valid READY but before Start promotes the session:
     Start must not return / publish a running session whose native host is dead.
C    a one-shot exception after a packet's final delivery event has been recorded, before the accounting progress
     is advanced, on a four-packet batch: recovery must count exactly 60 (legacy16) / 76 (experimental24) bytes and
     four packets, never replay the recorded event.
D    persistent accounting failure, then Stop, then the fault clears: the outstanding delivery events must stay owned
     (retried Stop reconciles them, Shutdown reports them, replacement Start is refused until then, packet() stays
     reachable).
E    a status snapshot taken right after the UART enqueue of a send, before its packet record exists, must not show
     FIFO bytes without the matching generated / enqueued packet (it may only see whole enqueue transactions).
P2a  corrupted fragments split across two advances: the packet stage must not regress from decoded to delivered.
P2b  a truncated packet followed by a clean one: the stream-overflow verdict at the clean packet's delimiter must
     record that the frame mixed bytes from both packets.

Injection points differ between 19924cf and Phase 3.10 because the internals they target were redesigned; each case
uses the boundary that exists in the code under test (documented inline).
Run:  PYTHONPATH=backend python scripts/repro_phase310.py
"""
import sys
import threading
from pathlib import Path

from medt_sim.comms import native_host
from medt_sim.comms.runtime import CommsEngine

PROXY = Path(__file__).with_name("fw_ipc_proxy.py")
NEW = not hasattr(CommsEngine, "_account_event")  # Phase 3.10 replaced per-assignment event accounting


def engine():
    return CommsEngine(join_timeout_s=1.0, ipc_timeout_s=1.0, close_grace_s=0.5)


def finish(e):
    for _ in range(3):
        try:
            e.stop()
            break
        except Exception:
            pass
    return e.shutdown()


def proxied(mode):
    real = native_host.subprocess.Popen

    def popen(args, *a, **k):
        if args and str(args[0]).endswith(("medt_fw_host.exe", "medt_fw_host")):
            args = [sys.executable, str(PROXY), mode, str(args[0])]
        return real(args, *a, **k)
    return real, popen


def a_partial_crlf():
    real, popen = proxied("cr-eof-run")
    native_host.subprocess.Popen = popen
    e = engine()
    try:
        e.update_config({"profile": "legacy16", "pattern": "fill", "state": 10})
        s = e.start()
        try:
            r = e.send_once()
            outcome = f"ACCEPTED (result {r['result']}, applied at {r['vt_applied_us']} us)"
        except Exception as ex:
            outcome = f"refused ({type(ex).__name__})"
        rec = s.history[0]
        ok = outcome.startswith("refused") and rec["applied"] is not True and s.state != "running"
        return ok, f"RUN reply + CR + EOF: {outcome}; packet result {rec['result']}, session {s.state}"
    finally:
        native_host.subprocess.Popen = real
        finish(e)


def b_eof_before_promotion():
    e = engine()
    real = native_host.NativeFirmwareHost.handshake
    published = []

    def handshake(self):
        reply = real(self)  # a complete, valid READY has been consumed
        self.proc.kill()  # the child exits; the reader processes EOF BEFORE Start promotes the session
        self.proc.wait(5)
        self.readers["stdout"].thread.join(5)
        return reply
    native_host.NativeFirmwareHost.handshake = handshake
    try:
        e.update_config({"profile": "legacy16", "pattern": "fill", "state": 10})
        try:
            s = e.start()
            outcome = f"Start returned state {s.state}, native alive {s.host.alive}, error {s.error!r}"
        except Exception as ex:
            outcome = f"Start refused ({type(ex).__name__}: {str(ex)[:70]})"
        snap = e.snapshot()
        published.append((snap["state"], (snap.get("native_host") or {}).get("alive")))
        ok = outcome.startswith("Start refused") and snap["state"] != "running"
        return ok, f"{outcome}; published state {published[0][0]}"
    finally:
        native_host.NativeFirmwareHost.handshake = real
        finish(e)


def c_replay(profile):
    e = engine()
    try:
        e.update_config({"profile": profile, "pattern": "fill", "state": 10, "uart": {"delivery_delay_us": 40_000}})
        s = e.start()
        for _ in range(4):  # four packets enqueued together: all their bytes arrive in ONE advancement
            e._generate(s, s.cfg, s.vt_us, 0)
        fired = {"n": 0}
        if NEW:  # the Phase 3.10 commit point: the batch's accounting has become authoritative, nothing after it yet
            def after_commit(*_):
                if fired["n"] == 0:
                    fired["n"] += 1
                    raise RuntimeError("injected after the accounting commit, before projection/acknowledgement")
            e._test_hooks["acct_after_commit"] = after_commit
        else:  # 19924cf: after _account_event recorded the first final byte, before the cursor advanced
            real = e._account_event

            def flaky(sess, a):
                real(sess, a)
                if a.last and fired["n"] == 0:
                    fired["n"] += 1
                    raise RuntimeError("injected after the final byte was recorded, before the cursor advanced")
            e._account_event = flaky
        try:
            e.advance_once()
        except Exception:
            pass
        want = 60 if profile == "legacy16" else 76
        got_b, got_p = s.counts["bytes_delivered"], s.counts["delivered"]
        ok = fired["n"] == 1 and (got_b, got_p) == (want, 4) and s.uart.bytes_delivered == want
        return ok, f"{profile}: {got_b} bytes / {got_p} packets accounted (genuine {s.uart.bytes_delivered} / " \
                   f"{s.uart.frames_delivered}; expected {want} / 4)"
    finally:
        finish(e)


def d_retirement(profile):
    e = engine()
    failing = {"on": True}
    try:
        e.update_config({"profile": profile, "pattern": "fill", "state": 10})
        s = e.start()
        e.send_once()
        name = "_prepare_transport" if NEW else "_on_arrivals"
        real = getattr(e, name)

        def flaky(*a, **k):
            if failing["on"]:
                raise RuntimeError("injected persistent accounting failure")
            return real(*a, **k)
        setattr(e, name, flaky)
        try:
            e.send_once()
        except Exception:
            pass
        try:
            e.stop()
        except Exception:
            pass
        outstanding = len([a for a in s.uart.unacknowledged() if a.seq >= s.accounted])
        failing["on"] = False  # the fault clears after physical release
        try:
            e.update_config({"profile": profile})
            e.start()
            replacement = "replacement Start ACCEPTED before reconciliation"
        except Exception as ex:
            replacement = f"replacement Start refused ({type(ex).__name__})"
        try:
            e.stop()  # retried Stop must reconcile
        except Exception:
            pass
        rec = e.packet(s.id, 1)
        reconciled = s.counts["delivered"] == s.uart.frames_delivered == 2 and s.accounted == s.uart.events_issued
        ok = (outstanding > 0 and replacement.endswith("(CommsAccountingOutstanding)") and reconciled
              and rec is not None and rec["vt_delivered_us"] is not None)
        return ok, (f"{profile}: {outstanding} events outstanding after first Stop; {replacement}; after the fault "
                    f"cleared: delivered {s.counts['delivered']}/{s.uart.frames_delivered}, packet 1 "
                    f"{'reachable' if rec else 'UNREACHABLE'}"
                    + (f" (vt_delivered_us {rec['vt_delivered_us']})" if rec else ""))
    finally:
        finish(e)


def e_enqueue_publication():
    e = engine()
    try:
        e.update_config({"profile": "experimental24", "pattern": "fill", "state": 10,
                         "uart": {"delivery_delay_us": 100_000}})
        s = e.start()
        real, seen = s.uart.enqueue, []

        def enqueue(*a, **k):
            tx = real(*a, **k)
            t = threading.Thread(target=lambda: seen.append(e.snapshot()))
            t.start()
            t.join(0.5)  # a coherent runtime makes the snapshot wait for the whole enqueue transaction
            seen.append("pending" if t.is_alive() else "done")
            return tx
        s.uart.enqueue = enqueue
        e.send_once()
        snaps = [x for x in seen if isinstance(x, dict)]
        sn = snaps[0]
        coherent = (sn["counts"]["generated"] == sn["counts"]["enqueued"] == sn["session"]["packet_seq_next"] == 1
                    and sn["fifo_bytes"] == 19 and len(sn["packets"]) == 1)
        return coherent, (f"snapshot taken after UART enqueue: fifo {sn['fifo_bytes']} B, generated "
                          f"{sn['counts']['generated']}, enqueued {sn['counts']['enqueued']}, records "
                          f"{len(sn['packets'])}, next seq {sn['session']['packet_seq_next']}")
    finally:
        finish(e)


def p2a_stage():
    e = engine()
    try:
        probe = engine()
        probe.update_config({"profile": "experimental24", "pattern": "fill", "state": 10,
                             "uart": {"corrupt_probability": 1.0, "seed": 23}})
        probe.start()
        probe.send_once()
        first = probe.session.history[0]["receiver_events"][0]["byte_index"]  # the embedded delimiter
        finish(probe)
        byte_us = 10 * 1e6 / 115200
        delay = int(50_000 - (first + 1) * byte_us) - 1  # bytes 0..first arrive by 50 ms, the rest after
        e.update_config({"profile": "experimental24", "pattern": "fill", "state": 10,
                         "uart": {"corrupt_probability": 1.0, "seed": 23, "delivery_delay_us": delay}})
        s = e.start()
        e.send_once()
        st1 = s.history[0]["stage"]
        e.advance_once()
        st2, res = s.history[0]["stage"], s.history[0]["result"]
        return st2 == "decoded" and res == "rejected", f"stage {st1} -> {st2} (result {res})"
    finally:
        finish(e)


def p2b_mixed():
    e = engine()
    try:
        e.update_config({"profile": "experimental24", "pattern": "fill", "state": 10,
                         "uart": {"truncate_probability": 1.0, "seed": 1}})
        s = e.start()
        e.send_once()  # truncated: its bytes stay in the receiver buffer
        s.uart.cfg = s.uart.cfg.model_copy(update={"truncate_probability": 0.0})
        e.send_once()  # clean: its delimiter ends a frame that mixes both packets' bytes
        clean = s.history[1]
        ev = clean["receiver_events"][-1] if clean["receiver_events"] else {}
        srcs = ev.get("sources")
        ok = srcs == [0, 1] and ev.get("mixed") is True
        return ok, (f"clean packet result {clean['result']} ({clean['reason']}); decoder event sources "
                    f"{srcs if srcs is not None else 'NOT RECORDED'}")
    finally:
        finish(e)


if __name__ == "__main__":
    cases = [("A  partial CRLF + EOF commits a RUN", a_partial_crlf),
             ("B  EOF before startup promotion", b_eof_before_promotion),
             ("C  replayed delivery event (legacy16)", lambda: c_replay("legacy16")),
             ("C  replayed delivery event (experimental24)", lambda: c_replay("experimental24")),
             ("D  obligations across Stop/Start (legacy16)", lambda: d_retirement("legacy16")),
             ("D  obligations across Stop/Start (experimental24)", lambda: d_retirement("experimental24")),
             ("E  partial enqueue publication", e_enqueue_publication),
             ("P2a packet stage regression", p2a_stage),
             ("P2b mixed-frame provenance", p2b_mixed)]
    for name, fn in cases:
        try:
            ok, detail = fn()
        except Exception as ex:
            ok, detail = False, f"error {type(ex).__name__}: {ex}"
        print(f"{'PASS' if ok else 'FAIL'}  {name}: {detail}")
