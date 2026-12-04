"""Phase 3.8: exact native execution invariants, FIFO/delimiter causality, exactly-once transport accounting and the
complete IPC decoding boundary. Property-style tests over deterministic, seeded, bounded workloads on REAL children.

Authentic replies must always be ACCEPTED (this proves the host's model matches the real firmware); targeted
mutations of them must be REJECTED through NativeProtocolError, after which no ordinary request may succeed.
"""
import json
import queue
import random
import threading
import time

import pytest

from medt_sim.comms import native_host, v1
from medt_sim.comms.native_host import (LOOP_US, MAX_REPLY_CHARS, SETUP_EVENTS, NativeFirmwareHost, NativeHostError,
                                        NativeProtocolError)
from medt_sim.comms.runtime import CommsEngine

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
    def __init__(self, cmd, fn):
        super().__init__(native_host.MAX_REPLY_QUEUE)
        self.cmd, self.fn, self.armed = cmd, fn, True

    def get(self, block=True, timeout=None):
        line = super().get(block, timeout)
        if self.armed and isinstance(line, str) and f'"cmd":"{self.cmd}"' in line:
            self.armed = False
            obj = json.loads(line)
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


@pytest.fixture
def host():
    hosts = []

    def make():
        h = NativeFirmwareHost(exe(), owner=f"t38-{len(hosts)}", timeout_s=1.0, close_grace_s=0.5)
        h.start()
        hosts.append(h)
        return h

    yield make
    for h in hosts:
        h.close()
        assert released(h)


def rejected_closed(h, call, match="violation"):
    with pytest.raises(NativeProtocolError, match=match):
        call()
    assert h.failed
    with pytest.raises(NativeHostError):
        h.state()  # no later ordinary request succeeds against the same host


def oracle_end(t0, h):
    return t0 + max(0, -(-(h - t0) // LOOP_US)) * LOOP_US


WIRE = v1.build_packet(1, [10] * 16)  # 15 bytes: 14 frame bytes + delimiter


# ============================================================================================ exact native clock
def test_clock_property_authentic_replies_match_the_integer_oracle(host):
    h = host()
    t = 0
    for horizon in (0, 1, 3999, 4000, 4001, 7999, 8000, 8001, 8001, 50_000, 49_999, 123_457, 123_457 + 4000):
        r = h.run(horizon)
        expected = oracle_end(t, horizon)
        assert r["now_us"] == expected and r["window_us"] == expected - t and r["loops"] == (expected - t) // LOOP_US
        t = expected
    assert h.failed is None


def test_setup_event_baseline_is_deterministic(host):
    h = host()
    assert h.state()["events"] == SETUP_EVENTS  # sketch setup(): 4 digitalWrite, 4 setPin, 1 setPWMFreq


@pytest.mark.parametrize("delta", [-4000, -1, 1, 3999, 4000])
def test_clock_property_shifted_end_time_rejected(host, delta):
    h = host()
    h.run(8000)
    install(h, "run", lambda r: r.update(now_us=r["now_us"] + delta, window_us=r["window_us"] + delta))
    rejected_closed(h, lambda: h.run(50_000), "runs exactly")


@pytest.mark.parametrize("field,delta", [("loops", 1), ("loops", -1), ("window_us", 4000)])
def test_clock_property_loop_count_and_window_exact(host, field, delta):
    h = host()
    install(h, "run", lambda r: r.update({field: r[field] + delta}))
    rejected_closed(h, lambda: h.run(50_000), "runs exactly")


def test_first_window_event_baseline_validated(host):
    h = host()
    install(h, "run", lambda r: r["events"].update(pca=r["events"]["pca"] + 1))  # the very first RUN
    rejected_closed(h, lambda: h.run(8000), "event counters")


def test_noop_runs_remain_accepted(host):
    h = host()
    a = h.run(10_000)
    b = h.run(5_000)
    c = h.run(a["now_us"])
    assert (b["now_us"], b["loops"], c["now_us"], c["loops"]) == (a["now_us"], 0, a["now_us"], 0)


def test_codex_a1_exact_reproduction(host):
    h = host()
    authentic = host().run(50_000)
    assert (authentic["now_us"], authentic["loops"]) == (52_000, 13)
    install(h, "run", lambda r: r.update(now_us=52_001, window_us=52_001))
    rejected_closed(h, lambda: h.run(50_000), "runs exactly")


# ============================================================================================ FIFO + delimiter causality
def _schedule(start, gap):
    return [start + gap * (i + 1) for i in range(len(WIRE))]


def test_codex_a2_delimiter_not_yet_consumed(host):
    sched = [285 * (i + 1) for i in range(14)] + [4001]
    authentic = host()
    authentic.rx_at(WIRE, sched)
    r = authentic.run(4000)  # authentic partial-frame handling is accepted
    assert (r["rx_pending"], r["input_index"], r["discarding"], r["depth"][0]) == (1, 14, False, 0)
    r2 = authentic.run(8000)  # the delimiter is read by the next window: the frame applies
    assert r2["rx_pending"] == 0 and r2["depth"] == [100] * 16 and r2["input_index"] == 0
    for mutate in (lambda r: r.update(depth=[100] * 16, blink=[2] * 16),
                   lambda r: r.update(now_us=4001, window_us=4001, rx_pending=0, depth=[100] * 16, blink=[2] * 16,
                                      input_index=0)):
        h = host()
        h.rx_at(WIRE, sched)
        install(h, "run", mutate)
        rejected_closed(h, lambda: h.run(4000))


@pytest.mark.parametrize("delim_at,consumed", [(4000, True), (4001, False)])
def test_delimiter_on_and_one_microsecond_after_a_read_boundary(host, delim_at, consumed):
    h = host()
    h.rx_at(WIRE, [100 * (i + 1) for i in range(14)] + [delim_at])
    r = h.run(4000)
    assert (r["rx_pending"] == 0) == consumed and (r["depth"] == [100] * 16) == consumed


def _frames(rng):
    good = v1.build_packet(rng.randrange(65536), [rng.choice(v1.LEGACY_VALID_STATES) for _ in range(16)])
    bad_crc = bytearray(good)
    bad_crc[-2] ^= 0x40 if bad_crc[-2] ^ 0x40 else 0x41
    return {"complete": bytes(good), "partial": bytes(good[:rng.randrange(1, 14)]), "malformed": bytes(bad_crc),
            "empty": b"\x00", "oversized": bytes([7] * 20) + b"\x00"}


@pytest.mark.parametrize("seed", range(6))
def test_fifo_property_authentic_runs_always_accepted(host, seed):
    """Seeded schedules of complete, partial, malformed, empty and oversized (discarding) frames, split across many
    RUNs with random horizons: every authentic reply is accepted, i.e. the host's exact FIFO/parser model agrees with
    the real firmware; depth only ever changes on a run that consumed a complete-frame delimiter."""
    rng = random.Random(seed)
    h = host()
    t_arr, t_run = 0, 0
    for _ in range(8):
        kinds = _frames(rng)
        data = b"".join(kinds[k] for k in rng.sample(list(kinds), k=3))
        sched = []
        for _b in data:
            t_arr += rng.choice((1, 37, 86, 400, 4000))
            sched.append(t_arr)
        h.rx_at(data, sched)
        for _r in range(rng.randrange(1, 4)):
            before = h._model
            t_run += rng.choice((1, 999, 4000, 4001, 9000))
            out = h.run(t_run)
            if tuple(out["depth"]) != before.depth:
                consumed = len(before.pending) - out["rx_pending"]
                assert any(b == 0 for _, b in before.pending[:consumed])  # never without a consumed delimiter
    assert h.failed is None


FIFO_MUTATIONS = {
    "pending +1": lambda r: r.update(rx_pending=r["rx_pending"] + 1),
    "pending -1": lambda r: r.update(rx_pending=r["rx_pending"] - 1),
    "input_index +1": lambda r: r.update(input_index=min(14, r["input_index"] + 1)) if r["input_index"] < 14 else r.update(input_index=0),
    "discarding flipped": lambda r: r.update(discarding=not r["discarding"]),
    "depth without delimiter": lambda r: r.update(depth=[60] * 16),
}


@pytest.mark.parametrize("name", list(FIFO_MUTATIONS))
def test_fifo_property_contradictory_queue_or_parser_state_rejected(host, name):
    h = host()
    # 10 frame bytes, no delimiter: 5 arrive before the RUN ends, 5 after (authentic: 5 consumed, 5 pending)
    h.rx_at(WIRE[:10], [100 * (i + 1) for i in range(5)] + [9000 + i for i in range(5)])
    install(h, "run", FIFO_MUTATIONS[name])
    before = h._model
    with pytest.raises(NativeProtocolError):
        h.run(8000)
    assert h._model is before  # a rejected reply commits no new confirmed state


def test_rejected_rx_does_not_change_the_tracked_queue(host):
    h = host()
    with pytest.raises(NativeHostError, match="bad hex"):
        h.request("RX 0 1 01zz")
    with pytest.raises(NativeHostError, match="bad RXV"):
        h.request("RXV 0102 50 10")  # non-monotonic
    assert h._model.pending == () and h.state()["rx_pending"] == 0


# ============================================================================================ decoding boundary
BOUNDARY = {
    "malformed syntax": lambda r: '{"ok": true, "cmd":',
    "deep nesting under the size limit": lambda r: "[" * 7000 + "]" * 7000,
    "deep nesting over the size limit": lambda r: "[" * 20000 + "]" * 20000,
    "oversized valid JSON": lambda r: json.dumps({**r, "pad": " " * (MAX_REPLY_CHARS + 10)}),
    "huge decimal integer": lambda r: '{"x": ' + "9" * 5000 + "}",  # exceeds Python's int-parsing digit limit
    "top-level array": lambda r: "[]",
    "wrong id": lambda r: r.update(id=r["id"] + 3),
    "wrong operation": lambda r: r.update(cmd="state"),
    "missing field": lambda r: r.pop("tail"),
    "extra field": lambda r: r.update(extra=1),
    "invalid numeric": lambda r: r.update(loops=1.5),
    "impossible timing": lambda r: r.update(now_us=r["now_us"] + 1, window_us=r["window_us"] + 1),
    "contradictory queue": lambda r: r.update(rx_pending=r["rx_pending"] + 2),
    "invalid trace": lambda r: r["tail"][0].__setitem__(1, "z"),
}


@pytest.mark.parametrize("name", list(BOUNDARY))
def test_fail_closed_boundary_property(host, name):
    h = host()
    install(h, "run", BOUNDARY[name])
    model = h._model
    rejected_closed(h, lambda: h.run(8000), "violation|malformed")
    assert h._model is model  # the last confirmed state is preserved


class ReaderFault:
    """Wraps the REAL stdout: lets the ready line through, then injects a fault into the bounded reader."""

    def __init__(self, real, fault):
        self._real, self.fault, self.calls = real, fault, 0

    def readline(self, *a):
        self.calls += 1
        if self.calls == 1:
            return self._real.readline(*a)
        return self.fault(self, *a)

    def __getattr__(self, n):
        return getattr(self._real, n)


def _undecodable(self, *a):
    raise UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte")


@pytest.mark.parametrize("fault,match", [(_undecodable, "not valid UTF-8")])
def test_reader_decoding_faults_fail_closed(monkeypatch, fault, match):
    real_popen = native_host.subprocess.Popen

    def popen(*a, **k):
        p = real_popen(*a, **k)
        p.stdout = ReaderFault(p.stdout, fault)
        return p

    monkeypatch.setattr(native_host.subprocess, "Popen", popen)
    h = NativeFirmwareHost(exe(), owner="t38-reader", timeout_s=1.0, close_grace_s=0.5)
    try:
        h.start()
        h.readers["stdout"].thread.join(5)  # Phase 3.9: the reader itself fails the host when the stream breaks
        assert h.failed and match in h.failed
        with pytest.raises(NativeHostError, match=match):  # refused before any IPC: the host is already failed
            h.state()
    finally:
        h.close()
    assert released(h)


def test_bounded_reader_reports_oversized_lines_without_accumulating(monkeypatch):
    real_popen = native_host.subprocess.Popen
    seen = []

    class Chunked:
        def __init__(self, real):
            self._real, self.calls = real, 0
            self._huge = iter(["y" * (MAX_REPLY_CHARS + 2)] * 4 + ["end\n"])  # bound: content + CRLF (3.10)

        def readline(self, limit=-1):
            self.calls += 1
            if self.calls == 1:
                return self._real.readline(limit)
            seen.append(limit)
            try:
                return next(self._huge)
            except StopIteration:
                return self._real.readline(limit)

        def __getattr__(self, n):
            return getattr(self._real, n)

    def popen(*a, **k):
        p = real_popen(*a, **k)
        p.stdout = Chunked(p.stdout)
        return p

    monkeypatch.setattr(native_host.subprocess, "Popen", popen)
    h = NativeFirmwareHost(exe(), owner="t38-big", timeout_s=1.0, close_grace_s=0.5)
    try:
        h.start()
        rejected_closed(h, h.state, "exceeds")
        assert seen and all(lim == MAX_REPLY_CHARS + 2 for lim in seen)  # every read bounded (content + CRLF)
    finally:
        h.close()
    assert released(h)


def test_codex_c_deep_nesting_exact_reproduction(host):
    h = host()
    install(h, "state", lambda r: "[" * 20000 + "]" * 20000)
    rejected_closed(h, h.state, "malformed native reply")


# ============================================================================================ confirmed-state aliasing
def test_returned_telemetry_never_aliases_confirmed_state(host):
    h = host()
    r = h.run(8000)
    r["tail"][0][0] = 123
    r["tail"].clear()
    r["depth"][0] = 25
    r["events"]["gpio"] = 0
    r["led_on"][0] = 0.2
    s = h.state()  # a genuine STATE still matches the (untouched) confirmed state
    assert s["tail"] and s["now_us"] == 8000 and h.failed is None
    s["tail"][0][0] = 9
    assert h.state()["tail"][0][0] != 9


# ============================================================================================ exactly-once transport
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


def conserved(s):
    c = s.counts
    hist = list(s.history)
    delivered = [r for r in hist if r["vt_delivered_us"] is not None]
    assert c["delivered"] == s.uart.frames_delivered == len(delivered)
    assert c["bytes_delivered"] == s.uart.bytes_delivered
    assert c["applied"] <= c["accepted"] <= c["delivered"]
    assert not any(r["result"] in ("native_host_failed", "receiver_failed") and r["applied"] for r in hist)


def _fail(where, engine):
    def boom(*a, **k):
        raise RuntimeError(f"injected failure ({where})")
    if where == "late":
        engine._resolve_native = boom  # after transport accounting
        engine._resolve_experimental_batch = boom
    return boom


@pytest.mark.parametrize("profile", ["legacy16", "experimental24"])
@pytest.mark.parametrize("mode", ["manual", "continuous", "batch"])
def test_exactly_once_transport_after_a_late_failure(engine, profile, mode):
    engine.update_config({"profile": profile, "pattern": "fill", "state": 10})
    s = engine.start()
    assert engine.send_once()["result"] == "accepted"  # an earlier confirmed outcome
    _fail("late", engine)
    if mode == "batch":
        engine._generate(s, s.cfg, s.vt_us, time.perf_counter_ns())
    if mode == "continuous":
        engine.set_continuous(True)
        s.workers[0].thread.join(5)
    else:
        with pytest.raises(NativeHostError, match="injected"):
            engine.send_once()
    n = 1 + (2 if mode == "batch" else 1)
    bytes_per = 15 if profile == "legacy16" else 19
    assert s.counts["delivered"] == n and s.counts["bytes_delivered"] == n * bytes_per
    assert s.counts["applied"] == 1 and s.history[0]["result"] == "accepted"  # earlier outcome untouched
    failed = [r for r in s.history if r["result"] in ("native_host_failed", "receiver_failed")]
    assert failed and all(r["stage"] == "delivered" and r["applied"] is None for r in failed)
    assert s.state == "error"
    conserved(s)
    engine.__dict__.pop("_resolve_native", None)
    engine.__dict__.pop("_resolve_experimental_batch", None)


def test_early_failure_keeps_genuine_transport(engine, monkeypatch):
    engine.update_config({"profile": "legacy16", "pattern": "fill", "state": 10})
    s = engine.start()

    def boom(*a, **k):
        raise RuntimeError("injected failure before receiver processing")

    monkeypatch.setattr(s.receiver, "feed", boom)
    with pytest.raises(NativeHostError):
        engine.send_once()
    assert s.counts["delivered"] == 1 and s.counts["bytes_delivered"] == 15  # the UART delivery is not erased
    assert s.history[-1]["stage"] == "delivered" and s.history[-1]["result"] == "native_host_failed"
    conserved(s)


@pytest.mark.parametrize("seed", range(4))
def test_transport_conservation_property(engine, seed):
    """Seeded sequences of sends/advances with delivery delays and faults, ending in a late receiver failure."""
    rng = random.Random(seed)
    engine.update_config({"profile": rng.choice(["legacy16", "experimental24"]), "pattern": "random", "seed": seed,
                          "uart": {"delivery_delay_us": rng.choice([0, 30_000, 120_000]),
                                   "drop_probability": 0.1, "corrupt_probability": 0.1, "seed": seed}})
    s = engine.start()
    for _ in range(rng.randrange(5, 15)):
        (engine.send_once if rng.random() < 0.7 else engine.advance_once)()
        conserved(s)
    _fail("late", engine)
    with pytest.raises(NativeHostError):
        for _ in range(10):
            engine.send_once()
    conserved(s)
    engine.__dict__.pop("_resolve_native", None)
    engine.__dict__.pop("_resolve_experimental_batch", None)


# ============================================================================================ runtime recovery
def test_runtime_recovery_after_decoder_failure_with_held_reader(engine):
    engine.update_config({"profile": "legacy16", "pattern": "fill", "state": 10})
    s = engine.start()
    h = s.host
    gate = threading.Event()
    h.test_hooks["reader_before_exit"] = lambda stream: gate.wait(10) if stream == "stdout" else None
    install(h, "run", lambda r: "[" * 20000 + "]" * 20000)
    with pytest.raises(NativeHostError, match="malformed"):
        engine.send_once()  # structured, never a raw RecursionError
    assert s.state == "error" and s.counts["delivered"] == 1 and s.counts["applied"] == 0
    with pytest.raises(Exception, match="still alive"):
        engine.stop()
    with pytest.raises(Exception):
        engine.start()  # replacement blocked until actual release
    gate.set()
    h.readers["stdout"].thread.join(5)
    engine.stop()
    assert engine.session is None and released(h)
    engine.update_config({"profile": "legacy16"})
    engine.start()
    assert engine.send_once()["result"] == "accepted"
