"""Phase 3.8 reproductions of Codex's findings on dd4e90d (needs the native host).

A1  genuine RUN 50000 from 0 ends at 52000; a correlated reply claiming 52001 must be rejected.
A2  14 frame bytes readable by 4000 us, the delimiter at 4001 us: a RUN to 4000 must not report a changed decoded
    state; a perturbed clock (4001) claiming the delimiter was consumed must be rejected.
B   an exception AFTER transport accounting must not count one 15-byte delivery twice (manual, continuous, batch).
C   a 40001-byte deeply nested JSON reply must fail closed (no raw RecursionError; later STATE refused).
Run:  PYTHONPATH=backend python scripts/repro_phase38.py
"""
import json
import queue
import threading
import time

from medt_sim.comms import native_host, v1
from medt_sim.comms.native_host import NativeFirmwareHost, NativeHostError
from medt_sim.comms.runtime import CommsEngine


class Mutate(queue.Queue):
    def __init__(self, cmd, fn):
        super().__init__(native_host.MAX_REPLY_QUEUE)
        self.cmd, self.fn, self.armed = cmd, fn, True

    def get(self, block=True, timeout=None):
        line = super().get(block, timeout)
        if self.armed and isinstance(line, str) and f'"cmd":"{self.cmd}"' in line:
            self.armed = False
            obj = json.loads(line)
            out = self.fn(obj)
            return out if isinstance(out, str) else json.dumps(obj)
        return line


def host():
    h = NativeFirmwareHost(native_host.find_executable()[0], owner="repro38", timeout_s=1.0, close_grace_s=0.5)
    h.start()
    return h


def outcome(fn):
    try:
        fn()
        return "ACCEPTED"
    except NativeHostError as e:
        return f"rejected ({type(e).__name__})"
    except Exception as e:
        return f"UNSTRUCTURED {type(e).__name__}"


def a1():
    h = host()
    try:
        h._replies = Mutate("run", lambda r: r.update(now_us=52001, window_us=52001))
        res = outcome(lambda: h.run(50000))
        return res.startswith("rejected"), f"RUN 50000 reporting 52001 (authentic 52000): {res}"
    finally:
        h.close()


def a2():
    wire = v1.build_packet(1, [10] * 16)  # 15 bytes: 14 frame bytes + delimiter
    results = []
    for mutate, label in ((lambda r: r.update(depth=[100] * 16, blink=[2] * 16), "decoded state changed at 4000 us"),
                          (lambda r: r.update(now_us=4001, window_us=4001, rx_pending=0, depth=[100] * 16,
                                              blink=[2] * 16, input_index=0), "clock perturbed to 4001")):
        h = host()
        try:
            h.rx_at(wire, [285 * (i + 1) for i in range(14)] + [4001])
            h._replies = Mutate("run", mutate)
            results.append((label, outcome(lambda: h.run(4000))))
        finally:
            h.close()
    h = host()
    try:
        h.rx_at(wire, [285 * (i + 1) for i in range(14)] + [4001])
        r = h.run(4000)  # authentic partial-frame handling
        authentic = f"authentic: pending={r['rx_pending']} input_index={r['input_index']} depth[0]={r['depth'][0]}"
    finally:
        h.close()
    ok = all(x[1].startswith("rejected") for x in results)
    return ok, "; ".join(f"{a}: {b}" for a, b in results) + f"; {authentic}"


def b(mode):
    e = CommsEngine(join_timeout_s=0.5, ipc_timeout_s=1.0)
    try:
        e.update_config({"profile": "legacy16", "pattern": "fill", "state": 10})
        s = e.start()
        real = e._resolve_native

        def late_failure(*a, **k):
            raise RuntimeError("injected failure after transport accounting")

        e._resolve_native = late_failure
        if mode == "batch":
            e._generate(s, s.cfg, s.vt_us, time.perf_counter_ns())  # a second packet in the same tick
        if mode == "continuous":
            e.set_continuous(True)
            w = s.workers[0]
            w.thread.join(5)
        else:
            try:
                e.send_once()
            except Exception:
                pass
        e._resolve_native = real
        n = 2 if mode == "batch" else 1
        c = s.counts
        ok = c["delivered"] == n and c["bytes_delivered"] == 15 * n and c["applied"] == 0
        return ok, f"{n} packet(s) of 15 B delivered once each -> counted delivered={c['delivered']}, bytes={c['bytes_delivered']}, applied={c['applied']}"
    finally:
        for _ in range(3):
            try:
                e.stop()
                break
            except Exception:
                pass
        e.shutdown()


def c():
    h = host()
    try:
        h._replies = Mutate("state", lambda r: "[" * 20000 + "]" * 20000)
        first = outcome(h.state)
        later = outcome(h.state)
        ok = first.startswith("rejected") and later.startswith("rejected") and bool(h.failed)
        return ok, f"deeply nested 40001-byte reply: {first}; host failed={bool(h.failed)}; next STATE: {later}"
    finally:
        h.close()


if __name__ == "__main__":
    for name, fn in (("A1 impossible intermediate RUN time 52001", a1),
                     ("A2 decoded state before the delimiter is consumed", a2),
                     ("B duplicate accounting (manual)", lambda: b("manual")),
                     ("B duplicate accounting (continuous)", lambda: b("continuous")),
                     ("B duplicate accounting (two-packet batch)", lambda: b("batch")),
                     ("C deeply nested JSON reply", c)):
        ok, detail = fn()
        print(f"{'PASS' if ok else 'FAIL'}  {name}: {detail}")
