"""Phase 3.5: native IPC reader-thread ownership (Codex review of de8818a).

REAL native children and REAL reader threads. A reader is held at its last step before thread exit via the host's
``reader_before_exit`` test hook (after its useful work and EOF publication). Assertions read Popen.poll(), the real
streams' .closed and Thread.is_alive(); no sleeps (events and joins only).
"""
import threading
import time

import pytest

from medt_sim.comms import native_host
from medt_sim.comms import runtime as rt
from medt_sim.comms.native_host import MAX_REPLY_QUEUE, NativeHostError
from medt_sim.comms.runtime import CommsEngine, CommsStartRollbackIncomplete, CommsStopTimeout

REAL_HOST = native_host.NativeFirmwareHost
REAL_THREAD = threading.Thread
PIPES = ("stdin", "stdout", "stderr")


class Holder:
    def __init__(self):
        self.gate = {"stdout": threading.Event(), "stderr": threading.Event()}
        self.reached = {"stdout": threading.Event(), "stderr": threading.Event()}
        self.hold = set()

    def hook(self, stream):
        if stream in self.hold:
            self.reached[stream].set()
            self.gate[stream].wait(30)

    def release(self, *streams):
        for s in streams or ("stdout", "stderr"):
            self.gate[s].set()


@pytest.fixture
def env(monkeypatch):
    if native_host.find_executable()[0] is None:
        pytest.skip("native host unavailable")
    holder, hosts = Holder(), []

    class Host(REAL_HOST):
        def __init__(self, *a, **k):
            super().__init__(*a, **k)
            self.test_hooks["reader_before_exit"] = holder.hook
            hosts.append(self)

    monkeypatch.setattr(rt, "NativeFirmwareHost", Host)
    e = CommsEngine(join_timeout_s=0.5, ipc_timeout_s=1.0, close_grace_s=0.3)
    yield e, holder, hosts
    holder.release()
    monkeypatch.setattr(native_host.threading, "Thread", REAL_THREAD)
    for _ in range(3):
        try:
            e.stop()
            break
        except Exception:
            pass
    e.shutdown()
    for h in hosts:
        for r in h.readers.values():
            if r.started:
                r.thread.join(5)
        if h.proc is not None and h.proc.poll() is None:
            h.proc.kill()
            h.proc.wait(5)


def thread_alive(h, stream):
    r = h.readers.get(stream)
    return r is not None and r.started and r.thread.is_alive()


def fully_released(h):
    p = h.proc
    return (p.poll() is not None and all(getattr(p, n).closed for n in PIPES)
            and not thread_alive(h, "stdout") and not thread_alive(h, "stderr"))


def join_reader(h, stream):
    h.readers[stream].thread.join(5)
    assert not h.readers[stream].thread.is_alive()


def fail_reader_start(monkeypatch, stream):
    class FailingStart(REAL_THREAD):
        def start(self):
            if self.name.startswith(f"fw-{stream}-"):
                raise RuntimeError("can't start new thread")
            super().start()

    monkeypatch.setattr(native_host.threading, "Thread", FailingStart)


def normal_start_stop(e, monkeypatch):
    monkeypatch.setattr(native_host.threading, "Thread", REAL_THREAD)
    s = e.start()
    e.send_once()
    e.stop()
    assert fully_released(s.host) and e.session is None


# ------------------------------------------------------------------------------------------------------------ A
def test_a_startup_rollback_keeps_live_stdout_reader_owned(env, monkeypatch):
    e, holder, hosts = env
    holder.hold.add("stdout")
    fail_reader_start(monkeypatch, "stderr")
    with pytest.raises(CommsStartRollbackIncomplete, match=r"native reader thread\(s\) \['stdout'\] alive"):
        e.start()
    h = hosts[0]
    assert holder.reached["stdout"].is_set()
    assert h.proc.poll() is not None and all(getattr(h.proc, n).closed for n in PIPES)  # child + streams gone
    assert thread_alive(h, "stdout") and not h.released  # ... but the reader thread is alive and owned
    assert h.readers["stderr"].state == "start_failed" and h.readers["stderr"].thread.ident is None  # never started
    s = e.session
    assert s is not None and s.host is h and s.state == "start_failed"
    monkeypatch.setattr(native_host.threading, "Thread", REAL_THREAD)
    with pytest.raises(CommsStopTimeout, match="still owns unreleased"):
        e.start()
    assert len(hosts) == 1  # no replacement child
    with pytest.raises(CommsStopTimeout, match=r"\['stdout'\] still alive"):
        e.stop()
    holder.release("stdout")
    join_reader(h, "stdout")
    e.stop()
    assert e.session is None and fully_released(h)
    normal_start_stop(e, monkeypatch)  # Start permitted only now


# ------------------------------------------------------------------------------------------------------------ B / D
@pytest.mark.parametrize("stream", ["stdout", "stderr"])
def test_b_d_normal_stop_with_live_reader(env, monkeypatch, stream):
    e, holder, hosts = env
    holder.hold.add(stream)
    s = e.start()
    h = s.host
    e.send_once()
    with pytest.raises(CommsStopTimeout, match=rf"native reader thread\(s\) \['{stream}'\] still alive"):
        e.stop()
    assert holder.reached[stream].is_set()
    assert h.proc.poll() is not None and all(getattr(h.proc, n).closed for n in PIPES)
    assert thread_alive(h, stream) and h.released is False
    snap = e.snapshot()
    assert f"['{stream}']" in snap["outstanding"] and snap["native_host"]["readers"][stream] == "retiring"
    assert e.session is s and snap["start_permitted"] is False
    with pytest.raises(CommsStopTimeout):
        e.start()
    assert len(hosts) == 1
    holder.release(stream)
    join_reader(h, stream)
    e.stop()
    assert e.session is None and fully_released(h)


# ------------------------------------------------------------------------------------------------------------ C / D
@pytest.mark.parametrize("stream", ["stdout", "stderr"])
def test_c_d_shutdown_with_live_reader(env, stream):
    e, holder, hosts = env
    holder.hold.add(stream)
    s = e.start()
    h = s.host
    r = e.shutdown()
    assert r["released"] is False and f"['{stream}']" in r["outstanding"] and thread_alive(h, stream)
    assert e.session is s  # still reachable
    holder.release(stream)
    join_reader(h, stream)
    r = e.shutdown()
    assert r == {"released": True, "retired": True, "accounting_outstanding": 0, "error": None,
                 "outstanding": None}  # Phase 3.10: retirement reported separately
    assert fully_released(h)  # physical release verified directly (restored in Phase 3.11)


# ------------------------------------------------------------------------------------------------------------ E
def test_e_both_readers_alive(env):
    e, holder, hosts = env
    holder.hold.update({"stdout", "stderr"})
    s = e.start()
    h = s.host
    with pytest.raises(CommsStopTimeout, match=r"\['stdout', 'stderr'\] still alive"):
        e.stop()
    holder.release("stdout")
    join_reader(h, "stdout")
    with pytest.raises(CommsStopTimeout, match=r"\['stderr'\] still alive"):
        e.stop()  # one reader released is not enough
    assert not h.released and e.session is s
    holder.release("stderr")
    join_reader(h, "stderr")
    e.stop()
    assert e.session is None and fully_released(h)


# ------------------------------------------------------------------------------------------------------------ F
@pytest.mark.parametrize("stream", ["stdout", "stderr"])
def test_f_reader_startup_failure(env, monkeypatch, stream):
    e, holder, hosts = env
    fail_reader_start(monkeypatch, stream)
    with pytest.raises(NativeHostError, match=f"{stream} reader"):
        e.start()
    h = hosts[0]
    failed = h.readers[stream]
    assert failed.state == "start_failed" and failed.thread.ident is None  # never started, so never joined
    if stream == "stdout":
        assert "stderr" not in h.readers  # never registered: launch stopped at the first failure
    else:
        assert h.readers["stdout"].state == "terminated"  # the already-started reader was owned and joined
    assert fully_released(h) and e.session is None  # no untracked subprocess, no phantom reader
    normal_start_stop(e, monkeypatch)


# ------------------------------------------------------------------------------------------------------------ G
def test_g_reader_exception_is_recorded_and_cleanup_completes(env, monkeypatch):
    e, holder, hosts = env
    real_popen = native_host.subprocess.Popen

    class FirstLineThenBoom:
        """Phase 3.8: the reader uses bounded readline(); the fault is injected on that primitive."""

        def __init__(self, real):
            self._real, self._calls = real, 0

        def readline(self, *a):
            self._calls += 1
            if self._calls == 1:
                return self._real.readline(*a)  # the real "ready" line
            raise RuntimeError("reader boom")

        def __getattr__(self, n):
            return getattr(self._real, n)

    def popen(*a, **k):
        p = real_popen(*a, **k)
        p.stdout = FirstLineThenBoom(p.stdout)
        return p

    monkeypatch.setattr(native_host.subprocess, "Popen", popen)
    # Phase 3.10: the reader dies right after a valid READY. Made deterministic: the reader has ended before the
    # promotion boundary, so Start must refuse (never a running session with a dead reader) and roll back.
    e._test_hooks["comms_before_promotion"] = lambda s: s.host.readers["stdout"].thread.join(5)
    with pytest.raises(NativeHostError, match="before the session became operational"):
        e.start()
    e._test_hooks.clear()
    h = hosts[-1]
    assert "reader boom" in h.readers["stdout"].error and h.readers["stdout"].state == "terminated"
    assert e.session is None and h.proc.poll() is not None and h.proc.stdout._real.closed
    assert not thread_alive(h, "stdout") and not thread_alive(h, "stderr")


def test_g_malformed_reply_fails_the_host_truthfully(env):
    e, holder, hosts = env
    s = e.start()
    h = s.host
    h._replies.put("this is not json")  # a stray malformed line arrives before the next reply
    with pytest.raises(NativeHostError, match="malformed native reply"):
        e.send_once()
    assert h.failed and s.state == "error"
    with pytest.raises(NativeHostError):
        h.state()  # the desynchronised host is never reused
    e.stop()
    assert e.session is None and fully_released(h)


def test_g_cleanup_with_full_reply_queue_and_no_consumer(env):
    e, holder, hosts = env
    s = e.start()
    h = s.host
    for _ in range(MAX_REPLY_QUEUE):  # replies pending, nobody consuming any more
        h._replies.put_nowait('{"ok": true}')
    assert h._replies.full()
    t0 = time.perf_counter()
    e.stop()  # the reader's EOF hand-off must not wait for a consumer that will never come
    assert time.perf_counter() - t0 < h.timeout_s  # bounded well below the per-item IPC timeout
    assert e.session is None and fully_released(h) and h._replies.qsize() <= MAX_REPLY_QUEUE


def test_g_child_exit_eof_path(env):
    e, holder, hosts = env
    s = e.start()
    h = s.host
    h.proc.kill()
    h.proc.wait(5)
    join_reader(h, "stdout")  # EOF reached: the reader ends on its own
    assert h.failed and s.state == "error"  # Phase 3.9: unexpected EOF fails the host and halts the session at once
    with pytest.raises((NativeHostError, RuntimeError), match="exited unexpectedly|not running|no running"):
        e.send_once()
    e.stop()
    assert fully_released(h) and e.session is None


# ------------------------------------------------------------------------------------------------------------ H
def test_h_existing_normal_lifecycle(env, monkeypatch):
    e, holder, hosts = env
    s = e.start()
    assert s.host.reader_state() == {"stdout": "running", "stderr": "running"}
    e.send_once()
    e.set_continuous(True)
    w = s.workers[0]
    e.set_continuous(False)
    assert not w.thread.is_alive()
    e.stop()
    assert fully_released(s.host)
    # startup rollback (invalid handshake) releases readers too, and admits a replacement afterwards
    real_hs = REAL_HOST.handshake

    def bad_handshake(self):
        REAL_HOST._wait_reply(self)
        self._replies.put('{"ok": false}')
        return real_hs(self)

    monkeypatch.setattr(REAL_HOST, "handshake", bad_handshake)
    with pytest.raises(NativeHostError, match="invalid startup handshake"):
        e.start()
    assert fully_released(hosts[-1]) and e.session is None
    monkeypatch.setattr(REAL_HOST, "handshake", real_hs)
    s2 = e.start()  # replacement
    e.send_once()
    r = e.shutdown()
    assert r["released"] is True and fully_released(s2.host)
    for h in hosts:
        assert fully_released(h)
    assert [t.name for t in threading.enumerate() if t.name.startswith(("fw-", "comms-tx-"))] == []
