"""Phase 3.11 reproductions of Codex's Phase 3.10 review findings on 7a8a710 (S needs the native host).

L  (both profiles, two variants) the TransportLedger commits four genuine deliveries, then projection onto the packet
   records fails persistently: before the first record ("first") or after two records were updated ("partial").
   Stop runs while the fault persists, then the fault clears and Stop is retried. A ledger-confirmed delivery must
   never be classified not_delivered/abandoned, and after the retry every packet must be delivered with its
   timestamp, stage and a truthful outcome (receiver_unresolved: no receiver evidence exists), with counters that
   agree with the history. Replacement Start must be refused before reconciliation and allowed after.
S  Codex's startup race with a real native process: during the promotion checks, Start observes the native process
   alive, then the child exits and the stdout reader records EOF in host.failed (the reader is still alive, running
   its failure callback). A failure recorded before promotion must prevent promotion: Start must refuse, and no
   running state may be returned or published.
Run:  PYTHONPATH=backend python scripts/repro_phase311.py
"""
import time

from medt_sim.comms import native_host
from medt_sim.comms.runtime import CommsEngine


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


def ledger_stop(profile, variant):
    e = engine()
    fault = {"on": True, "projected": 0}
    try:
        e.update_config({"profile": profile, "pattern": "fill", "state": 10, "uart": {"delivery_delay_us": 40_000}})
        s = e.start()
        for _ in range(4):  # four packets whose bytes all arrive in ONE advancement
            e._generate(s, s.cfg, s.vt_us, 0)

        def project(seq):
            if fault["on"] and (variant == "first" or fault["projected"] >= 2):
                raise RuntimeError("injected projection failure")
            fault["projected"] += 1
        e._test_hooks["acct_project"] = project
        try:
            e.advance_once()
        except Exception:
            pass
        committed = s.ledger.packets_delivered
        try:
            e.stop()
        except Exception:
            pass
        during = [(r["packet_seq"], r["result"]) for r in s.history]
        bad_during = [q for q, res in during if res == "not_delivered"]
        try:
            e.start()
            before = "ACCEPTED"
        except Exception as ex:
            before = f"refused ({type(ex).__name__})"
        fault["on"] = False
        try:
            e.stop()
        except Exception:
            pass
        hist = [dict(r) for r in s.history]
        after = [(r["packet_seq"], r["result"], r["stage"], r["vt_delivered_us"] is not None) for r in hist]
        n_unres = sum(1 for r in hist if r["result"] == "receiver_unresolved")
        try:
            e.update_config({"profile": profile})
            e.start()
            replacement = "allowed"
        except Exception as ex:
            replacement = f"refused ({type(ex).__name__})"
        ok = (committed == 4 and not bad_during and before.startswith("refused") and replacement == "allowed"
              and all(res == "receiver_unresolved" and st == "delivered" and ts for _, res, st, ts in after)
              and s.counts["abandoned"] == 0 and s.counts["unresolved"] == n_unres == 4
              and s.counts["delivered"] == 4)
        return ok, (f"{profile}/{variant}: ledger committed {committed}; during fault {during}; Start before "
                    f"reconciliation {before}; after retry {after}; counts abandoned {s.counts['abandoned']} "
                    f"unresolved {s.counts['unresolved']} delivered {s.counts['delivered']}; replacement {replacement}")
    finally:
        finish(e)


def startup_race():
    """Inject Codex's timing at the native-liveness check of the promotion boundary: the check itself observes a
    live process (the real value), THEN the child exits and the reader records EOF, before the remaining checks."""
    e = engine()
    prop = native_host.NativeFirmwareHost.alive
    armed = {"on": False, "done": False}
    seen = []

    def alive(self):
        real = prop.fget(self)
        if armed["on"] and not armed["done"] and real:
            armed["done"] = True
            self.proc.kill()
            self.proc.wait(5)
            rec = self.readers["stdout"]
            t0 = time.monotonic()  # the reader observes EOF and records the failure (bounded wait)
            while time.monotonic() - t0 < 1.0 and not (rec.body_done and self.failed):
                time.sleep(0.005)
            seen.append((self.failed, rec.alive))
        return real
    native_host.NativeFirmwareHost.alive = property(alive)
    published = []
    e._test_hooks["comms_before_promotion"] = lambda s: armed.update(on=True)
    e._test_hooks["comms_after_promotion"] = lambda s: published.append(s.state)
    try:
        e.update_config({"profile": "legacy16", "pattern": "fill", "state": 10})
        try:
            s = e.start()
            out = f"Start RETURNED a session (state at promotion {published})"
        except Exception as ex:
            out = f"Start refused ({type(ex).__name__})"
        snap = e.snapshot()
        failed, reader_alive = seen[0] if seen else (None, None)
        ok = bool(seen) and out.startswith("Start refused") and not published and snap["state"] != "running"
        return ok, (f"liveness observed, then child exit; host.failed={failed!r} (stdout reader thread still alive: "
                    f"{reader_alive}); {out}; published {snap['state']}")
    finally:
        native_host.NativeFirmwareHost.alive = prop
        e._test_hooks.clear()
        finish(e)


if __name__ == "__main__":
    cases = [lambda p=p, v=v: ledger_stop(p, v) for p in ("legacy16", "experimental24") for v in ("first", "partial")]
    cases.append(startup_race)
    for c in cases:
        ok, detail = c()
        print(f"{'PASS' if ok else 'FAIL'}  {detail}")
