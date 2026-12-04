"""Phase 3.7 reproductions of Codex's native IPC semantic-integrity findings on 399a457 (needs the native host).

A: the real child receives RXV, the RUN request is withheld from it, and a correlated RUN reply with now_us=0,
   rx_pending=0 and the expected output arrays is injected. The runtime must NOT record an application.
   The child's real state is then read independently (a raw STATE written straight to the child).
B: one led_on value of a GENUINE RUN reply is replaced by the JSON integer 10**400. Manual Send must fail
   through the native protocol path (no internal_error / OverflowError), the host must be failed and STATE refused.
Run:  PYTHONPATH=backend python scripts/repro_phase37.py
"""
import json
import queue

from medt_sim.comms.native_host import NativeHostError
from medt_sim.comms.runtime import CommsEngine


class WithholdRun:
    """Proxy for the child's stdin: swallows the first RUN line and injects a forged correlated reply instead."""

    def __init__(self, real, replies, forge):
        self._real, self._replies, self._forge, self.done = real, replies, forge, False

    def write(self, line):
        if not self.done and " RUN " in f" {line}":
            self.done = True
            rid = int(line.split()[0][1:])
            self._replies.put(json.dumps(self._forge(rid)))
            return len(line)
        return self._real.write(line)

    def __getattr__(self, n):
        return getattr(self._real, n)


def forged_run(rid):
    return {"ok": True, "cmd": "run", "id": rid, "now_us": 0, "window_us": 0, "loops": 0,
            "depth": [100] * 16, "blink": [2] * 16, "led_on": [0.0] * 16,
            "events": {"gpio": 0, "pca": 0, "freq": 1}, "rx_pending": 0, "input_index": 0, "discarding": False,
            "tail": []}


def raw_child_state(h):
    """Ask the CHILD directly (bypassing the host's request path) for its true state."""
    stdin = getattr(h.proc.stdin, "_real", h.proc.stdin)
    stdin.write("@999999 STATE\n")
    stdin.flush()
    while True:
        obj = json.loads(h._replies.get(timeout=3))
        if obj.get("id") == 999999:
            return obj


def outcome(fn):
    try:
        fn()
        return "returned"
    except NativeHostError as e:
        return f"NativeHostError({str(e)[:70]})"
    except Exception as e:
        return f"UNSTRUCTURED {type(e).__name__}"


def finding_a():
    e = CommsEngine(join_timeout_s=0.5, ipc_timeout_s=1.0)
    try:
        e.update_config({"profile": "legacy16", "pattern": "fill", "state": 10})
        s = e.start()
        h = s.host
        h.proc.stdin = WithholdRun(h.proc.stdin, h._replies, forged_run)
        res = outcome(e.send_once)
        rec = s.history[-1]
        truth = raw_child_state(h)
        applied = rec["result"] == "accepted" or s.counts["applied"] > 0
        ok = not applied and bool(h.failed) and s.state != "running"
        return ok, (f"send -> {res}; packet result={rec['result']} stage={rec['stage']} applied counter="
                    f"{s.counts['applied']} vt_applied_us={rec['vt_applied_us']} (delivery at {rec['vt_delivered_us']} us); "
                    f"host failed={bool(h.failed)}; session={s.state}; TRUE child: now_us={truth['now_us']} "
                    f"rx_pending={truth['rx_pending']} depth[0]={truth['depth'][0]}")
    finally:
        for _ in range(3):
            try:
                e.stop()
                break
            except Exception:
                pass
        e.shutdown()


class HugeLedOn(queue.Queue):
    def __init__(self, maxsize):
        super().__init__(maxsize)
        self.armed = True

    def get(self, block=True, timeout=None):
        line = super().get(block, timeout)
        if self.armed and isinstance(line, str) and '"cmd":"run"' in line:
            self.armed = False
            obj = json.loads(line)
            obj["led_on"][0] = 0  # placeholder, replaced textually by an exact huge JSON integer
            line = json.dumps(obj).replace('"led_on": [0,', '"led_on": [' + str(10 ** 400) + ",", 1)
        return line


def finding_b():
    e = CommsEngine(join_timeout_s=0.5, ipc_timeout_s=1.0)
    try:
        e.update_config({"profile": "legacy16", "pattern": "fill", "state": 10})
        s = e.start()
        h = s.host
        q = HugeLedOn(64)
        while True:  # carry over anything already queued (nothing, normally)
            try:
                q.put_nowait(h._replies.get_nowait())
            except queue.Empty:
                break
        h._replies = q
        res = outcome(e.send_once)
        rec = s.history[-1]
        later = outcome(h.state)
        ok = res.startswith("NativeHostError") and bool(h.failed) and s.state != "running" \
            and later.startswith("NativeHostError") and rec["result"] is not None and s.counts["applied"] == 0
        return ok, (f"send -> {res}; packet result={rec['result']}; applied counter={s.counts['applied']}; "
                    f"host failed={bool(h.failed)}; session={s.state}; next STATE -> {later}")
    finally:
        for _ in range(3):
            try:
                e.stop()
                break
            except Exception:
                pass
        e.shutdown()


if __name__ == "__main__":
    for name, fn in (("A impossible correlated RUN reply (now_us=0, rx_pending=0)", finding_a),
                     ("B JSON integer 10**400 in led_on", finding_b)):
        ok, detail = fn()
        print(f"{'PASS' if ok else 'FAIL'}  {name}: {detail}")
