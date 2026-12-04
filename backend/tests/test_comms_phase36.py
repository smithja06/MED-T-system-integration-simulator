"""Phase 3.6: native IPC reply validation and request correlation (Codex review of 1aac2ca).

REAL native children. Invalid / uncorrelated replies are placed in the host's real reply queue AHEAD of the child's
real reply; assertions check the host's actual behaviour (fail closed, later requests refused, the real reply never
consumed by a later request) and actual cleanup (Popen.poll, stream .closed, reader Thread.is_alive).
"""
import json
import queue
import threading

import pytest

from medt_sim.comms import native_host
from medt_sim.comms.native_host import NativeFirmwareHost, NativeHostError, NativeProtocolError, _Reader
from medt_sim.comms.runtime import CommsEngine

from conftest import wait_for

PIPES = ("stdin", "stdout", "stderr")


def exe():
    e, why = native_host.find_executable()
    if e is None:
        pytest.skip(f"native host unavailable: {why}")
    return e


def fully_released(h):
    p = h.proc
    return (p.poll() is not None and all(getattr(p, n).closed for n in PIPES) and h.released
            and not any(r.alive for r in h.readers.values()))


@pytest.fixture
def host():
    hosts = []

    def make(timeout_s=1.0):
        h = NativeFirmwareHost(exe(), owner=f"t36-{len(hosts)}", timeout_s=timeout_s, close_grace_s=0.5)
        h.start()
        hosts.append(h)
        return h

    yield make
    for h in hosts:
        h.close()
        assert fully_released(h)  # a failed host is retired by the same cleanup contract


def next_reply_template(h, cmd="run"):
    """A REAL, fully valid state reply from the child, re-addressed to the NEXT request id."""
    r = dict(h.state())
    r["cmd"], r["id"] = cmd, h._next_id + 1
    return r


def real_reply_arrives(h, rid, cmd):
    """The child's real reply to request ``rid`` is still in the queue: it was never consumed by a later request."""
    while True:
        line = h._replies.get(timeout=3)
        if line is None:
            pytest.fail("EOF before the real reply")
        obj = json.loads(line)
        if isinstance(obj, dict) and obj.get("id") == rid:
            assert obj["cmd"] == cmd
            return


# ---------------------------------------------------------------------------------------------------------- A
@pytest.mark.parametrize("bad", ["[]", "[1, 2]", '"x"', "42", "true", "null", "3.5"])
def test_a_non_object_json_fails_closed(host, bad):
    h = host()
    h._replies.put(bad)
    with pytest.raises(NativeProtocolError, match="not an object"):
        h.run(4000)
    rid = h._next_id
    assert h.failed and "IPC protocol violation" in h.failed
    with pytest.raises(NativeHostError, match="IPC protocol violation"):
        h.state()  # refused: no request is sent, the earlier RUN reply cannot be consumed
    assert h._next_id == rid
    real_reply_arrives(h, rid, "run")


# ---------------------------------------------------------------------------------------------------------- B
MUTATIONS = {
    "missing field": lambda r: r.pop("depth"),
    "missing ok": lambda r: r.pop("ok"),
    "extra field": lambda r: r.update(surprise=1),
    "depth cardinality": lambda r: r.update(depth=r["depth"][:15]),
    "blink type": lambda r: r.update(blink="x"),
    "led_on out of range": lambda r: r.update(led_on=[1.5] * 16),
    "led_on non-finite": lambda r: r.update(led_on=[float("nan")] * 16),
    "bool as int": lambda r: r.update(now_us=True),
    "negative counter": lambda r: r.update(loops=-1),
    "events shape": lambda r: r.update(events={"gpio": 1}),
    "tail entry": lambda r: r.update(tail=[[1, "g", 2]]),
    "id type": lambda r: r.update(id=str(r["id"])),
    "ok type": lambda r: r.update(ok="yes"),
}


@pytest.mark.parametrize("name", list(MUTATIONS))
def test_b_invalid_reply_object_fails_closed(host, name):
    h = host()
    r = next_reply_template(h)
    MUTATIONS[name](r)
    h._replies.put(json.dumps(r))
    with pytest.raises(NativeProtocolError):
        h.run(8000)
    assert h.failed
    with pytest.raises(NativeHostError):
        h.state()


def test_b_correlated_error_reply_rejects_only_that_request(host):
    h = host()
    with pytest.raises(NativeHostError, match="rejected request: RUN span exceeds 10 s") as ei:
        h.request("RUN 99999999999")  # the REAL child answers ok:false with the right id
    assert not isinstance(ei.value, NativeProtocolError) and h.failed is None
    assert h.state()["cmd"] == "state"  # still aligned and usable


# ---------------------------------------------------------------------------------------------------------- C
def test_c_wrong_operation_reply_rejected(host):
    h = host()
    stray = next_reply_template(h, cmd="state")  # a valid STATE reply, correct id, ahead of the RUN reply
    h._replies.put(json.dumps(stray))
    with pytest.raises(NativeProtocolError, match="got a 'state' reply, expected 'run'"):
        h.run(8000)
    assert h.failed


# ---------------------------------------------------------------------------------------------------------- D
def test_d_wrong_request_id_rejected(host):
    h = host()
    r = next_reply_template(h)
    r["id"] += 5
    h._replies.put(json.dumps(r))
    with pytest.raises(NativeProtocolError, match="stale or foreign"):
        h.run(8000)


def test_d_stale_reply_to_an_earlier_request_rejected(host):
    h = host()
    first = h.state()  # request 1, satisfied
    stale = dict(first)  # a duplicate of an already-consumed reply
    h._replies.put(json.dumps(stale))
    with pytest.raises(NativeProtocolError, match="reply to request 1"):
        h.state()


def test_d_repeated_same_operation_reply_cannot_satisfy_a_later_request(host):
    h = host()
    real = h.run(8000)  # a GENUINE RUN reply
    h._replies.put(json.dumps(real))  # a repeated copy of it (same id, same operation)
    with pytest.raises(NativeProtocolError, match=f"reply to request {real['id']}"):
        h.run(12000)  # the repeated reply can never satisfy the next request
    assert h.failed


def test_d_injected_duplicate_with_impossible_content_is_rejected_immediately(host):
    # Phase 3.7: a correctly addressed RUN reply copied from a STATE reply (time 0 for RUN 8000) is now rejected on
    # semantics at once, instead of being accepted once as indistinguishable.
    h = host()
    dup = next_reply_template(h)
    h._replies.put(json.dumps(dup))
    with pytest.raises(NativeProtocolError, match="semantic violation"):
        h.run(8000)
    assert h.failed


def test_d_missing_id_rejected(host):
    h = host()
    r = next_reply_template(h)
    r.pop("id")
    h._replies.put(json.dumps(r))
    with pytest.raises(NativeProtocolError, match="without a valid request id"):
        h.run(8000)


# ---------------------------------------------------------------------------------------------------------- E
class GatedQueue(queue.Queue):
    """Holds the reader's next reply until released (a genuinely delayed real reply)."""

    def __init__(self, maxsize):
        super().__init__(maxsize)
        self.armed, self.gate = False, threading.Event()

    def put(self, item, block=True, timeout=None):
        if self.armed and item is not None:
            self.armed = False
            self.gate.wait(10)
        return super().put(item, block, timeout)


def test_e_delayed_reply_after_timeout_cannot_satisfy_a_later_request(host):
    h = host(timeout_s=0.3)
    gq = GatedQueue(native_host.MAX_REPLY_QUEUE)
    h._replies = gq
    gq.armed = True
    with pytest.raises(NativeHostError, match="IPC timeout"):
        h.run(4000)
    rid = h._next_id
    gq.gate.set()  # the real reply to the timed-out request now arrives
    real_reply_arrives(h, rid, "run")
    h._replies.put(json.dumps({"ok": True, "cmd": "state", "id": rid + 1}))  # even a reply addressed to the next id ...
    with pytest.raises(NativeHostError, match="IPC timeout"):
        h.state()  # ... is never read: the failed host refuses every later request
    fresh = host()  # a replacement host has its own id scope and reply queue
    assert fresh._replies is not h._replies and fresh._next_id == 0 and fresh.state()["id"] == 1


# ---------------------------------------------------------------------------------------------------------- F
@pytest.fixture
def engine():
    exe()
    e = CommsEngine(join_timeout_s=0.5, ipc_timeout_s=1.0, close_grace_s=0.5)
    yield e
    for _ in range(3):
        try:
            e.stop()
            break
        except Exception:
            pass
    e.shutdown()


def test_f_manual_send_invalid_replies_are_structured_and_fail_the_receiver(engine):
    e = engine
    s = e.start()
    h = s.host
    assert e.send_once()["result"] == "accepted"
    h._replies.put("[]")
    with pytest.raises(NativeProtocolError):
        e.send_once()  # structured; the API maps NativeHostError to 502 native_host_failed
    snap = e.snapshot()
    assert snap["state"] == "error" and snap["native_host"]["failed"]
    assert s.counts["accepted"] == s.counts["applied"] == 1 and s.counts["failed"] == 1  # nothing falsely applied
    assert s.history[-1]["result"] == "native_host_failed" and s.history[-1]["applied"] is None
    h._replies.put('{"ok": true}')
    with pytest.raises(RuntimeError, match="no running comms session"):
        e.send_once()  # refused before any IPC: no KeyError
    with pytest.raises(RuntimeError):
        e.start()  # replacement blocked while the failed session owns resources
    e.stop()
    assert e.session is None and fully_released(h)
    s2 = e.start()
    assert s2.host._replies is not h._replies and e.send_once()["result"] == "accepted"


def test_f_api_reports_structured_failure(engine):
    from fastapi.testclient import TestClient
    from medt_sim.api import create_app
    from medt_sim.engine import Engine
    H = {"X-MEDT-Token": "t", "Origin": "http://127.0.0.1:8765"}
    vision = Engine()
    try:
        with TestClient(create_app(vision, serve_frontend=False, token="t", comms=engine),
                        base_url="http://127.0.0.1:8765") as c:
            c.post("/api/comms/start", headers=H)
            engine.session.host._replies.put("[]")
            r = c.post("/api/comms/send", headers=H)
            assert r.status_code == 502 and r.json()["error"] == "native_host_failed"
            assert "IPC protocol violation" in r.json()["detail"]
            assert c.get("/api/comms/status").json()["state"] == "error"
            r2 = c.post("/api/comms/send", headers=H)
            assert r2.status_code == 409  # structured refusal, never a 500 from KeyError
            assert c.post("/api/comms/stop", headers=H).status_code == 200
    finally:
        vision.shutdown()


# ---------------------------------------------------------------------------------------------------------- G
def test_g_continuous_transmission_stops_against_a_failed_host(engine):
    e = engine
    s = e.start()
    h = s.host
    e.set_continuous(True)
    w = s.workers[0]
    assert wait_for(lambda: s.counts["generated"] >= 2, 5)
    h._replies.put("[]")
    w.thread.join(5)
    assert not w.thread.is_alive() and w.error and "IPC protocol violation" in w.error
    assert s.state == "error" and h.failed
    n = h.requests
    with pytest.raises(RuntimeError):
        e.send_once()
    assert h.requests == n  # no further operational request reaches the failed host
    assert s.workers == [w]  # still owned until a lifecycle operation reaps the dead thread
    e.stop()
    assert e.session is None and s.workers == [] and fully_released(h)
    s2 = e.start()  # no stale reply can reach the replacement: fresh queue, fresh id scope
    assert s2.host._replies is not h._replies and s2.host._next_id == 0
    assert e.send_once()["result"] == "accepted"


# ---------------------------------------------------------------------------------------------------------- H
def test_h_all_valid_operations(host, engine):
    h = host()
    assert h.ready["cmd"] == "ready" and "id" not in h.ready
    assert h.rx(0, 86.8, b"\x01\x02")["cmd"] == "rx"  # FW-01 RX
    assert h.rx_at(b"\x03", [5000])["cmd"] == "rxv"
    run = h.run(8000)
    assert run["cmd"] == "run" and run["now_us"] >= 8000 and len(run["depth"]) == 16 and run["tail"]  # GPIO/PWM trace
    st = h.state()
    assert st["cmd"] == "state" and [run["id"], st["id"]] == [3, 4] and h.failed is None
    e = engine
    s = e.start()
    r = e.send_once()
    assert r["result"] == "accepted" and r["stage"] == "applied"
    out = e.snapshot()["output"]
    assert out["events"]["gpio"] > 0 and out["events"]["pca"] > 0
    e.set_continuous(True)
    assert wait_for(lambda: s.counts["applied"] >= 3, 5)
    e.set_continuous(False)
    e.stop()
    assert fully_released(s.host)
    s2 = e.start()
    e.send_once()
    rep = e.shutdown()
    assert rep["released"] is True and fully_released(s2.host)


# ---------------------------------------------------------------------------------------------------------- I
class PausingDict(dict):
    """Iterating its items pauses after the first entry (to force a registration during enumeration)."""

    def __init__(self, *a, paused=None, resume=None):
        super().__init__(*a)
        self.paused, self.resume = paused, resume

    def items(self):
        def gen():
            for i, kv in enumerate(dict.items(self)):
                yield kv
                if i == 0:
                    self.paused.set()
                    self.resume.wait(5)
        return gen()


def test_i_reader_snapshot_never_races_registration():
    h = NativeFirmwareHost(exe(), owner="snap")
    paused, resume = threading.Event(), threading.Event()
    h.readers = PausingDict({"stdout": _Reader("stdout", threading.Thread(target=lambda: None))},
                            paused=paused, resume=resume)
    out, err = {}, []

    def snapshot():
        try:
            out["state"] = h.reader_state()
        except Exception as e:  # the old unlocked enumeration raised "dictionary changed size during iteration"
            err.append(e)

    a = threading.Thread(target=snapshot)
    a.start()
    assert paused.wait(5)
    b = threading.Thread(target=h._register_reader, args=("stderr", _Reader("stderr", threading.Thread(target=lambda: None))))
    b.start()
    b.join(0.3)
    assert b.is_alive()  # registration waits for the in-progress snapshot instead of mutating under it
    resume.set()
    a.join(5)
    b.join(5)
    assert not err and out["state"] == {"stdout": "registered"}  # a coherent snapshot
    assert h.reader_state() == {"stdout": "registered", "stderr": "registered"}
