"""Phase 3.2 reproductions of the remaining B-03 defects (Codex review of 89f9d8d).

Uses only behaviour present before and after remediation, so the same script shows FAIL before and PASS after.
Requires the native firmware host (scripts/build_native.py).  Run:
    PYTHONPATH=backend python scripts/repro_phase32.py
"""
import threading

from medt_sim.comms import runtime as rt
from medt_sim.comms.runtime import CommsEngine


def _alive_tx_threads(s):
    return [t for t in threading.enumerate() if t.name.startswith(f"comms-tx-{s.id[:8]}") and t.is_alive()]


def defect_a():
    """Worker blocked after its loop body finished (cleanup) -> Off, On, Stop while the old thread is alive."""
    e = CommsEngine(join_timeout_s=0.3)
    gate, at_exit = threading.Event(), threading.Event()
    real = e._continuous_loop

    def loop_then_block(s, w):
        real(s, w)  # body + its own cleanup
        at_exit.set()
        gate.wait(10)  # thread still alive just before exit

    e._continuous_loop = loop_then_block
    try:
        s = e.start()
        e.set_continuous(True)
        try:
            e.set_continuous(False)
            off = "returned"
        except Exception as ex:
            off = type(ex).__name__
        at_exit.wait(5)
        try:
            e.set_continuous(True)
            on = "started replacement"
        except Exception as ex:
            on = type(ex).__name__
        alive_during = len(_alive_tx_threads(s))
        try:
            e.stop()
            stop = "returned success"
        except Exception as ex:
            stop = type(ex).__name__
        old_alive_at_stop = any(t.is_alive() for t in _alive_tx_threads(s))
        ok = on != "started replacement" and not (stop == "returned success" and old_alive_at_stop)
        detail = (f"off={off}; on={on}; tx threads alive={alive_during}; stop={stop} "
                  f"while old thread alive={old_alive_at_stop}")
        gate.set()
        return ok, detail
    finally:
        gate.set()
        try:
            e.shutdown()
        except Exception:
            pass


class _NoStartThread(threading.Thread):
    joined = []

    def start(self):
        raise RuntimeError("can't start new thread")

    def join(self, timeout=None):
        _NoStartThread.joined.append(self.name)
        return super().join(timeout)


def defect_b():
    """Thread.start() fails -> phantom running worker; retry On 'succeeds'; Stop skips native child cleanup."""
    e = CommsEngine(join_timeout_s=0.3)
    real_thread = rt.threading.Thread
    try:
        s = e.start()
        child = s.host.proc
        rt.threading.Thread = _NoStartThread
        try:
            e.set_continuous(True)
            first = "returned success"
        except Exception as ex:
            first = type(ex).__name__
        try:
            e.set_continuous(True)
            retry = "returned success"
        except Exception as ex:
            retry = type(ex).__name__
        rt.threading.Thread = real_thread
        phantom = s.continuous and not any(t.is_alive() for t in _alive_tx_threads(s))
        try:
            e.stop()
            stop = "ok"
        except Exception as ex:
            stop = f"{type(ex).__name__}: {ex}"
        child_alive = child.poll() is None
        ok = first != "returned success" and not phantom and not child_alive and stop == "ok"
        return ok, (f"first On={first}; retry On={retry}; phantom running worker={phantom}; stop={stop}; "
                    f"native child alive after Stop={child_alive}; unstarted thread joined={bool(_NoStartThread.joined)}")
    finally:
        rt.threading.Thread = real_thread
        try:
            e.shutdown()
        except Exception:
            pass
        if e._session is not None and e._session.host is not None:
            e._session.host.close()


if __name__ == "__main__":
    for name, fn in (("Defect A premature ownership release", defect_a), ("Defect B failed thread startup", defect_b)):
        ok, detail = fn()
        print(f"{'PASS' if ok else 'FAIL'}  {name}: {detail}")
