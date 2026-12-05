"""Phase 2.2 deterministic regressions: RT-01A, PUB-01, PERF-01A, RT-01B, CV-03 remainder.

All interleavings use events/hooks or controllable sources. No sleeps decide outcomes.
"""
import json
import threading

import numpy as np
import pytest

from medt_sim.engine import Engine, PublicationFailed, StopTimeout

from conftest import ControlledSource, SourceFactory, wait_for


@pytest.fixture
def factory():
    return SourceFactory()


def make_engine(factory, **kw):
    kw.setdefault("join_timeout_s", 0.5)
    return Engine(source_factory=factory, **kw)


def invariant(a):
    return a.captured == a.completed + a.superseded + a.discarded + a.failed + a.queued + a.in_flight


def cached(e):
    return json.loads(e.latest_message()[1])


class Gate:
    """Blocks the thread that calls it until released; records that it was reached."""

    def __init__(self):
        self.reached = threading.Event()
        self.release = threading.Event()
        self.armed = True

    def __call__(self):
        if self.armed and threading.current_thread().name == "publisher":
            self.reached.set()
            self.release.wait(10)


# =========================================================================================== RT-01A
def test_stop_retry_while_worker_blocked_does_not_report_success(factory, no_leaked_threads):
    """Codex RT-01A reproduction: stall read(), Stop -> timeout, Stop again -> must NOT succeed."""
    src = ControlledSource(webcam_like=True, stall_at=5)
    factory.queue.append(src)
    e = make_engine(factory)
    try:
        e.start()
        assert src.stalled.wait(5)
        with pytest.raises(StopTimeout):
            e.stop()
        st = e.status()
        assert st.state == "retiring" and st.workers_alive >= 1 and st.session_id is not None
        with pytest.raises(StopTimeout):  # the retry also refuses while the worker is blocked
            e.stop()
        assert e.state == "retiring" and not src.closed  # source still owned by the blocked worker
        with pytest.raises(StopTimeout):  # no replacement session while retiring
            e.start()
        with pytest.raises(StopTimeout):
            e.restart()
        sess = e.session
        a = e.performance().accounting  # retiring session telemetry remains available
        assert a is not None and invariant(a)
        # worker exits -> it closes its own source and the last worker finalises the queue
        src.release.set()
        assert wait_for(lambda: e.workers_alive() == 0, 5)
        assert src.closed and src.close_count >= 1
        with sess.lock:
            assert sess.slot is None and sess.in_flight == 0 and invariant(e.performance(sess).accounting)
        e.stop()  # now succeeds: fully stopped
        assert e.state == "idle" and e.session is None and e._last_session is sess
        a = e.performance().accounting
        assert invariant(a) and a.queued == 0 and a.in_flight == 0
        e.start()
        assert e.state == "running" and e.session_id != sess.id
    finally:
        src.release.set()
        e.shutdown()


def test_api_stop_reports_timeout_not_success_while_retiring(factory):
    from fastapi.testclient import TestClient
    from medt_sim.api import create_app
    src = ControlledSource(webcam_like=True, stall_at=3)
    factory.queue.append(src)
    e = make_engine(factory)
    H = {"X-MEDT-Token": "t", "Origin": "http://127.0.0.1:8765"}
    try:
        with TestClient(create_app(e, serve_frontend=False, token="t"), base_url="http://127.0.0.1:8765") as c:
            assert c.post("/api/control/start", headers=H).status_code == 200
            assert src.stalled.wait(5)
            for _ in range(2):
                r = c.post("/api/control/stop", headers=H)
                assert r.status_code == 500 and r.json()["error"] == "stop_timeout"
            assert c.get("/api/status").json()["state"] == "retiring"
            src.release.set()
            assert wait_for(lambda: e.workers_alive() == 0, 5)
            r = c.post("/api/control/stop", headers=H)
            assert r.status_code == 200 and r.json()["state"] == "idle"
    finally:
        src.release.set()
        e.shutdown()


def test_queued_frame_finalised_after_retired_worker_exits(factory, monkeypatch):
    """A queued frame left behind by a stalled capture worker is finalised when the worker exits.

    Deterministic: processing is held from the FIRST frame (patched before Start), so frame 0 is in flight while
    capture fills the slot and then stalls; the slot is therefore guaranteed to hold a frame at Stop time.
    """
    from medt_sim.vision.pipeline import FeaturePipeline
    src = ControlledSource(webcam_like=True, stall_at=6)
    factory.queue.append(src)
    e = make_engine(factory)
    proc_gate = threading.Event()
    real_process = FeaturePipeline.process

    def held(self, *a, **k):
        proc_gate.wait(10)
        return real_process(self, *a, **k)

    monkeypatch.setattr(FeaturePipeline, "process", held)
    try:
        e.start()
        s = e.session
        assert src.stalled.wait(5)
        assert wait_for(lambda: s.queued == 1 and s.in_flight == 1, 5)
        with pytest.raises(StopTimeout):
            e.stop()
        proc_gate.set()
        src.release.set()
        assert wait_for(lambda: e.workers_alive() == 0, 5)
        with s.lock:
            assert s.queued == 0 and s.in_flight == 0
            assert s.discarded.get("discarded_on_retire", 0) + s.discarded.get("discarded_on_stop", 0) >= 1
            assert s.check_invariant()
        e.stop()
        assert invariant(e.performance().accounting)
    finally:
        proc_gate.set()
        src.release.set()
        e.shutdown()


def test_shutdown_with_retiring_session_is_bounded_and_reported(factory):
    src = ControlledSource(webcam_like=True, stall_at=4)
    factory.queue.append(src)
    e = make_engine(factory)
    e.start()
    assert src.stalled.wait(5)
    e.shutdown()  # must return (bounded); logs the timeout
    assert not e._publisher.is_alive()
    assert e.state == "retiring" and e.workers_alive() >= 1  # not hidden
    src.release.set()
    assert wait_for(lambda: e.workers_alive() == 0, 5) and src.closed


# =========================================================================================== PUB-01
def _blocked_publish(e, gate):
    e._test_hooks["publisher_encoded"] = gate
    assert gate.reached.wait(5), "publisher never reached the encode hook"


@pytest.mark.parametrize("webcam_like", [True, False])
def test_stop_invalidates_preview_and_blocked_encoder_cannot_resurrect(factory, webcam_like):
    factory.queue.append(ControlledSource(webcam_like=webcam_like))
    e = make_engine(factory)
    gate = Gate()
    try:
        e.start()
        assert wait_for(lambda: e.processed >= 3 and cached(e).get("features"), 5)
        old_sid = e.session_id
        _blocked_publish(e, gate)  # publisher holds an encoded live frame of old_sid
        e.stop()
        m = cached(e)  # invalidated BEFORE stop returned
        assert m["features"] is None and m["images"] == {} and m["freshness"] == "none"
        assert m["status"]["state"] == "idle"
        seq_after_stop = e.latest_message()[0]
        disc0 = e._last_session.publications_discarded
        gate.armed = False
        gate.release.set()
        assert wait_for(lambda: e._last_session.publications_discarded > disc0, 5)
        assert wait_for(lambda: e.latest_message()[0] > seq_after_stop, 5)  # later status-only commits only
        m = cached(e)
        assert m["features"] is None and m["images"] == {}
        assert e._last_session.id == old_sid
    finally:
        gate.release.set()
        e.shutdown()


def test_replacement_session_cannot_receive_old_frame(factory):
    factory.queue.append(ControlledSource())
    e = make_engine(factory)
    gate = Gate()
    try:
        e.start()
        assert wait_for(lambda: e.processed >= 3, 5)
        old = e.session_id
        _blocked_publish(e, gate)
        e.restart()  # new session, frame ids restart at 0
        new = e.session_id
        assert new != old
        gate.armed = False
        gate.release.set()
        seen = []
        for _ in range(60):  # observe commits; none may mix sessions
            m = cached(e)
            seen.append(m)
            if m.get("features") and m["features"]["session_id"] == new:
                break
            threading.Event().wait(0.02)
        for m in seen:
            if m.get("features"):
                assert m["features"]["session_id"] == m["status"]["session_id"] == m["performance"]["session_id"] == new
        assert any(m.get("features") for m in seen)
    finally:
        gate.release.set()
        e.shutdown()


def test_config_change_affecting_presentation_never_mixes_revisions(factory):
    e = make_engine(factory)
    try:
        e.start()
        assert wait_for(lambda: e.processed >= 2, 5)
        e.update_config({"grid": {"mode": "4x4"}})
        for _ in range(40):
            m = e.publish_once()
            if m and m["features"]:
                f = m["features"]
                assert len(f["patches"]) == f["grid_rows"] * f["grid_cols"]
                assert f["config_revision"] <= m["status"]["applied_config_revision"]
                assert f["session_id"] == m["status"]["session_id"]
    finally:
        e.shutdown()


def test_publisher_error_during_lifecycle_change(factory, monkeypatch):
    e = make_engine(factory)
    try:
        e.start()
        assert wait_for(lambda: e.processed >= 2, 5)

        def boom(*a):
            raise RuntimeError("encode failed")

        monkeypatch.setattr(e, "_encode_preview", boom)
        assert wait_for(lambda: cached(e).get("type") == "error", 5)
        e.stop()  # invalidation replaces the error envelope with an idle status
        m = cached(e)
        assert m["type"] == "live" and m["status"]["state"] == "idle" and m["features"] is None
    finally:
        e.shutdown()


def test_multiple_subscribers_see_no_stale_content_after_stop(factory):
    from fastapi.testclient import TestClient
    from medt_sim.api import create_app
    e = make_engine(factory)
    try:
        with TestClient(create_app(e, serve_frontend=False, token="t"), base_url="http://127.0.0.1:8765") as c:
            H = {"Origin": "http://127.0.0.1:8765"}
            c.post("/api/control/start", headers={**H, "X-MEDT-Token": "t"})
            assert wait_for(lambda: e.processed >= 3, 5)
            c.post("/api/control/stop", headers={**H, "X-MEDT-Token": "t"})
            stop_seq = e.latest_message()[0]
            with c.websocket_connect("/ws/live", headers=H) as a, c.websocket_connect("/ws/live", headers=H) as b:
                for ws in (a, b):
                    m = json.loads(ws.receive_text())
                    assert m["seq"] >= stop_seq and m["features"] is None and m["images"] == {}
    finally:
        e.shutdown()


# ========================================================================================= PERF-01A
def test_failed_encode_not_counted_then_retry_counts_once(factory, monkeypatch):
    e = make_engine(factory)
    try:
        e.update_config({"visualization": {"preview_fps": 1}})
        e.start()
        assert wait_for(lambda: e.processed >= 2, 5)
        e.pause()
        s = e.session
        fails = {"n": 1}
        real = e._encode_preview

        def flaky(out, vis):
            if fails["n"]:
                fails["n"] -= 1
                raise RuntimeError("forced JPEG failure")
            return real(out, vis)

        monkeypatch.setattr(e, "_encode_preview", flaky)
        u0, f0 = s.publications_unique, s.publication_failures
        last = s.last_published
        frame = s.latest.features.frame_id
        if last == frame:  # make the paused frame "new" for the counter
            with s.lock:
                s.last_published = None
        with pytest.raises(PublicationFailed):
            e.publish_once()
        assert s.publications_unique == u0 and s.publication_failures == f0 + 1
        m = e.publish_once()  # retry succeeds -> counted exactly once
        assert m["features"]["frame_id"] == frame and s.publications_unique == u0 + 1
        e.publish_once()  # same paused frame again -> repeat, not unique
        assert s.publications_unique == u0 + 1
    finally:
        e.shutdown()


def test_failed_serialisation_not_counted(factory, monkeypatch):
    e = make_engine(factory)
    try:
        e.start()
        assert wait_for(lambda: e.processed >= 2, 5)
        e.pause()
        s = e.session
        with s.lock:
            s.last_published = None
        u0 = s.publications_unique

        def bad(msg):
            raise ValueError("serialisation failed")

        monkeypatch.setattr(e, "_serialize", bad)
        with pytest.raises(PublicationFailed):
            e.publish_once()
        assert s.publications_unique == u0 and s.publication_failures >= 1
    finally:
        e.shutdown()


@pytest.mark.timing
def test_obsolete_publication_not_counted(factory):
    e = make_engine(factory)
    gate = Gate()
    try:
        e.start()
        assert wait_for(lambda: e.processed >= 3, 5)
        e.pause()
        s = e.session
        with s.lock:
            s.last_published = None
        u0 = s.publications_unique
        _blocked_publish(e, gate)
        e._invalidate_publication()  # e.g. a lifecycle transition while encoding
        gate.armed = False
        gate.release.set()
        assert wait_for(lambda: s.publications_discarded >= 1, 5)
        assert s.publications_unique == u0
    finally:
        gate.release.set()
        e.shutdown()


def test_status_only_and_reused_ids_across_sessions(factory):
    e = make_engine(factory)
    try:
        m = e.publish_once()  # no session: status only
        assert m["features"] is None
        e.start()
        assert wait_for(lambda: e.processed >= 1, 5)
        e.pause()
        a = e.session
        e.publish_once()
        ua = a.publications_unique
        e.restart()
        e.resume()
        b = e.session
        assert wait_for(lambda: b.completed >= 1, 5)
        e.pause()
        e.publish_once()
        assert b.publications_unique >= 1 and a.publications_unique == ua
        assert all(t > b.start_ns for t in b.ev_publish)
    finally:
        e.shutdown()


def test_publication_accounting_coherent_under_concurrency(factory):
    e = make_engine(factory)
    try:
        e.update_config({"visualization": {"preview_fps": 30}})
        e.start()
        stop = threading.Event()
        errors = []

        def hammer():
            while not stop.is_set():
                try:
                    e.publish_once()
                except Exception as ex:  # pragma: no cover
                    errors.append(ex)

        ts = [threading.Thread(target=hammer) for _ in range(3)]
        [t.start() for t in ts]
        for _ in range(3):
            threading.Event().wait(0.3)
            e.restart()
        stop.set()
        [t.join() for t in ts]
        assert not errors
        s = e.session
        with s.lock:
            assert s.publications_unique <= s.completed  # never more unique publications than frames
            assert len(s.ev_publish) == s.publications_unique
            assert s.publication_failures == 0  # a snapshot racing finalisation is discarded, not an error
    finally:
        e.shutdown()


# ============================================================================================ RT-01B
def test_applied_revision_advances_only_after_apply(factory):
    e = make_engine(factory)
    reached, release = threading.Event(), threading.Event()

    def hook():
        reached.set()
        release.wait(5)

    try:
        e.start()
        assert wait_for(lambda: e.processed >= 2, 5)
        r0 = e.status().applied_config_revision
        e._test_hooks["before_apply_config"] = hook
        e.update_config({"edge": {"canny_low": 30, "canny_high": 90}})
        assert reached.wait(5)
        st = e.status()
        assert st.requested_config_revision == r0 + 1 and st.applied_config_revision == r0  # not yet applied
        assert e.latest.features.config_revision == r0
        e._test_hooks.pop("before_apply_config")
        release.set()
        assert wait_for(lambda: e.status().applied_config_revision == r0 + 1, 5)
        assert wait_for(lambda: e.latest.features.config_revision == r0 + 1, 5)
    finally:
        release.set()
        e.shutdown()


def test_failed_config_application_is_not_reported_as_applied(factory, monkeypatch):
    e = make_engine(factory)
    try:
        e.start()
        assert wait_for(lambda: e.processed >= 2, 5)
        r0 = e.status().applied_config_revision
        s = e.session

        def boom(cfg):
            raise RuntimeError("apply failed")

        monkeypatch.setattr(s.pipeline, "apply_config", boom)
        e.update_config({"edge": {"canny_low": 31, "canny_high": 91}})
        assert wait_for(lambda: e.state == "error", 5)
        assert e.status().applied_config_revision == r0
        assert e.performance().accounting.failed == 1
    finally:
        e.shutdown()


# ============================================================================================ CV-03
def test_pts_to_nominal_transition_never_mixes_time_bases():
    from medt_sim.contracts import SimulatorConfig
    from medt_sim.sources import SyntheticSource
    from medt_sim.vision.pipeline import FeaturePipeline
    cfg = SimulatorConfig()
    src = SyntheticSource(cfg.source.synthetic)
    p = FeaturePipeline(cfg, "t")
    f0, f1, f2, f3 = (src.read().image_bgr for _ in range(4))
    # frame 1 on PTS (33.333 ms), frame 2 falls back to nominal index time (66.653 ms, a different basis)
    p.process(f0, frame_id=0, source_kind="video", source_index=0, source_time_s=0.0, time_basis="video_pts", capture_ns=0)
    a = p.process(f1, frame_id=1, source_kind="video", source_index=1, source_time_s=0.033333, time_basis="video_pts", capture_ns=1)
    b = p.process(f2, frame_id=2, source_kind="video", source_index=2, source_time_s=0.066653, time_basis="video_nominal_index", capture_ns=2)
    c = p.process(f3, frame_id=3, source_kind="video", source_index=3, source_time_s=0.099979, time_basis="video_nominal_index", capture_ns=3)
    assert a.features.flow_interval is not None
    assert b.features.flow_interval is None and b.features.flow_reset_reason == "time_basis_changed"
    assert all(pt.motion_raw_px_per_s is None for pt in b.features.patches)
    assert c.features.flow_interval is not None and abs(c.features.flow_interval.dt_s - 0.033326) < 1e-6


# ============================================================================================ API-02
def test_request_body_bounded_while_streaming():
    """The handler stops pulling chunks once the limit is exceeded (bounded buffering), even without
    Content-Length; valid bodies still work."""
    import asyncio
    from starlette.requests import Request
    from medt_sim.api import MAX_BODY_BYTES, BodyTooLarge, read_body_bounded

    pulled = {"n": 0}
    CHUNK = 4096

    async def receive():
        pulled["n"] += 1
        return {"type": "http.request", "body": b" " * CHUNK, "more_body": pulled["n"] < 1000}

    req = Request({"type": "http", "method": "PATCH", "headers": []}, receive)
    with pytest.raises(BodyTooLarge):
        asyncio.run(read_body_bounded(req))
    assert pulled["n"] == MAX_BODY_BYTES // CHUNK + 1  # stopped right after crossing the limit, not 1000

    from fastapi.testclient import TestClient
    from medt_sim.api import create_app
    e = Engine()
    try:
        c = TestClient(create_app(e, serve_frontend=False, token="t"), base_url="http://127.0.0.1:8765")
        H = {"X-MEDT-Token": "t", "Origin": "http://127.0.0.1:8765", "Content-Type": "application/json"}
        r = c.patch("/api/config", content=(b" " * CHUNK for _ in range(40)), headers=H)  # chunked, 160 KiB
        assert r.status_code == 413
        assert c.patch("/api/config", json={"grid": {"mode": "4x4"}}, headers=H).status_code == 200
    finally:
        e.shutdown()
