"""Phase 3.2: B-03 worker ownership and native process cleanup (Codex review of 89f9d8d).

Deterministic: interleavings are forced with events and controlled thread classes; liveness is asserted with
Thread.is_alive()/join and native child state with Popen.poll(), not only internal status fields.
"""
import threading

import pytest

from medt_sim.comms import native_host
from medt_sim.comms import runtime as rt
from medt_sim.comms.runtime import (CommsBusy, CommsEngine, CommsStopTimeout, CommsWorkerStartFailed, EXITED,
                                    RETIRING, RUNNING, START_FAILED, TxWorker)

JOIN = 0.3


@pytest.fixture
def ce():
    if native_host.find_executable()[0] is None:
        pytest.skip("native host unavailable")
    e = CommsEngine(join_timeout_s=JOIN, ipc_timeout_s=2.0)
    procs = []
    e._procs = procs
    yield e
    e._test_hooks.clear()
    for _ in range(3):
        try:
            e.shutdown()
            break
        except Exception:
            pass
    s = e._session or e._last
    if s is not None and s.host is not None:
        s.host.close()


def start(ce):
    s = ce.start()
    ce._procs.append(s.host.proc)
    return s


def tx_threads(s):
    return [t for t in threading.enumerate() if t.name.startswith(f"comms-tx-{s.id[:8]}") and t.is_alive()]


def child_alive(s):
    return s.host.proc.poll() is None


def block_at_worker_exit(ce):
    """Hold the FIRST worker after its loop body has finished (its final cleanup), before the thread exits."""
    gate, reached, n = threading.Event(), threading.Event(), {"k": 0}

    def hook():
        n["k"] += 1
        if n["k"] == 1:
            reached.set()
            gate.wait(10)

    ce._test_hooks["comms_worker_exit"] = hook
    return gate, reached


# ----------------------------------------------------------------------------------------------------- Test A
def test_a_ownership_kept_until_thread_terminates_then_one_replacement(ce):
    s = start(ce)
    gate, reached = block_at_worker_exit(ce)
    ce.set_continuous(True)
    w1 = s.workers[0]
    with pytest.raises(CommsStopTimeout, match=r"\[1\]"):
        ce.set_continuous(False)
    assert reached.is_set() and w1.body_done and w1.thread.is_alive()  # body finished, thread still alive
    assert s.workers == [w1] and w1.state == RETIRING  # still owned
    with pytest.raises(CommsBusy, match="still retiring"):
        ce.set_continuous(True)
    assert tx_threads(s) == [w1.thread]  # no replacement thread
    gate.set()
    w1.thread.join(5)
    assert not w1.thread.is_alive()
    ce.set_continuous(True)  # reaps w1 (confirmed dead) and starts exactly one replacement
    assert w1.state == EXITED and w1 not in s.workers
    assert [w.id for w in s.workers] == [2] and len(tx_threads(s)) == 1 and s.workers[0].thread.is_alive()
    ce.set_continuous(False)
    assert tx_threads(s) == []


def test_a_stop_cannot_succeed_while_old_thread_alive(ce):
    s = start(ce)
    gate, reached = block_at_worker_exit(ce)
    ce.set_continuous(True)
    w1 = s.workers[0]
    with pytest.raises(CommsStopTimeout):
        ce.set_continuous(False)
    with pytest.raises(CommsStopTimeout, match=r"worker\(s\) \[1\] still alive"):
        ce.stop()
    assert ce.session is s and s.state == "retiring" and w1.thread.is_alive()
    assert child_alive(s)  # not closed while an owned worker is alive
    gate.set()
    w1.thread.join(5)
    ce.stop()  # retry succeeds once the thread is confirmed dead
    assert ce.session is None and s.state == "stopped" and s.workers == [] and w1.state == EXITED
    assert not child_alive(s) and tx_threads(s) == []


# ----------------------------------------------------------------------------------------------------- Test B
class FailingThread(threading.Thread):
    joins = 0

    def start(self):
        raise RuntimeError("can't start new thread")

    def join(self, timeout=None):
        FailingThread.joins += 1
        return super().join(timeout)


def test_b_failed_startup_no_phantom_worker_and_later_on_succeeds(ce, monkeypatch):
    s = start(ce)
    FailingThread.joins = 0
    monkeypatch.setattr(rt.threading, "Thread", FailingThread)
    with pytest.raises(CommsWorkerStartFailed, match="can't start new thread"):
        ce.set_continuous(True)
    assert s.workers == [] and not s.continuous  # no phantom running worker
    log = ce.snapshot()["session"]["worker_log"]
    assert log[-1]["state"] == START_FAILED and "can't start new thread" in log[-1]["error"]
    with pytest.raises(CommsWorkerStartFailed):
        ce.set_continuous(True)  # retry never reports success without a worker
    assert s.workers == []
    monkeypatch.undo()
    ce.set_continuous(True)
    assert len(s.workers) == 1 and s.workers[0].state == RUNNING and len(tx_threads(s)) == 1
    ce.stop()
    assert FailingThread.joins == 0  # a never-started thread is never joined
    assert ce.session is None and not child_alive(s) and tx_threads(s) == []


def test_b_stop_after_failed_startup_cleans_native_child(ce, monkeypatch):
    s = start(ce)
    FailingThread.joins = 0
    monkeypatch.setattr(rt.threading, "Thread", FailingThread)
    with pytest.raises(CommsWorkerStartFailed):
        ce.set_continuous(True)
    ce.stop()
    assert FailingThread.joins == 0
    assert ce.session is None and s.state == "stopped" and not child_alive(s) and s.host.exit_info is not None


def test_b_start_then_immediate_cancellation_race(ce, monkeypatch):
    """The thread starts but its token is already cancelled: the body ends at once, possibly before the controller
    records RUNNING. It must never be reported as a running worker after its thread has ended."""
    s = start(ce)
    real = threading.Thread

    class CancelOnStart(real):
        def start(self):
            self._args[1].token.set()  # immediate cancellation racing the start
            super().start()

    monkeypatch.setattr(rt.threading, "Thread", CancelOnStart)
    ce.set_continuous(True)
    w = s.workers[0]
    w.thread.join(5)
    assert not w.thread.is_alive() and w.body_done and not s.continuous
    monkeypatch.undo()
    ce.set_continuous(True)  # reaps the finished worker, starts a fresh one
    assert w.state == EXITED and [x.id for x in s.workers] == [2] and len(tx_threads(s)) == 1
    ce.stop()
    assert not child_alive(s)


# ----------------------------------------------------------------------------------------------------- Test C
class JoinRaises(threading.Thread):
    def join(self, timeout=None):
        raise RuntimeError("join exploded")


def _fake_worker(s, wid, thread):
    w = TxWorker(wid)
    w.thread = thread
    thread.start()
    w.started, w.state = True, RUNNING
    with s.lock:
        s.workers.append(w)
    return w


def test_c_cleanup_exception_is_isolated(ce):
    s = start(ce)
    done = JoinRaises(target=lambda: None, name=f"comms-tx-{s.id[:8]}-91", daemon=True)
    hold = threading.Event()
    blocked = threading.Thread(target=hold.wait, args=(10,), name=f"comms-tx-{s.id[:8]}-92", daemon=True)
    w_dead = _fake_worker(s, 91, done)
    w_live = _fake_worker(s, 92, blocked)
    super(JoinRaises, done).join(5)  # its thread has really finished; only its join() raises
    with pytest.raises(CommsStopTimeout) as ei:
        ce.stop()
    msg = str(ei.value)
    assert "worker 91 join failed: join exploded" in msg and "[92] still alive" in msg
    assert w_dead not in s.workers and w_dead.state == EXITED  # still processed (reaped by thread liveness)
    assert s.workers == [w_live] and child_alive(s)  # live worker kept; host not closed under it
    assert any("join exploded" in e for e in s.cleanup_errors)
    hold.set()
    blocked.join(5)
    ce.stop()
    assert ce.session is None and not child_alive(s) and s.workers == []


def test_c_host_close_failure_recorded_and_retryable(ce):
    s = start(ce)
    real_close, calls = s.host.close, {"n": 0}

    def failing_close(*a, **k):
        calls["n"] += 1
        if calls["n"] == 1:
            raise OSError("close exploded")
        return real_close(*a, **k)

    s.host.close = failing_close
    with pytest.raises(CommsStopTimeout, match="native host close failed: close exploded"):
        ce.stop()
    assert ce.session is s and child_alive(s)  # never claims success while the child is alive
    ce.stop()
    assert ce.session is None and not child_alive(s) and calls["n"] == 2


# ----------------------------------------------------------------------------------------------------- Test D
def test_d_blocked_native_ipc(ce):
    s = start(ce)
    real_request, gate, inside = s.host.request, threading.Event(), threading.Event()
    closes = {"n": 0}
    real_close = s.host.close

    def held_request(line):
        if line.startswith("RUN") and not inside.is_set():
            inside.set()
            gate.wait(10)  # the worker is INSIDE native IPC (holding the tick lock)
        return real_request(line)

    def counted_close(*a, **k):
        closes["n"] += 1
        return real_close(*a, **k)

    s.host.request, s.host.close = held_request, counted_close
    ce.set_continuous(True)
    w = s.workers[0]
    assert inside.wait(5)
    with pytest.raises(CommsStopTimeout):
        ce.set_continuous(False)
    assert s.workers == [w] and w.thread.is_alive()
    with pytest.raises(CommsBusy):
        ce.set_continuous(True)
    with pytest.raises(CommsStopTimeout, match="still alive"):
        ce.stop()
    assert closes["n"] == 0 and child_alive(s)  # not closed underneath the active IPC
    assert ce.snapshot()["state"] == "retiring"
    gate.set()  # IPC completes against the live child; the worker sees its token and exits
    w.thread.join(5)
    assert not w.thread.is_alive()
    ce.stop()
    assert closes["n"] == 1 and ce.session is None and not child_alive(s) and tx_threads(s) == []


# ----------------------------------------------------------------------------------------------------- Test E
def test_e_repeated_lifecycle_operations(ce, monkeypatch):
    s = start(ce)
    for _ in range(3):
        ce.set_continuous(False)  # nothing to stop: idempotent
    for _ in range(3):
        ce.set_continuous(True)
    assert len(s.workers) == 1 and len(tx_threads(s)) == 1
    # stop during retirement, twice, then success
    gate, _ = block_at_worker_exit(ce)
    with pytest.raises(CommsStopTimeout):
        ce.set_continuous(False)
    w = s.workers[0]
    for _ in range(2):
        with pytest.raises(CommsStopTimeout):
            ce.stop()
    assert child_alive(s) and w.thread.is_alive()
    gate.set()
    w.thread.join(5)
    ce._test_hooks.clear()
    ce.stop()
    assert not child_alive(s) and tx_threads(s) == []
    ce.stop()  # repeated Stop with no session: no-op
    # session replacement: a new child, no inherited worker
    s2 = start(ce)
    assert s2.host.proc.pid != s.host.proc.pid and s2.workers == [] and not s2.continuous
    # stop after failed startup
    monkeypatch.setattr(rt.threading, "Thread", FailingThread)
    with pytest.raises(CommsWorkerStartFailed):
        ce.set_continuous(True)
    monkeypatch.undo()
    ce.stop()
    assert not child_alive(s2)
    # worker exception: the native child dies under a running worker
    s3 = start(ce)
    ce.set_continuous(True)
    w3 = s3.workers[0]
    s3.host.proc.kill()
    w3.thread.join(5)
    assert not w3.thread.is_alive() and w3.error and s3.state == "error"
    assert s3.workers == [w3]  # owned until a lifecycle operation confirms termination
    ce.stop()
    assert ce.session is None and s3.workers == [] and w3.state == EXITED
    # no orphaned threads or subprocesses from any session in this test
    assert all(tx_threads(x) == [] for x in (s, s2, s3))
    assert all(p.poll() is not None for p in ce._procs)
