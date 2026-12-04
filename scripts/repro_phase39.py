"""Phase 3.9 reproductions of Codex's findings on 715f58d (needs the native host).

B-03G.7  a physical-pipe proxy forwards an authentic RUN reply WITHOUT its final newline and closes stdout:
         the unterminated reply must not be accepted, the packet must not be applied, the session must not stay running.
B-03G.8  one exception on entry to _on_arrivals, right after genuine UART advancement (manual / continuous x both
         profiles): the delivery must not disappear, the session must not stay silently healthy, Stop must not call
         the delivered packet not_delivered.
B-03G.9  experimental24, fill 10, corrupt 1, seed 23: one transmitted packet must count as ONE rejection (and keep both
         decoder reasons); the analogous legacy16 case likewise (seed 94: bit 4 of byte 4 flipped -> embedded 0x00).
SNAP     mutating returned status / packet-history data must not change the runtime's records.
RACE     a status snapshot taken in the middle of a tick (after UART advancement) must be coherent: no delivered
         packet later than the snapshot's virtual time, FIFO occupancy evaluated for the transport state shown.
Run:  PYTHONPATH=backend python scripts/repro_phase39.py
"""
import sys
from pathlib import Path

from medt_sim.comms import native_host
from medt_sim.comms import runtime as rt
from medt_sim.comms.runtime import CommsEngine

PROXY = Path(__file__).with_name("fw_ipc_proxy.py")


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


def g7_truncated_run():
    real, popen = proxied("truncate-run")
    native_host.subprocess.Popen = popen
    e = engine()
    try:
        e.update_config({"profile": "legacy16", "pattern": "fill", "state": 10})
        s = e.start()
        try:
            r = e.send_once()
            outcome = f"ACCEPTED (result {r['result']}, applied at {r['vt_applied_us']} us)"
        except Exception as ex:
            outcome = f"rejected ({type(ex).__name__})"
        rec = s.history[0]
        ok = outcome.startswith("rejected") and rec["applied"] is not True and s.state != "running"
        return ok, f"send_once: {outcome}; record applied={rec['applied']}; session state {s.state!r}"
    finally:
        native_host.subprocess.Popen = real
        finish(e)


def g8_handoff(profile, mode):
    e = engine()
    try:
        e.update_config({"profile": profile, "pattern": "fill", "state": 10})
        s = e.start()
        real, fired = e._on_arrivals, []

        def once(sess, arrivals):
            if not fired:
                fired.append(1)
                raise RuntimeError("injected failure on entry to transport accounting")
            return real(sess, arrivals)
        e._on_arrivals = once
        if mode == "continuous":
            e.set_continuous(True)
            s.workers[0].thread.join(3) if s.state != "running" else None
            for _ in range(200):
                if fired:
                    break
                __import__("time").sleep(0.01)
            try:
                e.set_continuous(False)
            except Exception:
                pass
        else:
            try:
                e.send_once()
            except Exception:
                pass
        uart_frames, counted, state = s.uart.frames_delivered, s.counts["delivered"], s.state
        try:
            e.send_once()  # a later Send
            later = "later send accepted"
        except Exception as ex:
            later = f"later send refused ({type(ex).__name__})"
        try:
            e.stop()
        except Exception:
            pass
        first = s.history[0]
        ok = (counted == s.uart.frames_delivered and first["result"] != "not_delivered"
              and (state != "running" or counted == uart_frames))
        return ok, (f"UART delivered {uart_frames}, runtime counted {counted} (state {state!r}); {later}; "
                    f"after Stop packet 0 is {first['result']!r} (stage {first['stage']!r})")
    finally:
        e.__dict__.pop("_on_arrivals", None)
        finish(e)


def g9_unique(profile, seed):
    e = engine()
    try:
        e.update_config({"profile": profile, "pattern": "fill", "state": 10,
                         "uart": {"corrupt_probability": 1.0, "seed": seed}})
        s = e.start()
        e.send_once()
        rec = s.history[0]
        events = rec.get("receiver_events")
        terminal = sum(s.counts[k] for k in ("rejected", "accepted", "incomplete"))
        ok = s.counts["rejected"] <= s.counts["delivered"] and terminal <= s.counts["delivered"]
        return ok, (f"{s.counts['delivered']} delivered packet(s): rejected counter {s.counts['rejected']}, "
                    f"packet 0 reason {rec['reason']!r}, receiver events "
                    f"{None if events is None else [ev.get('reason') for ev in events]}")
    finally:
        finish(e)


def snap_mutation():
    e = engine()
    try:
        e.update_config({"profile": "experimental24", "pattern": "fill", "state": 10})
        s = e.start()
        r = e.send_once()
        snap = e.snapshot()
        r["states"][0] = 99
        p = e.packet(s.id, 0)
        p["states"][1] = 99
        snap["output"]["states"][2] = 99
        stored = s.history[0]["states"][:3]
        out = s.last_output["states"][2]
        ok = stored == [10, 10, 10] and out == 10
        return ok, f"stored packet states[:3] after caller mutation {stored}; stored output states[2] {out}"
    finally:
        finish(e)


def race_snapshot():
    e = engine()
    seen = {}
    try:
        e.update_config({"profile": "legacy16", "pattern": "fill", "state": 10})
        s = e.start()

        def mid_tick():
            snap = e.snapshot()
            seen["vt"] = snap["session"]["vt_us"]
            seen["delivered"] = snap["counts"]["delivered"]
            seen["fifo"] = snap["fifo_bytes"]
            seen["last_delivery"] = max((r["vt_delivered_us"] or 0) for r in s.history)
        e._test_hooks["comms_before_ipc"] = mid_tick
        e.send_once()
        ok = seen["last_delivery"] <= seen["vt"]
        return ok, (f"mid-tick snapshot: vt_us {seen['vt']}, delivered {seen['delivered']}, fifo_bytes {seen['fifo']}, "
                    f"latest delivery shown at {seen['last_delivery']} us")
    finally:
        e._test_hooks.clear()
        finish(e)


if __name__ == "__main__":
    cases = [("B-03G.7 unterminated RUN reply through a physical pipe", g7_truncated_run)]
    for prof in ("legacy16", "experimental24"):
        for mode in ("manual", "continuous"):
            cases.append((f"B-03G.8 accounting handoff failure ({prof}, {mode})", lambda p=prof, m=mode: g8_handoff(p, m)))
    cases += [("B-03G.9 experimental24 corruption seed 23", lambda: g9_unique("experimental24", 23)),
              ("B-03G.9 legacy16 analogue (corruption seed 94)", lambda: g9_unique("legacy16", 94)),
              ("Runtime snapshot / history mutation", snap_mutation),
              ("Snapshot during Advance (mid-tick coherence)", race_snapshot)]
    for name, fn in cases:
        ok, detail = fn()
        print(f"{'PASS' if ok else 'FAIL'}  {name}: {detail}")
    assert rt  # noqa
