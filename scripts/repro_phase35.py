"""Phase 3.5 reproductions of Codex's held-reader findings on de8818a (needs the native host).

The REAL stdout reader thread is paused immediately before it publishes EOF (its reply queue's put(None) waits on a
gate). The child has exited and stdin/stdout/stderr are closed, yet the reader thread is still alive. Each path must
NOT report complete release (and must not admit a replacement Start) while that thread lives.
Works on both the reviewed baseline and the remediation.  Run:  PYTHONPATH=backend python scripts/repro_phase35.py
"""
import queue
import threading

from medt_sim.comms import native_host
from medt_sim.comms import runtime as rt
from medt_sim.comms.runtime import CommsEngine

REAL_HOST = native_host.NativeFirmwareHost
REAL_THREAD = threading.Thread


class GatedEOFQueue(queue.Queue):
    def __init__(self, maxsize, gate, at_eof):
        super().__init__(maxsize)
        self.gate, self.at_eof = gate, at_eof

    def put(self, item, block=True, timeout=None):
        if item is None:
            self.at_eof.set()
            self.gate.wait(30)  # the real reader thread is held here, alive, after the child and pipes are gone
        return super().put(item, block, timeout)


def host_class(gate, at_eof, hosts):
    class Host(REAL_HOST):
        def __init__(self, *a, **k):
            super().__init__(*a, **k)
            self._replies = GatedEOFQueue(native_host.MAX_REPLY_QUEUE, gate, at_eof)
            hosts.append(self)
    return Host


def stdout_reader(owner):
    return [t for t in threading.enumerate() if t.name == f"fw-stdout-{owner[:8]}"]


def scenario(kind):
    gate, at_eof, hosts = threading.Event(), threading.Event(), []
    rt.NativeFirmwareHost = host_class(gate, at_eof, hosts)
    e = CommsEngine(join_timeout_s=0.3, ipc_timeout_s=1.0)
    try:
        if kind == "rollback":
            class NoStderrReader(REAL_THREAD):
                def start(self):
                    if self.name.startswith("fw-stderr-"):
                        raise RuntimeError("can't start new thread")
                    super().start()
            native_host.threading.Thread = NoStderrReader
            try:
                e.start()
                first = "started"
            except Exception as ex:
                first = type(ex).__name__
            native_host.threading.Thread = REAL_THREAD
        else:
            e.start()
            first = "started"
        h = hosts[0]
        p = h.proc
        if kind == "stop":
            try:
                e.stop()
                first = "Stop returned success"
            except Exception as ex:
                first = f"Stop raised {type(ex).__name__}"
        elif kind == "shutdown":
            r = e.shutdown()
            first = f"shutdown released={r['released'] if isinstance(r, dict) else r}"
        at_eof.wait(5)
        reader_alive = any(t.is_alive() for t in stdout_reader(h.owner))
        streams_closed = all(getattr(p, n).closed for n in ("stdin", "stdout", "stderr"))
        still_owned = e.session is not None and e.session.host is h
        n = len(hosts)
        replacement = "not attempted"
        if kind != "shutdown":
            rt.NativeFirmwareHost = REAL_HOST
            try:
                e.start()
                replacement = "ADMITTED"
                e.stop()
            except Exception as ex:
                replacement = f"refused ({type(ex).__name__})"
        claimed_release = not still_owned
        ok = not (reader_alive and claimed_release) and replacement != "ADMITTED"
        return ok, (f"{first}; child exited={p.poll() is not None}; streams closed={streams_closed}; "
                    f"stdout reader alive={reader_alive}; session still owns host={still_owned}; replacement Start={replacement}")
    finally:
        native_host.threading.Thread = REAL_THREAD
        rt.NativeFirmwareHost = REAL_HOST
        gate.set()
        for _ in range(3):
            try:
                e.stop()
                break
            except Exception:
                pass
        try:
            e.shutdown()
        except Exception:
            pass
        for h in hosts:
            for t in stdout_reader(h.owner):
                t.join(5)


if __name__ == "__main__":
    for name, kind in (("1 startup rollback (stderr reader failed)", "rollback"), ("2 normal Stop", "stop"),
                       ("3 application shutdown", "shutdown")):
        ok, detail = scenario(kind)
        print(f"{'PASS' if ok else 'FAIL'}  {name}: {detail}")
    print("native reader threads left:", sum(1 for t in threading.enumerate() if t.name.startswith("fw-")))
