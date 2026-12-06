"""Phase 2.3: PUB-01 error path + benchmark unique-publication semantics. Deterministic barriers only."""
import json
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from medt_sim.engine import Engine, PublicationFailed

from conftest import ControlledSource, SourceFactory, wait_for

ROOT = Path(__file__).resolve().parents[2]


def cached(e):
    return json.loads(e.latest_message()[1])


class Blocker:
    """Blocks the publisher thread inside a monkeypatched step, then raises (or proceeds) on release."""

    def __init__(self, real, exc=None):
        self.real, self.exc = real, exc
        self.reached, self.release = threading.Event(), threading.Event()
        self.armed = True

    def __call__(self, *a, **k):
        if self.armed and threading.current_thread().name == "publisher":
            self.armed = False
            self.reached.set()
            self.release.wait(10)
            if self.exc is not None:
                raise self.exc
        return self.real(*a, **k)


@pytest.fixture
def factory():
    return SourceFactory()


def test_A_obsolete_encode_error_after_stop_is_discarded(factory, monkeypatch):
    """Codex PUB-01 error path #1: encoder blocked across Stop, then raises."""
    factory.queue.append(ControlledSource(webcam_like=True))
    e = Engine(source_factory=factory)
    try:
        e.start()
        assert wait_for(lambda: e.processed >= 2, 5)
        b = Blocker(e._encode_preview, RuntimeError("late JPEG failure"))
        monkeypatch.setattr(e, "_encode_preview", b)
        assert b.reached.wait(5)
        e.stop()
        stop_seq, stop_text = e.latest_message()
        m = json.loads(stop_text)
        assert m["type"] == "live" and m["status"]["state"] == "idle" and m["features"] is None
        last = e._last_session
        disc0 = last.publications_discarded
        b.release.set()
        assert wait_for(lambda: last.publications_discarded > disc0, 5)  # the error was discarded, not committed
        m = cached(e)
        assert m["type"] == "live" and m["features"] is None and m["status"]["state"] == "idle"
        assert last.publication_failures >= 1 and last.publications_unique == last.publications_unique
    finally:
        b.release.set()
        e.shutdown()


def test_B_obsolete_serialisation_error_after_replacement_start_is_discarded(factory, monkeypatch):
    """Codex PUB-01 error path #2: serialisation blocked across Stop + Start, then raises. Every cache write is
    recorded, so a transient obsolete overwrite cannot hide behind later new-session commits."""
    e = Engine(source_factory=factory)
    writes = []
    real_commit = e._commit_locked

    def recording(body):
        writes.append(json.loads(body))
        return real_commit(body)

    monkeypatch.setattr(e, "_commit_locked", recording)
    try:
        e.start()
        assert wait_for(lambda: e.processed >= 2, 5)
        b = Blocker(e._serialize, ValueError("late serialisation failure"))
        monkeypatch.setattr(e, "_serialize", b)
        assert b.reached.wait(5)
        old = e.session_id
        old_sess = e.session
        e.stop()
        e.start()
        new = e.session_id
        mark = len(writes)  # everything after this was written while the replacement session is current
        b.release.set()
        assert wait_for(lambda: old_sess.publication_failures >= 1, 5)
        assert wait_for(lambda: any(w.get("features") and w["features"]["session_id"] == new for w in writes[mark:]), 10)
        after = writes[mark:]
        assert not [w for w in after if w.get("type") == "error"], "obsolete error overwrote the new session's message"
        assert all(w["status"]["session_id"] == new for w in after if w.get("type") == "live")
        assert all(w["features"]["session_id"] == new for w in after if w.get("features"))
        assert old != new
    finally:
        b.release.set()
        e.shutdown()


def test_C_current_session_error_remains_visible(factory, monkeypatch):
    e = Engine(source_factory=factory)
    try:
        e.start()
        assert wait_for(lambda: e.processed >= 2, 5)
        sid = e.session_id

        def boom(*a):
            raise RuntimeError("current failure")

        monkeypatch.setattr(e, "_encode_preview", boom)
        assert wait_for(lambda: cached(e).get("type") == "error", 5)
        m = cached(e)
        assert m["session_id"] == sid and m["error"] == "publisher failed (RuntimeError)"
        assert m["publication_generation"] == e._pub_gen
    finally:
        e.shutdown()


def test_D_failed_and_obsolete_attempts_not_counted(factory, monkeypatch):
    e = Engine(source_factory=factory)
    try:
        e.start()
        assert wait_for(lambda: e.processed >= 2, 5)
        e.pause()
        s = e.session
        with s.lock:
            s.last_published = None
        u0 = s.publications_unique

        def boom(*a):
            raise RuntimeError("x")

        monkeypatch.setattr(e, "_encode_preview", boom)
        with pytest.raises(PublicationFailed):
            e.publish_once()
        assert s.publications_unique == u0
        # obsolete failure: identity captured, then a lifecycle invalidation happens before commit
        gen, sess = e._claim()
        e._invalidate_publication()
        assert e._commit_error(PublicationFailed(gen, sess, RuntimeError("late"))) is False
        assert s.publications_unique == u0 and cached(e)["type"] == "live"
    finally:
        e.shutdown()


def test_E_concurrent_success_error_and_invalidation_never_overwrite_incorrectly(factory, monkeypatch):
    """Invariant checked INSIDE every cache write (under _pub_lock): a committed frame or error envelope always
    belongs to the session that is current at commit time. Lifecycle invalidations are the only other writes."""
    e = Engine(source_factory=factory)
    violations, counts = [], {"live_frame": 0, "error": 0, "status": 0}
    real_commit = e._commit_locked

    def checked_commit(body):
        m = json.loads(body if body.startswith("{") else "{" + body)
        cur = e._session.id if e._session is not None else None
        if m.get("type") == "error":
            counts["error"] += 1
            if m.get("session_id") != cur:
                violations.append(("error", m.get("session_id"), cur))
        elif m.get("features"):
            counts["live_frame"] += 1
            if not (m["features"]["session_id"] == m["status"]["session_id"] == cur):
                violations.append(("frame", m["features"]["session_id"], cur))
        else:
            counts["status"] += 1
        return real_commit(body)

    monkeypatch.setattr(e, "_commit_locked", checked_commit)
    try:
        e.update_config({"visualization": {"preview_fps": 30}})
        e.start()
        assert wait_for(lambda: e.processed >= 2, 5)
        real = e._encode_preview
        n = {"i": 0}

        def sometimes(out, vis):
            n["i"] += 1
            if n["i"] % 3 == 0:
                raise RuntimeError("intermittent")
            return real(out, vis)

        monkeypatch.setattr(e, "_encode_preview", sometimes)
        stop = threading.Event()

        def hammer():
            while not stop.is_set():
                try:
                    e.publish_once()
                except PublicationFailed as ex:
                    e._commit_error(ex)

        ts = [threading.Thread(target=hammer) for _ in range(3)]
        [t.start() for t in ts]
        for _ in range(6):
            threading.Event().wait(0.15)
            e.restart()
        e.stop()
        stop.set()
        [t.join(5) for t in ts]
        assert not violations, violations[:5]
        assert counts["live_frame"] > 0 and counts["error"] > 0 and counts["status"] > 0  # all paths exercised
        m = cached(e)  # after the final Stop the lifecycle message is authoritative
        assert m["type"] == "live" and m["features"] is None and m["status"]["state"] == "idle"
    finally:
        e.shutdown()


def test_benchmark_unique_publications_count_distinct_frames(tmp_path):
    """Codex secondary: slow source (2 FPS) with 10 Hz publisher -> repeated commits must not count as unique."""
    out = tmp_path / "r.json"
    ev = tmp_path / "e.jsonl"
    r = subprocess.run([sys.executable, str(ROOT / "scripts" / "benchmark.py"), "--source", "synthetic",
                        "--synthetic-fps", "2", "--preview-fps", "10", "--duration", "3", "--warmup-s", "0.5",
                        "--no-publisher-images", "--out", str(out), "--events-out", str(ev)],
                       capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr
    rep = json.loads(out.read_text())
    tp = rep["throughput"]
    evs = [json.loads(x) for x in ev.read_text().splitlines()]
    w0, w1 = rep["window"]["start_ns"], rep["window"]["end_ns"]
    # unique = a frame's FIRST publication inside the window. A frame first published during warm-up and republished
    # inside the window is a repeat, not a new unique publication (this made the old count timing-dependent).
    distinct = {e["frame_id"] for e in evs if e["ev"] == "published" and w0 < e["t_ns"] <= w1}
    assert tp["published_unique"] == len(distinct)  # one per distinct frame
    first = {}
    for e in evs:
        if e["ev"] == "published":
            assert e["frame_id"] not in first  # a frame is published (first time) exactly once
            first[e["frame_id"]] = e["t_ns"]
    for e in evs:
        if e["ev"] == "republished":
            assert e["frame_id"] in first and first[e["frame_id"]] <= e["t_ns"]  # repeats only follow a publication
    assert tp["republished_commits"] > tp["published_unique"]  # the repeats are reported separately
    assert tp["published_unique"] <= rep["session_accounting"]["publications_unique"]
