"""Phase 3.4: transactional native startup and unified resource ownership (Codex review of 0ae401e).

REAL native children throughout. Faults wrap the real Popen and its real pipes (``closed`` always reports the real
stream); the real handshake/timeout/EOF code paths run. Assertions read Popen.poll(), the real streams' .closed and
Thread.is_alive(), never only status fields.
"""
import threading
import time

import pytest

from medt_sim.comms import native_host
from medt_sim.comms import runtime as rt
from medt_sim.comms.native_host import NativeHostError
from medt_sim.comms.runtime import CommsEngine, CommsStartRollbackIncomplete, CommsStopTimeout, CommsWorkerStartFailed

PIPES = ("stdin", "stdout", "stderr")
REAL_HOST = native_host.NativeFirmwareHost


class Pipe:
    """Proxy around a REAL pipe: close() fails while ``fail`` > 0; counts attempts; ``closed`` is the real state."""

    def __init__(self, real, fail=0):
        self._real, self.fail, self.close_calls = real, fail, 0

    def close(self):
        self.close_calls += 1
        if self.fail:
            self.fail -= 1
            raise OSError("injected pipe close failure")
        self._real.close()

    @property
    def closed(self):
        return self._real.closed

    def __getattr__(self, name):
        return getattr(self._real, name)


class DropQuit(Pipe):
    def write(self, data):
        return len(data) if data.startswith("QUIT") else self._real.write(data)


def real(stream):
    return getattr(stream, "_real", stream)


def real_closed(p):
    return {n: real(getattr(p, n)).closed for n in PIPES}


def make_host(created, *, handshake="ok", pipes=None, unkillable=False):
    """A NativeFirmwareHost whose real child/pipes get faults injected right after the real launch."""

    class Host(REAL_HOST):
        def launch(self):
            try:
                super().launch()
            finally:
                if self.proc is not None:  # record every acquired child, even when launch fails part-way
                    created.append(self)
            p = self.proc
            for n, fail in (pipes or {}).items():
                setattr(p, n, Pipe(getattr(p, n), fail))
            if unkillable:
                p.stdin = DropQuit(p.stdin)
                p.terminate = lambda: None
                p.kill = lambda: None

        def handshake(self):
            if handshake == "ok":
                return super().handshake()
            REAL_HOST._wait_reply(self)  # consume the child's REAL ready line
            if handshake == "invalid":
                self._replies.put('{"ok": false, "cmd": "garbage"}')
            elif handshake == "malformed":
                self._replies.put("this is not json")
            elif handshake == "exit":
                self.proc.kill()  # the real child exits during startup
                self.proc.wait(5)
            # "timeout": nothing further arrives -> the real bounded wait times out
            return super().handshake()

    return Host


@pytest.fixture
def env(monkeypatch):
    if native_host.find_executable()[0] is None:
        pytest.skip("native host unavailable")
    created = []
    e = CommsEngine(join_timeout_s=0.5, ipc_timeout_s=0.5, close_grace_s=0.2)

    def use(**kw):
        monkeypatch.setattr(rt, "NativeFirmwareHost", make_host(created, **kw))

    def restore():
        monkeypatch.setattr(rt, "NativeFirmwareHost", REAL_HOST)

    yield e, created, use, restore
    restore()
    for h in created:  # undo faults so teardown can never leak
        p = h.proc
        for n in ("terminate", "kill"):
            p.__dict__.pop(n, None)
        for n in PIPES:
            st = getattr(p, n)
            if isinstance(st, Pipe):
                st.fail = 0
    for _ in range(3):
        try:
            e.stop()
            break
        except Exception:
            pass
    e.shutdown()
    for h in created:
        p = h.proc
        if p.poll() is None:
            p.kill()
            p.wait(5)
        for n in PIPES:
            try:
                real(getattr(p, n)).close()
            except Exception:
                pass


def released_everything(h):
    return h.proc.poll() is not None and all(real_closed(h.proc).values())


def normal_start_stop(e, restore):
    restore()
    s = e.start()
    assert s.state == "running" and s.host.proc.poll() is None
    e.stop()
    assert released_everything(s.host) and e.session is None


# ---------------------------------------------------------------------------------------------------------- A
def test_a_invalid_handshake_clean_rollback(env):
    e, created, use, restore = env
    use(handshake="invalid")
    with pytest.raises(NativeHostError, match="invalid startup handshake"):
        e.start()
    h = created[0]
    assert released_everything(h)  # child exited, all three real pipes closed
    assert e.session is None and e.snapshot()["start_permitted"] is True
    assert "comms start failed" in e.snapshot()["error"]
    normal_start_stop(e, restore)  # another Start is permitted


# ---------------------------------------------------------------------------------------------------------- B
@pytest.mark.parametrize("bad", PIPES)
def test_b_persistent_pipe_close_failure_keeps_ownership(env, bad):
    e, created, use, restore = env
    use(handshake="invalid", pipes={n: (10**6 if n == bad else 0) for n in PIPES})
    with pytest.raises(CommsStartRollbackIncomplete) as ei:
        e.start()
    msg = str(ei.value)
    assert "invalid startup handshake" in msg and f"['{bad}'] open" in msg
    h = created[0]
    state = real_closed(h.proc)
    assert h.proc.poll() is not None and state[bad] is False and all(state[n] for n in PIPES if n != bad)
    s = e.session
    assert s is not None and s.host is h and s.state == "start_failed"  # provisional session still owns it
    snap = e.snapshot()
    assert snap["state"] == "start_failed" and snap["start_permitted"] is False and bad in snap["outstanding"]
    restore()
    with pytest.raises(CommsStopTimeout, match="still owns unreleased"):
        e.start()  # replacement refused ...
    assert len(created) == 1  # ... and no second child was launched
    with pytest.raises(CommsStopTimeout, match=rf"\['{bad}'\] still open"):
        e.stop()  # retried, still failing: ownership kept
    assert e.session is s and s.state == "start_failed"
    getattr(h.proc, bad).fail = 0  # fault removed
    e.stop()
    assert e.session is None and released_everything(h)
    assert getattr(h.proc, bad).close_calls == 3 and all(getattr(h.proc, n).close_calls == 1 for n in PIPES if n != bad)
    normal_start_stop(e, restore)


# ---------------------------------------------------------------------------------------------------------- C
def test_c_invalid_handshake_with_failed_termination(env):
    e, created, use, restore = env
    use(handshake="invalid", unkillable=True)
    with pytest.raises(CommsStartRollbackIncomplete) as ei:
        e.start()
    msg = str(ei.value)
    assert "invalid startup handshake" in msg and "native process alive" in msg  # both failures reported
    h = created[0]
    assert h.proc.poll() is None and real_closed(h.proc) == {n: False for n in PIPES}  # child + streams owned
    assert e.session is not None and e.session.host is h
    with pytest.raises(CommsStopTimeout, match="native host did not terminate"):
        e.stop()  # cannot claim complete cleanup
    restore()
    with pytest.raises(CommsStopTimeout):
        e.start()
    assert len(created) == 1  # no second child admitted
    for n in ("terminate", "kill"):
        del h.proc.__dict__[n]  # fault removed
    h.proc.stdin = h.proc.stdin._real
    e.stop()
    assert e.session is None and released_everything(h)
    normal_start_stop(e, restore)


# ---------------------------------------------------------------------------------------------------------- D
def test_d_handshake_timeout_is_bounded_and_cleaned(env):
    e, created, use, restore = env
    use(handshake="timeout")
    t0 = time.perf_counter()
    with pytest.raises(NativeHostError, match="IPC timeout"):
        e.start()
    assert time.perf_counter() - t0 < 5.0  # bounded (ipc 0.5 s + bounded close)
    h = created[0]
    assert released_everything(h) and e.session is None


def test_d_handshake_timeout_with_unreleased_stream_stays_owned(env):
    e, created, use, restore = env
    use(handshake="timeout", pipes={"stdout": 1})
    with pytest.raises(CommsStartRollbackIncomplete, match="IPC timeout"):
        e.start()
    h = created[0]
    assert e.session is not None and h.proc.poll() is not None and real_closed(h.proc)["stdout"] is False
    e.stop()
    assert e.session is None and released_everything(h)  # no orphaned child or stream


# ---------------------------------------------------------------------------------------------------------- E
def test_e_process_launch_failure(env, monkeypatch):
    e, created, use, restore = env

    def no_popen(*a, **k):
        raise OSError("injected: CreateProcess failed")

    monkeypatch.setattr(native_host.subprocess, "Popen", no_popen)
    with pytest.raises(NativeHostError, match="could not start native host"):
        e.start()
    assert e.session is None  # no phantom child ownership
    monkeypatch.undo()
    normal_start_stop(e, restore)


def test_e_host_side_ipc_initialisation_failure_after_launch(env, monkeypatch):
    e, created, use, restore = env
    use()
    real_thread = threading.Thread

    class NoStderrReader(real_thread):
        def start(self):
            if self.name.startswith("fw-stderr-"):
                raise RuntimeError("can't start new thread")
            super().start()

    monkeypatch.setattr(native_host.threading, "Thread", NoStderrReader)
    with pytest.raises(NativeHostError, match="host-side IPC initialisation failed"):
        e.start()
    monkeypatch.setattr(native_host.threading, "Thread", real_thread)
    h = created[0]
    assert released_everything(h) and e.session is None  # the already-acquired child was still released
    normal_start_stop(e, restore)


# ---------------------------------------------------------------------------------------------------------- F
def test_f_child_exit_during_startup(env):
    e, created, use, restore = env
    use(handshake="exit")
    with pytest.raises(NativeHostError, match="exited unexpectedly"):
        e.start()
    h = created[0]
    assert released_everything(h) and e.session is None


def test_f_child_exit_during_startup_incomplete_cleanup_is_retryable(env):
    e, created, use, restore = env
    use(handshake="exit", pipes={"stderr": 1})
    with pytest.raises(CommsStartRollbackIncomplete, match="exited unexpectedly"):
        e.start()
    h = created[0]
    assert h.proc.poll() is not None and real_closed(h.proc)["stderr"] is False and e.session is not None
    e.stop()
    assert released_everything(h) and e.session is None


def test_f_malformed_handshake(env):
    e, created, use, restore = env
    use(handshake="malformed")
    with pytest.raises(NativeHostError, match="malformed startup handshake"):
        e.start()
    assert released_everything(created[0]) and e.session is None


# ---------------------------------------------------------------------------------------------------------- G
def test_g_multiple_cleanup_failures_release_progressively(env):
    e, created, use, restore = env
    use(handshake="invalid", pipes={"stdin": 2, "stdout": 1, "stderr": 0})
    with pytest.raises(CommsStartRollbackIncomplete) as ei:
        e.start()
    assert "['stdin', 'stdout'] open" in str(ei.value)
    h = created[0]
    p = h.proc
    assert real_closed(p) == {"stdin": False, "stdout": False, "stderr": True}  # independent attempts
    with pytest.raises(CommsStopTimeout, match=r"\['stdin'\] still open"):
        e.stop()
    assert real_closed(p) == {"stdin": False, "stdout": True, "stderr": True} and e.session is not None
    e.stop()
    assert real_closed(p) == {n: True for n in PIPES} and e.session is None
    assert (p.stdin.close_calls, p.stdout.close_calls, p.stderr.close_calls) == (3, 2, 1)
    errs = " ".join(e._last.cleanup_errors if e._last else [])
    assert errs.count("injected pipe close failure") >= 3


# ---------------------------------------------------------------------------------------------------------- H
def test_h_existing_successful_lifecycle(env, monkeypatch):
    e, created, use, restore = env
    restore()
    s = e.start()
    e.set_continuous(True)
    w = s.workers[0]
    e.set_continuous(False)
    assert not w.thread.is_alive()

    class FailingThread(threading.Thread):
        def start(self):
            raise RuntimeError("can't start new thread")

    monkeypatch.setattr(rt.threading, "Thread", FailingThread)
    with pytest.raises(CommsWorkerStartFailed):
        e.set_continuous(True)
    monkeypatch.undo()
    e.set_continuous(True)
    w2 = s.workers[0]
    e.stop()  # stop with an active worker (IPC each tick)
    assert not w2.thread.is_alive() and s.host.proc.poll() is not None and all(real_closed(s.host.proc).values())
    s2 = e.start()  # replacement
    assert s2.host.proc.pid != s.host.proc.pid and s2.workers == []
    e.stop()
    assert all(real_closed(s2.host.proc).values()) and s2.host.proc.poll() is not None


# ---------------------------------------------------------------------------------------------------------- I
def test_i_application_shutdown_uses_ownership_aware_cleanup(env):
    e, created, use, restore = env
    use(handshake="invalid", pipes={"stdin": 10**6})
    with pytest.raises(CommsStartRollbackIncomplete):
        e.start()
    h = created[0]
    r = e.shutdown()
    assert r["released"] is False and "stdin" in r["outstanding"] and r["error"]  # truthful, not silent
    assert e.session is not None and e.session.host is h  # still reachable
    h.proc.stdin.fail = 0
    r = e.shutdown()
    assert r == {"released": True, "retired": True, "accounting_outstanding": 0, "error": None,
                 "outstanding": None}  # Phase 3.10: retirement reported separately
    assert released_everything(h)  # physical release verified directly (restored in Phase 3.11)


def test_i_api_reports_rollback_and_refuses_replacement(env):
    from fastapi.testclient import TestClient
    from medt_sim.api import create_app
    from medt_sim.engine import Engine
    e, created, use, restore = env
    use(handshake="invalid", pipes={"stderr": 10**6})
    H = {"X-MEDT-Token": "t", "Origin": "http://127.0.0.1:8765"}
    vision = Engine()
    try:
        with TestClient(create_app(vision, serve_frontend=False, token="t", comms=e), base_url="http://127.0.0.1:8765") as c:
            assert c.post("/api/comms/start", headers={"Origin": "http://127.0.0.1:8765"}).status_code == 403
            r = c.post("/api/comms/start", headers=H)
            assert r.status_code == 500 and r.json()["error"] == "start_rollback_incomplete"
            st = c.get("/api/comms/status").json()
            assert st["state"] == "start_failed" and st["start_permitted"] is False and "stderr" in st["outstanding"]
            assert "invalid startup handshake" in st["startup_error"]
            r2 = c.post("/api/comms/start", headers=H)
            assert r2.status_code == 500 and r2.json()["error"] == "stop_timeout" and len(created) == 1
            created[0].proc.stderr.fail = 0
            assert c.post("/api/comms/stop", headers=H).status_code == 200
            assert c.get("/api/comms/status").json()["start_permitted"] is True
    finally:
        vision.shutdown()
    assert released_everything(created[0])
