"""Phase 3.1 reproductions of Codex findings B-01..B-03 (backend).

Uses only APIs that exist both in the reviewed implementation (15f4bfc) and after remediation, so the same script
shows FAIL before and PASS after. Run:  PYTHONPATH=backend python scripts/repro_phase31.py
"""
import threading
import time

from medt_sim.comms import native_host
from medt_sim.comms.runtime import CommsEngine
from medt_sim.comms.uart import UartConfig, VirtualUart


def b01():
    u = VirtualUart(UartConfig(baud=1200, fifo_bytes=23))
    u.enqueue(0, bytes(range(1, 20)), 0)  # 19 bytes at t=0
    occ = u.fifo_occupancy(125_000)  # exactly 15 bytes on the wire -> 4 remain
    r = u.enqueue(1, bytes(range(1, 20)), 125_000)
    ok = occ == 4 and not r.overflow
    return ok, f"occupancy at 125000 us = {occ} (expected 4); second 19 B packet overflow = {r.overflow} (expected False)"


def b02(profile):
    e = CommsEngine()
    try:
        e.update_config({"profile": profile, "pattern": "fill", "state": 10, "uart": {"delivery_delay_us": 1_000_000}})
        e.start()
        before = e.snapshot()["output"]
        r = e.send_once()  # advances virtual time by 50 000 us; the packet cannot arrive before ~1 001 302 us
        after = e.snapshot()["output"]
        if profile == "legacy16":
            changed = after is not None and (before is None or after["depth"] != (before or {}).get("depth"))
            applied_now = changed and after["depth"] == [100] * 16
        else:
            applied_now = after is not None and after["applied_frames"] > 0
        ok = r["result"] != "accepted" and not applied_now
        return ok, f"{profile}: result after first 50 ms tick = {r['result']!r}; receiver applied = {applied_now}"
    finally:
        e.shutdown()


def b03():
    e = CommsEngine(join_timeout_s=0.3)
    try:
        e.start()
        gate, reached = threading.Event(), threading.Event()
        calls = {"n": 0}

        def hook():
            calls["n"] += 1
            if calls["n"] == 1:
                reached.set()
                gate.wait(10)

        e._test_hooks["comms_before_ipc"] = hook
        e.set_continuous(True)
        reached.wait(5)
        try:
            e.set_continuous(False)
        except Exception as ex:  # remediated code reports the timeout truthfully
            off = type(ex).__name__
        else:
            off = "returned"
        try:
            e.set_continuous(True)
            on = "returned"
        except Exception as ex:
            on = type(ex).__name__
        gate.set()
        time.sleep(0.6)
        alive = [t.name for t in threading.enumerate() if t.name.startswith("comms-tx-") and t.is_alive()]
        seqs = [r["packet_seq"] for r in e.session.history]
        ok = len(alive) <= 1 and len(seqs) == len(set(seqs))
        e._test_hooks.clear()
        return ok, f"off={off}, re-on={on}; continuous workers alive after release = {len(alive)}; duplicate seqs = {len(seqs) != len(set(seqs))}"
    finally:
        e._test_hooks.clear()
        try:
            e.shutdown()
        except Exception:
            pass


if __name__ == "__main__":
    native = native_host.find_executable()[0] is not None
    cases = [("B-01 exact UART boundary", b01), ("B-02 delayed delivery (experimental24)", lambda: b02("experimental24"))]
    if native:
        cases += [("B-02 delayed delivery (legacy16 native)", lambda: b02("legacy16")), ("B-03 continuous Off/On overlap", b03)]
    for name, fn in cases:
        ok, detail = fn()
        print(f"{'PASS' if ok else 'FAIL'}  {name}: {detail}")
