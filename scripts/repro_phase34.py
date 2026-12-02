"""Phase 3.4 reproductions of the Codex startup-rollback findings on 0ae401e (needs the native host).

Faults are injected only around REAL objects (the real Popen and its real pipes), through hooks that exist both
before and after remediation: ``native_host.subprocess.Popen`` (wrapped) and ``NativeFirmwareHost._wait_reply``
(the first reply is replaced by an invalid handshake).  Run:  PYTHONPATH=backend python scripts/repro_phase34.py
"""
import subprocess

from medt_sim.comms import native_host
from medt_sim.comms.runtime import CommsEngine

REAL_POPEN = subprocess.Popen
REAL_WAIT_REPLY = native_host.NativeFirmwareHost._wait_reply
CHILDREN = []


class StuckClose:
    """Wraps a real pipe; close() always fails. ``closed`` reports the real stream."""

    def __init__(self, real):
        self._real = real

    def close(self):
        raise OSError("injected: close failed")

    @property
    def closed(self):
        return self._real.closed

    def __getattr__(self, n):
        return getattr(self._real, n)


class SwallowQuit(StuckClose):
    def close(self):
        return self._real.close()

    def write(self, data):
        return len(data) if data.startswith("QUIT") else self._real.write(data)


def invalid_handshake(self):
    if not getattr(self, "_repro_bad_done", False):
        self._repro_bad_done = True
        REAL_WAIT_REPLY(self)  # consume the real "ready" line
        return {"ok": False, "cmd": "garbage"}
    return REAL_WAIT_REPLY(self)


def run(scenario):
    def popen(*a, **k):
        p = REAL_POPEN(*a, **k)
        CHILDREN.append(p)
        if scenario == "A":
            p.stdin = StuckClose(p.stdin)  # stdin can never be closed
        else:  # B: the child cannot be terminated
            p.stdin = SwallowQuit(p.stdin)
            p.terminate = lambda: None
            p.kill = lambda: None
        return p

    native_host.subprocess.Popen = popen
    native_host.NativeFirmwareHost._wait_reply = invalid_handshake
    e = CommsEngine(join_timeout_s=0.3, ipc_timeout_s=1.0)
    try:
        try:
            e.start()
            start = "started"
        except Exception as ex:
            start = type(ex).__name__
        child = CHILDREN[-1]
        owned = e.session is not None and e.session.host is not None and e.session.host.proc is child
        try:
            e.stop()
            stop = "returned"
        except Exception as ex:
            stop = type(ex).__name__
        n_before = len(CHILDREN)
        try:
            e.start()
            replacement = "ADMITTED a new child" if len(CHILDREN) > n_before else "started without child"
        except Exception as ex:
            replacement = (f"refused ({type(ex).__name__})" if len(CHILDREN) == n_before
                           else f"ADMITTED a second child (which then failed: {type(ex).__name__})")
        child_alive = child.poll() is None
        stdin_open = not child.stdin._real.closed
        unowned = (child_alive or stdin_open) and not owned
        ok = owned and "ADMITTED" not in replacement
        detail = (f"start={start}; failed child still owned by engine={owned}; stop={stop}; replacement start={replacement}; "
                  f"child alive={child_alive}; stdin open={stdin_open}; leaked/unowned={unowned}")
        return ok, detail
    finally:
        native_host.subprocess.Popen = REAL_POPEN
        native_host.NativeFirmwareHost._wait_reply = REAL_WAIT_REPLY
        for p in CHILDREN:  # the repro itself never leaks
            if p.poll() is None:
                REAL_POPEN.kill(p)
                REAL_POPEN.wait(p, 5)
            for n in ("stdin", "stdout", "stderr"):
                s = getattr(p, n)
                try:
                    getattr(s, "_real", s).close()
                except Exception:
                    pass
        CHILDREN.clear()
        try:
            e.shutdown()
        except Exception:
            pass


if __name__ == "__main__":
    for name, sc in (("Scenario A invalid handshake + stdin close failure", "A"),
                     ("Scenario B invalid handshake + termination failure", "B")):
        ok, detail = run(sc)
        print(f"{'PASS' if ok else 'FAIL'}  {name}: {detail}")
