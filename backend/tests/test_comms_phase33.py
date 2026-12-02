"""Phase 3.3: complete native resource cleanup and Off/On concurrency (Codex review of 0ea49ab).

Every test uses a REAL native child. Process state is asserted with Popen.poll(), pipe state with the real streams'
``.closed``, threads with Thread.is_alive()/join. Interleavings are forced with events; no sleeps.
"""
import threading

import pytest

from medt_sim.comms import native_host
from medt_sim.comms.runtime import CommsBusy, CommsEngine, CommsStopTimeout, EXITED, RETIRING

PIPES = ("stdin", "stdout", "stderr")


@pytest.fixture
def ce():
    if native_host.find_executable()[0] is None:
        pytest.skip("native host unavailable")
    e = CommsEngine(join_timeout_s=0.5, ipc_timeout_s=2.0)
    e._procs = []
    yield e
    e._test_hooks.clear()
    for _ in range(3):
        try:
            e.shutdown()
            break
        except Exception:
            pass
    for p in e._procs:  # never leak from a failed test
        if p.poll() is None:
            p.kill()
            p.wait(5)
        for n in PIPES:
            try:
                _real(getattr(p, n)).close()
            except Exception:
                pass


def _real(stream):
    return getattr(stream, "_real", stream)


class Pipe:
    """Proxy around a REAL pipe: counts close() calls and can fail the first ``fail`` of them.
    ``closed`` always reports the real stream's state."""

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


def start(ce):
    s = ce.start()
    ce._procs.append(s.host.proc)
    return s


def real_closed(p):
    return {n: _real(getattr(p, n)).closed for n in PIPES}


def wrap_pipes(p, **fail):
    for n in PIPES:
        setattr(p, n, Pipe(getattr(p, n), fail.get(n, 0)))


def wait_raises_after_real_exit(p):
    real_wait = p.wait

    def wait(timeout=None):
        real_wait(timeout)  # the child REALLY exits (QUIT has been written)
        raise OSError("injected: Popen.wait failed")

    p.wait = wait
    return real_wait


def reader_threads(s):
    return [t for t in threading.enumerate() if t.name in (f"fw-stdout-{s.id[:8]}", f"fw-stderr-{s.id[:8]}")]


def tx_threads(s):
    return [t for t in threading.enumerate() if t.name.startswith(f"comms-tx-{s.id[:8]}") and t.is_alive()]


# --------------------------------------------------------------------------------------------------------- A
def test_a_wait_raises_after_real_exit_pipes_still_closed(ce):
    s = start(ce)
    p = s.host.proc
    wrap_pipes(p)
    wait_raises_after_real_exit(p)
    ce.stop()  # every resource is actually released, so Stop may succeed
    assert p.poll() is not None  # authoritative: the real child exited
    assert real_closed(p) == {"stdin": True, "stdout": True, "stderr": True}
    assert all(getattr(p, n).close_calls == 1 for n in PIPES)  # three independent close attempts
    assert ce.session is None and s.state == "stopped"
    assert any("Popen.wait failed" in e for e in s.host.cleanup_errors)  # recorded, not lost
    assert "cleanup errors" in s.error and s.host.released


def test_a_child_already_exited_before_stop(ce):
    s = start(ce)
    p = s.host.proc
    p.kill()
    p.wait(5)
    wrap_pipes(p)
    ce.stop()
    assert real_closed(p) == {n: True for n in PIPES} and ce.session is None


# --------------------------------------------------------------------------------------------------------- B
@pytest.mark.parametrize("bad", PIPES)
def test_b_single_pipe_close_failure_is_isolated_and_retried(ce, bad):
    s = start(ce)
    p = s.host.proc
    wrap_pipes(p, **{bad: 1})
    with pytest.raises(CommsStopTimeout, match=rf"\['{bad}'\] still open"):
        ce.stop()
    state = real_closed(p)
    assert state[bad] is False and all(state[n] for n in PIPES if n != bad)  # the other two were still closed
    assert ce.session is s and s.state == "retiring" and s.host is not None and not s.host.released  # recoverable
    assert p.poll() is not None
    ce.stop()  # retry: only the outstanding stream is touched
    assert real_closed(p) == {n: True for n in PIPES} and ce.session is None and s.state == "stopped"
    assert getattr(p, bad).close_calls == 2
    assert all(getattr(p, n).close_calls == 1 for n in PIPES if n != bad)  # closed streams never touched again
    assert any("injected pipe close failure" in e for e in s.cleanup_errors)


# --------------------------------------------------------------------------------------------------------- C
def test_c_repeated_stop_after_wait_failure_codex_reproduction(ce):
    """Codex: wait() raises after the real child exited. Combined with an outstanding stream, the first Stop must
    keep ownership and the second must finish the cleanup."""
    s = start(ce)
    p = s.host.proc
    wrap_pipes(p, stderr=1)
    real_wait = wait_raises_after_real_exit(p)
    with pytest.raises(CommsStopTimeout) as ei:
        ce.stop()
    assert "Popen.wait failed" in str(ei.value) and "['stderr'] still open" in str(ei.value)
    assert ce.session is s and p.poll() is not None and real_closed(p)["stderr"] is False  # ownership kept
    p.wait = real_wait
    ce.stop()
    assert ce.session is None and real_closed(p) == {n: True for n in PIPES} and p.poll() is not None
    for t in reader_threads(s):
        t.join(5)
    assert reader_threads(s) == [] and tx_threads(s) == []  # nothing orphaned


# --------------------------------------------------------------------------------------------------------- D
class DropQuit(Pipe):
    def write(self, data):
        if data.startswith("QUIT"):
            return len(data)  # swallowed: the child is NOT asked to exit
        return self._real.write(data)


def test_d_child_still_alive_keeps_host_and_streams(ce):
    s = start(ce)
    p = s.host.proc
    p.stdin = DropQuit(p.stdin)

    def failing_wait(timeout=None):
        raise OSError("injected: wait failed, child alive")

    p.wait = failing_wait
    p.terminate = lambda: None  # the child survives every escalation step
    p.kill = lambda: None
    with pytest.raises(CommsStopTimeout, match="still alive"):
        ce.stop()
    assert p.poll() is None  # really alive
    assert real_closed(p) == {n: False for n in PIPES}  # IPC streams never closed under a live child
    assert ce.session is s and s.host is not None and not s.host.released
    assert any("wait failed, child alive" in e for e in s.host.cleanup_errors)
    assert ce.snapshot()["state"] == "retiring"
    for name in ("wait", "terminate", "kill"):
        delattr(p, name)
    p.kill()  # the child really terminates
    p.wait(5)
    ce.stop()  # retry completes
    assert ce.session is None and real_closed(p) == {n: True for n in PIPES}


# --------------------------------------------------------------------------------------------------------- E
def test_e_off_completion_ignores_replacement_worker(ce):
    s = start(ce)
    ce.set_continuous(True)
    w1 = s.workers[0]
    real_reap, paused, resume = ce._reap, threading.Event(), threading.Event()
    calls = {"n": 0}

    def reap(sess):
        out = real_reap(sess)
        if threading.current_thread().name == "off-op":
            calls["n"] += 1
            if calls["n"] == 2:  # after Off joined worker 1, before its completion check
                paused.set()
                resume.wait(10)
        return out

    ce._reap = reap
    result = {}

    def off():
        try:
            ce.set_continuous(False)
            result["off"] = "ok"
        except Exception as e:
            result["off"] = e

    t = threading.Thread(target=off, name="off-op")
    t.start()
    assert paused.wait(10)
    assert not w1.thread.is_alive()
    ce.set_continuous(True)  # worker 1 confirmed dead and reaped -> replacement worker 2
    w2 = [w for w in s.workers if w is not w1][0]
    resume.set()
    t.join(10)
    assert result["off"] == "ok"  # success for worker 1; no false timeout for worker 2
    assert w2.thread.is_alive() and not w2.token.is_set() and w2.state != RETIRING  # untouched by Off
    assert tx_threads(s) == [w2.thread] and w1.state == EXITED  # no overlap
    ce._reap = real_reap
    ce.set_continuous(False)
    assert not w2.thread.is_alive()


# --------------------------------------------------------------------------------------------------------- F
def test_f_targeted_worker_alive_past_timeout(ce):
    s = start(ce)
    gate = threading.Event()
    n = {"k": 0}

    def hold_first_exit():
        n["k"] += 1
        if n["k"] == 1:
            gate.wait(10)

    ce._test_hooks["comms_worker_exit"] = hold_first_exit
    ce.set_continuous(True)
    w1 = s.workers[0]
    with pytest.raises(CommsStopTimeout, match=r"Off #\d+: continuous worker\(s\) \[1\]"):
        ce.set_continuous(False)
    assert s.workers == [w1] and w1.thread.is_alive()
    with pytest.raises(CommsBusy):
        ce.set_continuous(True)
    with pytest.raises(CommsStopTimeout):
        ce.stop()
    p = s.host.proc
    assert ce.session is s and p.poll() is None and real_closed(p) == {n_: False for n_ in PIPES}
    gate.set()
    w1.thread.join(5)
    ce.stop()
    assert ce.session is None and p.poll() is not None and real_closed(p) == {n_: True for n_ in PIPES}


# --------------------------------------------------------------------------------------------------------- G
def test_g_repeated_lifecycle_operations(ce):
    s = start(ce)
    for _ in range(3):
        ce.set_continuous(False)  # repeated Off with nothing running
    ce.set_continuous(True)
    ce.set_continuous(False)  # On -> Off
    ce.set_continuous(True)  # Off -> On
    assert len(tx_threads(s)) == 1
    # Stop during Off: Off paused after joining its worker, Stop runs to completion, then Off resumes
    real_reap, paused, resume = ce._reap, threading.Event(), threading.Event()
    calls = {"n": 0}

    def reap(sess):
        out = real_reap(sess)
        if threading.current_thread().name == "off-op":
            calls["n"] += 1
            if calls["n"] == 2:
                paused.set()
                resume.wait(10)
        return out

    ce._reap = reap
    res = {}
    t = threading.Thread(target=lambda: res.setdefault("off", _call(ce.set_continuous, False)), name="off-op")
    t.start()
    assert paused.wait(10)
    p1 = s.host.proc
    ce.stop()
    resume.set()
    t.join(10)
    ce._reap = real_reap
    assert res["off"] == "ok" and ce.session is None and p1.poll() is not None
    assert real_closed(p1) == {n: True for n in PIPES}
    # session replacement; Stop after a partial pipe closure; repeated Stop during cleanup
    s2 = start(ce)
    p2 = s2.host.proc
    assert p2.pid != p1.pid and s2.workers == []
    wrap_pipes(p2, stdout=2)
    for _ in range(2):
        with pytest.raises(CommsStopTimeout, match="still open"):
            ce.stop()
        assert ce.session is s2
    ce.stop()
    assert ce.session is None and real_closed(p2) == {n: True for n in PIPES}
    # worker exception + native process exit under a running worker
    s3 = start(ce)
    ce.set_continuous(True)
    w = s3.workers[0]
    s3.host.proc.kill()
    w.thread.join(5)
    assert not w.thread.is_alive() and w.error
    ce.stop()
    p3 = s3.host.proc
    assert ce.session is None and p3.poll() is not None and real_closed(p3) == {n: True for n in PIPES}
    # nothing orphaned from any session
    for x in (s, s2, s3):
        for th in reader_threads(x):
            th.join(5)
        assert tx_threads(x) == [] and reader_threads(x) == []
    assert all(p.poll() is not None for p in ce._procs)


def _call(fn, *a):
    try:
        fn(*a)
        return "ok"
    except Exception as e:
        return e
