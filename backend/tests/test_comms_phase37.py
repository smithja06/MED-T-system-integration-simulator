"""Phase 3.7: native IPC semantic integrity, total numeric validation and atomic application accounting.

REAL native children. Most cases mutate a GENUINE reply in flight (a one-shot interceptor on the real reply queue),
so every check is exercised against real firmware output; the exact Codex case withholds RUN from the child and
injects a forged correlated reply. Assertions read packet traces, counters, host health and real resource state.
"""
import json
import queue
import threading

import pytest

from medt_sim.comms import native_host
from medt_sim.comms.native_host import (INT64_MAX, LOOP_US, NativeFirmwareHost, NativeHostError, NativeProtocolError,
                                        _int_in, _nonneg_int)
from medt_sim.comms.runtime import CommsEngine
from medt_sim.comms import v1

from conftest import wait_for

PIPES = ("stdin", "stdout", "stderr")


def exe():
    e, why = native_host.find_executable()
    if e is None:
        pytest.skip(f"native host unavailable: {why}")
    return e


def released(h):
    p = h.proc
    return p.poll() is not None and all(getattr(p, n).closed for n in PIPES) and h.released


class Mutate(queue.Queue):
    """One-shot: the next reply whose cmd matches is decoded, mutated, and re-encoded (allow_nan for NaN/inf)."""

    def __init__(self, cmd, fn):
        super().__init__(native_host.MAX_REPLY_QUEUE)
        self.cmd, self.fn, self.armed = cmd, fn, False

    def get(self, block=True, timeout=None):
        line = super().get(block, timeout)
        if self.armed and isinstance(line, str):
            obj = json.loads(line)
            if isinstance(obj, dict) and obj.get("cmd") == self.cmd:
                self.armed = False
                out = self.fn(obj)
                return out if isinstance(out, str) else json.dumps(obj)
        return line


def install(h, cmd, fn):
    q = Mutate(cmd, fn)
    while True:
        try:
            q.put_nowait(h._replies.get_nowait())
        except queue.Empty:
            break
    h._replies = q
    return q


@pytest.fixture
def host():
    hosts = []

    def make():
        h = NativeFirmwareHost(exe(), owner=f"t37-{len(hosts)}", timeout_s=1.0, close_grace_s=0.5)
        h.start()
        hosts.append(h)
        return h

    yield make
    for h in hosts:
        h.close()
        assert released(h)


@pytest.fixture
def engine():
    exe()
    e = CommsEngine(join_timeout_s=0.5, ipc_timeout_s=1.0, close_grace_s=0.5)
    e.update_config({"profile": "legacy16", "pattern": "fill", "state": 10})
    yield e
    for _ in range(3):
        try:
            e.stop()
            break
        except Exception:
            pass
    e.shutdown()


def raw_child_state(h):
    """The child's TRUE state, read without the host's request path (which is closed after a failure)."""
    stdin = getattr(h.proc.stdin, "_real", h.proc.stdin)
    stdin.write("@999999 STATE\n")
    stdin.flush()
    while True:
        line = native_host.queue.Queue.get(h._replies, timeout=3)
        obj = json.loads(line)
        if obj.get("id") == 999999:
            return obj


def assert_failed_closed(h, match):
    assert h.failed and match in h.failed
    with pytest.raises(NativeHostError):
        h.state()


# ============================================================================================================== A
class WithholdRun:
    def __init__(self, real, replies, forge):
        self._real, self._replies, self._forge, self.done = real, replies, forge, False

    def write(self, line):
        if not self.done and " RUN " in f" {line}":
            self.done = True
            self._replies.put(json.dumps(self._forge(int(line.split()[0][1:]))))
            return len(line)
        return self._real.write(line)

    def __getattr__(self, n):
        return getattr(self._real, n)


def test_a_exact_impossible_run_reproduction(engine):
    s = engine.start()
    h = s.host

    def forge(rid):
        return {"ok": True, "cmd": "run", "id": rid, "now_us": 0, "window_us": 0, "loops": 0,
                "depth": [100] * 16, "blink": [2] * 16, "led_on": [0.0] * 16,
                "events": {"gpio": 0, "pca": 0, "freq": 1}, "rx_pending": 0, "input_index": 0, "discarding": False,
                "tail": []}

    h.proc.stdin = WithholdRun(h.proc.stdin, h._replies, forge)
    with pytest.raises(NativeProtocolError, match="semantic violation"):
        engine.send_once()
    rec = s.history[-1]
    assert rec["result"] == "native_host_failed" and rec["applied"] is None and rec["vt_applied_us"] is None
    assert rec["stage"] == "delivered" and rec["vt_delivered_us"] == 1303  # the genuine UART event is kept
    assert s.counts["applied"] == s.counts["accepted"] == 0 and s.counts["delivered"] == 1 and s.counts["failed"] == 1
    assert s.state == "error" and engine.snapshot()["output"] is None
    truth = raw_child_state(h)  # independent: the child never ran and still holds the 15 bytes
    assert truth["now_us"] == 0 and truth["rx_pending"] == 15 and truth["depth"] == [0] * 16
    assert_failed_closed(h, "semantic violation")
    h.proc.stdin = h.proc.stdin._real
    engine.stop()
    assert engine.session is None and released(h)


# ============================================================================================================== B
def _first_run_then(h, mutate, until=16_000):
    h.run(8000)  # genuine, accepted
    install(h, "run", mutate).armed = True
    with pytest.raises(NativeProtocolError, match="semantic violation"):
        h.run(until)
    assert_failed_closed(h, "semantic violation")


TIME_CASES = {
    "time moved backward": lambda r: r.update(now_us=4000, window_us=0),
    "insufficient advancement": lambda r: r.update(now_us=12_000, window_us=4000),
    "overshoot beyond one loop": lambda r: r.update(now_us=24_000, window_us=16_000),
    "window does not match the advance": lambda r: r.update(window_us=r["window_us"] + 1),
    "no loop although time advanced": lambda r: r.update(loops=0),
    "loops exceed the window": lambda r: r.update(loops=r["window_us"] + 1),
    "event counters impossible": lambda r: r["events"].update(pca=r["events"]["pca"] + 1),
    "trace after the firmware clock": lambda r: r["tail"][-1].__setitem__(0, r["now_us"] + 1),
    "trace before the window": lambda r: r["tail"][0].__setitem__(0, r["now_us"] - r["window_us"] - 1),
    "trace out of order": lambda r: r["tail"].reverse(),
    "outputs changed without consumption": lambda r: r.update(depth=[25] * 16),
    "no trace although loop() ran": lambda r: r.update(tail=[]),
}


@pytest.mark.parametrize("name", list(TIME_CASES))
def test_b_native_time_and_output_consistency(host, name):
    _first_run_then(host(), TIME_CASES[name])


def _rx_then_run(h, mutate, run_until):
    wire = v1.build_packet(1, [10] * 16)
    h.rx_at(wire, [20_000 + 87 * (i + 1) for i in range(len(wire))])  # arrives 20.087 .. 21.305 ms
    install(h, "run", mutate).armed = True
    with pytest.raises(NativeProtocolError, match="semantic violation"):
        h.run(run_until)
    assert_failed_closed(h, "semantic violation")


def test_b_bytes_consumed_before_arrival_rejected(host):
    # RUN 8000 ends at 8000 us; the bytes arrive from 20 ms: claiming them consumed (and the packet applied) is impossible
    _rx_then_run(host(), lambda r: r.update(rx_pending=0, depth=[100] * 16, blink=[2] * 16), 8000)


def test_b_pending_count_inconsistent(host):
    _rx_then_run(host(), lambda r: r.update(rx_pending=r["rx_pending"] + 1), 8000)
    _rx_then_run(host(), lambda r: r.update(rx_pending=r["rx_pending"] - 1), 8000)


def test_b_arrived_bytes_left_unconsumed_rejected(host):
    # RUN 40000 reads every byte that arrived by the end of the window: reporting them still pending is impossible
    _rx_then_run(host(), lambda r: r.update(rx_pending=15), 40_000)


def test_b_rxv_and_state_replies(host):
    h = host()
    install(h, "rxv", lambda r: r.update(rx_pending=r["rx_pending"] + 1)).armed = True
    with pytest.raises(NativeProtocolError, match="semantic violation"):
        h.rx_at(b"\x01\x02", [100, 200])
    h2 = host()
    h2.run(8000)
    install(h2, "state", lambda r: r.update(now_us=r["now_us"] + 4000)).armed = True
    with pytest.raises(NativeProtocolError, match="STATE differs"):
        h2.state()


def test_b_legitimate_overshoot_noop_and_valid_replies(host):
    h = host()
    r = h.run(9001)  # not a multiple of the loop: legitimately ends at the end of the loop in progress
    assert 9001 <= r["now_us"] < 9001 + LOOP_US and r["now_us"] == 12_000 and r["loops"] == 3
    r2 = h.run(10_000)  # already past: nothing runs
    assert (r2["now_us"], r2["loops"], r2["window_us"]) == (12_000, 0, 0)
    wire = v1.build_packet(1, [10] * 16)
    h.rx(13_000, 86.806, wire)
    r3 = h.run(20_000)
    assert r3["rx_pending"] == 0 and r3["depth"] == [100] * 16
    assert h.state()["now_us"] == r3["now_us"] and h.failed is None


# ============================================================================================================== C
def _huge(obj):
    obj["led_on"][0] = 0
    return json.dumps(obj).replace('"led_on": [0,', '"led_on": [' + str(10 ** 400) + ",", 1)


def test_c_huge_json_integer_fails_closed(host):
    h = host()
    install(h, "run", _huge).armed = True
    with pytest.raises(NativeProtocolError, match="invalid led_on"):
        h.run(8000)
    assert_failed_closed(h, "invalid led_on")


def test_c_huge_json_integer_through_manual_send_and_api(engine):
    from fastapi.testclient import TestClient
    from medt_sim.api import create_app
    from medt_sim.engine import Engine
    H = {"X-MEDT-Token": "t", "Origin": "http://127.0.0.1:8765"}
    vision = Engine()
    try:
        with TestClient(create_app(vision, serve_frontend=False, token="t", comms=engine),
                        base_url="http://127.0.0.1:8765") as c:
            c.post("/api/comms/start", headers=H)
            s = engine.session
            install(s.host, "run", _huge).armed = True
            r = c.post("/api/comms/send", headers=H)
            assert r.status_code == 502 and r.json()["error"] == "native_host_failed"  # not 500 internal_error
            assert "invalid led_on" in r.json()["detail"]
            rec = s.history[-1]
            assert rec["result"] == "native_host_failed" and s.counts["applied"] == 0  # not left unresolved
            st = c.get("/api/comms/status").json()
            assert st["state"] == "error" and st["native_host"]["failed"] and st["output"] is None
            with pytest.raises(NativeHostError):
                s.host.state()
            assert c.post("/api/comms/stop", headers=H).status_code == 200
    finally:
        vision.shutdown()


# ============================================================================================================== D
BAD_VALUES = {"huge+": 10 ** 400, "huge-": -10 ** 400, "int64+1": 2 ** 63, "negative": -1, "nan": float("nan"),
              "inf": float("inf"), "-inf": float("-inf"), "bool": True, "string": "1", "null": None, "fraction": 1.5}
FIELDS = {
    "now_us": lambda r, v: r.update(now_us=v),
    "window_us": lambda r, v: r.update(window_us=v),
    "loops": lambda r, v: r.update(loops=v),
    "rx_pending": lambda r, v: r.update(rx_pending=v),
    "input_index": lambda r, v: r.update(input_index=v),
    "events.gpio": lambda r, v: r["events"].update(gpio=v),
    "depth[0]": lambda r, v: r["depth"].__setitem__(0, v),
    "blink[0]": lambda r, v: r["blink"].__setitem__(0, v),
    "led_on[0]": lambda r, v: r["led_on"].__setitem__(0, v),
    "tail[0].t": lambda r, v: r["tail"][0].__setitem__(0, v),
    "tail[0].value": lambda r, v: r["tail"][0].__setitem__(3, v),
}


@pytest.mark.parametrize("field", list(FIELDS))
@pytest.mark.parametrize("value", list(BAD_VALUES))
def test_d_numeric_validation_matrix(host, field, value):
    h = host()
    v = BAD_VALUES[value]

    def mutate(r):
        FIELDS[field](r, v)
        return json.dumps(r)  # NaN / Infinity are emitted as JSON tokens; huge ints stay exact

    install(h, "run", mutate).armed = True
    with pytest.raises(NativeProtocolError):  # the authoritative path; never OverflowError/TypeError/ValueError
        h.run(8000)
    assert h.failed and isinstance(h.failed, str)
    with pytest.raises(NativeHostError):
        h.state()


def test_d_integer_bounds_exact():
    assert _nonneg_int(0) and _nonneg_int(INT64_MAX) and not _nonneg_int(INT64_MAX + 1) and not _nonneg_int(-1)
    assert not _nonneg_int(True) and not _nonneg_int(1.0) and not _nonneg_int(10 ** 400) and not _nonneg_int(None)
    assert _int_in(14, 0, 14) and not _int_in(15, 0, 14) and not _int_in(False, 0, 14)


# ============================================================================================================== E
def test_e_unexpected_validator_exception_fails_closed(host, monkeypatch):
    h = host()

    def boom(*a, **k):
        raise ZeroDivisionError("injected validator defect")

    monkeypatch.setattr(h, "_semantics", boom)
    with pytest.raises(NativeProtocolError, match="validator failure.*ZeroDivisionError: injected validator defect"):
        h.run(8000)
    assert h.failed and "ZeroDivisionError" in h.failed  # diagnosable
    monkeypatch.undo()
    with pytest.raises(NativeHostError):
        h.state()  # the channel is never reused
    h2 = host()
    monkeypatch.setattr(native_host, "_shape_errors", boom)  # a defect in the structural validator, too
    with pytest.raises(NativeProtocolError, match="validator failure"):
        h2.state()
    assert h2.failed


# ============================================================================================================== F
def test_f_atomic_application_accounting(engine):
    s = engine.start()
    first = engine.send_once()
    assert first["result"] == "accepted" and s.counts["applied"] == 1
    out_before = engine.snapshot()["output"]
    # the next RUN reply carries the correct outputs (early fields valid) but an impossible trace (late field)
    install(s.host, "run", lambda r: r["tail"][-1].__setitem__(0, r["now_us"] + 999)).armed = True
    with pytest.raises(NativeProtocolError):
        engine.send_once()
    second = s.history[-1]
    assert second["result"] == "native_host_failed" and second["applied"] is None and second["vt_applied_us"] is None
    assert second["stage"] == "delivered" and second["vt_delivered_us"] is not None  # transport history kept
    assert s.counts["applied"] == 1 and s.counts["accepted"] == 1 and s.last_applied_seq == first["packet_seq"]
    assert s.history[0]["result"] == "accepted" and s.history[0]["applied"] is True  # earlier truth untouched
    assert s.last_output["now_us"] == out_before["now_us"]  # authoritative output not updated from the bad reply
    assert engine.snapshot()["output"] is None and engine.snapshot()["state"] == "error"
    engine.stop()
    assert released(s.host)


# ============================================================================================================== G
def test_g_continuous_transmission_semantic_failure(engine):
    s = engine.start()
    h = s.host
    engine.set_continuous(True)
    w = s.workers[0]
    assert wait_for(lambda: s.counts["applied"] >= 2, 5)
    install(h, "run", lambda r: r.update(rx_pending=r["rx_pending"] + 3)).armed = True
    w.thread.join(5)
    assert not w.thread.is_alive() and "semantic violation" in (w.error or "")
    applied, n = s.counts["applied"], h.requests
    assert s.state == "error" and h.failed and engine.snapshot()["output"] is None
    with pytest.raises(RuntimeError):
        engine.send_once()
    assert h.requests == n and s.counts["applied"] == applied
    assert s.workers == [w]
    engine.stop()
    assert engine.session is None and released(h) and s.workers == []
    s2 = engine.start()
    assert s2.host._replies is not h._replies and engine.send_once()["result"] == "accepted"


# ============================================================================================================== H
def test_h_normal_native_behaviour(host, engine):
    h = host()
    with pytest.raises(NativeHostError, match="rejected request: RUN span exceeds 10 s"):
        h.request("RUN 99999999999")  # a correlated rejection: no state change, host usable
    with pytest.raises(NativeHostError, match="rejected request: bad hex"):
        h.request("RX 0 1 01zz")  # rejected atomically by the C++ host: nothing queued
    assert h.failed is None and h.state()["rx_pending"] == 0
    h.rx(0, 86.806, v1.build_packet(3, [5] * 16))
    r = h.run(8000)
    assert r["rx_pending"] == 0 and r["depth"] == [60] * 16 and r["tail"] and h.state()["depth"] == [60] * 16
    s = engine.start()
    assert engine.send_once()["result"] == "accepted"
    engine.set_continuous(True)
    assert wait_for(lambda: s.counts["applied"] >= 3, 5)
    engine.set_continuous(False)
    assert s.host.failed is None
    engine.stop()
    assert released(s.host)
    s2 = engine.start()
    engine.send_once()
    assert engine.shutdown()["released"] is True and released(s2.host)


# ============================================================================================================== I
def test_i_protocol_failure_with_held_reader(engine):
    holder, reached = threading.Event(), threading.Event()
    s = engine.start()
    h = s.host

    def hold(stream):
        if stream == "stdout":
            reached.set()
            holder.wait(10)

    h.test_hooks["reader_before_exit"] = hold
    install(h, "run", _huge).armed = True
    with pytest.raises(NativeProtocolError):
        engine.send_once()
    with pytest.raises(Exception, match="still alive"):
        engine.stop()  # the child exits, but the stdout reader is held: cleanup cannot be claimed
    assert reached.is_set() and engine.session is s and not h.released
    with pytest.raises(Exception):
        engine.start()  # replacement refused
    holder.set()
    h.readers["stdout"].thread.join(5)
    engine.stop()
    assert engine.session is None and released(h)
