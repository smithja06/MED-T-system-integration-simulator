"""RT-01 / RT-03 regression tests: atomic lifecycle, session identity, ownership and cleanup.

Deterministic synchronisation (events/barriers via engine test hooks) is used instead of sleeps wherever a
specific interleaving is required.
"""
import threading

import pytest

from medt_sim.engine import Engine, EngineBusy, StopTimeout
from medt_sim.sources import SourceError

from conftest import ControlledSource, SourceFactory, wait_for


@pytest.fixture
def factory():
    return SourceFactory()


@pytest.fixture
def engine(factory):
    e = Engine(source_factory=factory, join_timeout_s=2.0, lifecycle_timeout_s=10.0)
    yield e
    for s in factory.created:
        if isinstance(s, ControlledSource):
            s.release.set()
            if s.open_gate is not None:
                s.open_gate.set()
    e.shutdown()


def coherent(e: Engine) -> bool:
    st = e.status()
    if st.state in ("idle", "error") and st.session_id is None:
        return st.workers_alive == 0
    return True


def test_concurrent_start_and_stop_reproducing_original_race(engine):
    """Codex RT-01: a Start issued while Stop sits between join and cleanup must not leave workers running
    behind an 'idle' state. With the lifecycle lock, Start waits for Stop to finish."""
    engine.start()
    assert wait_for(lambda: engine.processed >= 1, 5)
    at_barrier, proceed = threading.Event(), threading.Event()

    def hook():
        at_barrier.set()
        proceed.wait(5)

    engine._test_hooks["after_join"] = hook
    t_stop = threading.Thread(target=engine.stop)
    t_stop.start()
    assert at_barrier.wait(5)
    engine._test_hooks.pop("after_join")
    started = threading.Event()
    t_start = threading.Thread(target=lambda: (engine.start(), started.set()))
    t_start.start()
    assert not started.wait(0.3)  # Start is blocked behind the in-progress Stop
    proceed.set()
    t_stop.join(5)
    t_start.join(5)
    assert started.is_set()
    assert engine.state == "running" and engine.workers_alive() == 2
    engine.stop()
    assert engine.state == "idle" and engine.workers_alive() == 0 and coherent(engine)


def test_concurrent_start_requests(engine):
    errors, ok = [], []
    barrier = threading.Barrier(6)

    def go():
        barrier.wait()
        try:
            engine.start()
            ok.append(1)
        except RuntimeError as e:
            errors.append(e)

    ts = [threading.Thread(target=go) for _ in range(6)]
    [t.start() for t in ts]
    [t.join(10) for t in ts]
    assert len(ok) == 1 and len(errors) == 5
    assert engine.workers_alive() == 2


def test_repeated_mixed_transitions_stay_coherent(engine):
    ops = [engine.start, engine.pause, engine.resume, engine.restart, engine.stop, engine.restart,
           engine.pause, engine.restart, engine.stop, engine.stop, engine.start, engine.stop]
    for _ in range(3):
        for op in ops:
            try:
                op()
            except RuntimeError:
                pass
            assert coherent(engine)
    assert engine.state == "idle" and engine.workers_alive() == 0


def test_stop_during_source_initialisation(engine, factory, no_leaked_threads):
    gate = threading.Event()
    factory.queue.append(ControlledSource(open_gate=gate))
    t = threading.Thread(target=engine.start)
    t.start()
    assert wait_for(lambda: factory.created and not factory.created[0].opened, 2)
    stopped = threading.Event()
    ts = threading.Thread(target=lambda: (engine.stop(), stopped.set()))
    ts.start()
    assert not stopped.wait(0.2)  # serialised behind the opening start
    gate.set()
    t.join(5)
    ts.join(5)
    assert stopped.is_set() and engine.state == "idle" and engine.workers_alive() == 0
    assert factory.created[0].closed


def test_failed_source_switch_preserves_running_session(engine, factory, media):
    engine.start()
    assert wait_for(lambda: engine.processed >= 2, 5)
    sid, rev = engine.session_id, engine.config.revision
    applied = engine.status().applied_config_revision
    with pytest.raises(SourceError):
        engine.update_config({"source": {"kind": "video", "video": {"file": None}}})
    assert engine.session_id == sid and engine.state == "running"
    assert engine.config.revision == rev and engine.status().applied_config_revision == applied
    n = engine.processed
    assert wait_for(lambda: engine.processed > n, 5)  # still processing
    assert engine.latest.features.session_id == sid and engine.latest.features.source_kind == "synthetic"


def test_failed_open_during_switch_preserves_session(engine, factory):
    engine.start()
    sid = engine.session_id
    factory.queue.append(ControlledSource(fail_open=True))
    with pytest.raises(SourceError):
        engine.update_config({"source": {"synthetic": {"fps": 25}}})
    assert engine.session_id == sid and engine.state == "running"
    assert factory.created[-1].closed


def test_successful_source_switch_while_paused_stays_paused(engine, media):
    engine.start()
    assert wait_for(lambda: engine.processed >= 1, 5)
    engine.pause()
    old = engine.session_id
    engine.update_config({"source": {"kind": "video", "video": {"file": "synthetic_clip.avi"}}})
    assert engine.session_id != old and engine.state == "paused"
    cap = engine.captured
    threading.Event().wait(0.3)
    assert engine.captured == cap == 0  # did not resume on its own
    engine.resume()
    assert wait_for(lambda: engine.latest is not None and engine.latest.features.source_kind == "video", 5)


def test_restart_while_running_creates_new_session(engine):
    engine.start()
    assert wait_for(lambda: engine.processed >= 3, 5)
    old = engine.session_id
    engine.restart()
    assert engine.session_id != old and engine.state == "running"
    assert wait_for(lambda: engine.latest is not None and engine.latest.features.session_id != old, 5)
    f = engine.latest.features
    assert f.session_id == engine.session_id


def test_shutdown_while_processing(factory, no_leaked_threads):
    e = Engine(source_factory=factory)
    e.start()
    assert wait_for(lambda: e.processed >= 2, 5)
    e.shutdown()
    assert e.workers_alive() == 0 and not e._publisher.is_alive()


def test_old_session_cleanup_cannot_overwrite_new_session(engine, factory):
    """The old session's workers only reference their own Session object."""
    engine.start()
    assert wait_for(lambda: engine.processed >= 2, 5)
    old = engine.session
    engine.restart()
    new = engine.session
    assert new is not old and old.state == "stopped" and not old.alive_threads()
    assert wait_for(lambda: new.completed >= 2, 5)
    assert all(new.latest.features.session_id == new.id for _ in range(3))
    assert old.latest.features.session_id == old.id


def test_stalled_source_stop_timeout_reports_error_and_recovers(engine, factory):
    src = ControlledSource(stall_at=5)
    factory.queue.append(src)
    engine.join_timeout_s = 0.5
    engine.start()
    assert src.stalled.wait(5)
    with pytest.raises(StopTimeout):
        engine.stop()
    st = engine.status()
    assert st.state == "error" and "did not stop" in st.error and st.workers_alive >= 1
    assert not src.closed  # not released while the worker may still be using it
    with pytest.raises(StopTimeout):
        engine.start()  # refuses to start over a live orphan
    src.release.set()
    assert wait_for(lambda: engine.workers_alive() == 0, 5)
    assert src.closed  # the owning worker released it when it exited
    engine.stop()
    assert engine.state == "idle"
    engine.start()
    assert engine.state == "running"


def test_lifecycle_busy_is_bounded(factory):
    gate = threading.Event()
    factory.queue.append(ControlledSource(open_gate=gate))
    e = Engine(source_factory=factory, lifecycle_timeout_s=0.3)
    t = threading.Thread(target=e.start)
    t.start()
    assert wait_for(lambda: factory.created, 2)
    with pytest.raises(EngineBusy):
        e.stop()
    gate.set()
    t.join(5)
    e.shutdown()


def test_processing_failure_is_accounted_and_releases_source(engine, factory, monkeypatch):
    src = ControlledSource()
    factory.queue.append(src)
    engine.start()
    assert wait_for(lambda: engine.processed >= 2, 5)
    s = engine.session

    def boom(*a, **k):
        raise RuntimeError("injected processing failure")

    monkeypatch.setattr(s.pipeline, "process", boom)
    assert wait_for(lambda: engine.state == "error", 5)
    assert wait_for(lambda: engine.workers_alive() == 0, 5)
    assert src.closed and "injected processing failure" in engine.status().error
    engine.stop()
    a = engine.performance().accounting
    assert a.failed == 1
    assert a.captured == a.completed + a.superseded + a.discarded + a.failed + a.queued + a.in_flight


def test_session_identity_consistent_in_published_messages(engine):
    import json
    engine.start()
    assert wait_for(lambda: engine.processed >= 3, 5)
    for _ in range(5):
        m = json.loads(engine.build_message().model_dump_json())
        assert m["features"]["session_id"] == m["status"]["session_id"] == m["performance"]["session_id"]
        assert m["features"]["config_revision"] <= m["status"]["requested_config_revision"]
    engine.stop()
    m = json.loads(engine.build_message().model_dump_json())
    assert m["freshness"] == "none" and m["features"] is None and m["images"] == {}
