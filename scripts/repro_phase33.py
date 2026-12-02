"""Phase 3.3 reproductions of the Codex findings on 0ea49ab (both need the native host).

A: Popen.wait() raises OSError after the REAL child has exited -> Stop must not discard ownership of open pipes.
B: Off pauses before its completion check while On starts a replacement -> Off must not report the replacement.
Uses only behaviour present before and after remediation.  Run:  PYTHONPATH=backend python scripts/repro_phase33.py
"""
import threading

from medt_sim.comms.runtime import CommsEngine


def finding_a():
    e = CommsEngine(join_timeout_s=0.3)
    s = e.start()
    p = s.host.proc
    real_wait = p.wait

    def wait_then_raise(timeout=None):
        real_wait(timeout)  # the child really exits (QUIT was sent)
        raise OSError("injected: wait failed after exit")

    p.wait = wait_then_raise
    try:
        e.stop()
        first = "success"
    except Exception as ex:
        first = type(ex).__name__
    pipes = {n: getattr(p, n).closed for n in ("stdin", "stdout", "stderr")}
    owned_after_first = e.session is s
    p.wait = real_wait
    try:
        e.stop()
        second = "success" if e.session is None else "still owned"
    except Exception as ex:
        second = type(ex).__name__
    pipes2 = {n: getattr(p, n).closed for n in ("stdin", "stdout", "stderr")}
    leaked = (first == "success" and not all(pipes.values()))
    ok = not leaked and all(pipes2.values()) and p.poll() is not None and e.session is None
    for n in ("stdin", "stdout", "stderr"):  # never leave the repro itself leaking
        try:
            getattr(p, n).close()
        except Exception:
            pass
    e.shutdown()
    return ok, (f"first Stop={first} (pipes closed {pipes}, session kept={owned_after_first}); "
                f"second Stop={second} (pipes closed {pipes2}); child exited={p.poll() is not None}")


def finding_b():
    e = CommsEngine(join_timeout_s=1.0)
    s = e.start()
    e.set_continuous(True)
    w1 = s.workers[0]
    real_reap, paused, resume = e._reap, threading.Event(), threading.Event()
    calls = {"off": 0}

    def reap(sess):
        out = real_reap(sess)
        if threading.current_thread().name == "off-op":
            calls["off"] += 1  # 1st: under the lifecycle lock (before cancel); 2nd: after the join, lock released
        if threading.current_thread().name == "off-op" and calls["off"] == 2 and not paused.is_set():
            paused.set()  # Off has joined worker 1; hold it before its completion check
            resume.wait(10)
        return out

    e._reap = reap
    result = {}

    def off():
        try:
            e.set_continuous(False)
            result["off"] = "success"
        except Exception as ex:
            result["off"] = f"{type(ex).__name__}: {ex}"

    t = threading.Thread(target=off, name="off-op")
    t.start()
    paused.wait(10)
    e.set_continuous(True)  # worker 1 is dead -> replacement worker 2
    w2 = [w for w in s.workers if w is not w1][0]
    resume.set()
    t.join(10)
    w2_alive, w2_cancelled = w2.thread.is_alive(), w2.token.is_set()  # observed BEFORE any shutdown
    ok = result["off"] == "success" and w2_alive and not w2_cancelled and not w1.thread.is_alive()
    e._reap = real_reap
    e.shutdown()
    return ok, f"Off result={result['off']!r}; worker 2 alive={w2_alive}, cancelled by Off={w2_cancelled}"


if __name__ == "__main__":
    for name, fn in (("A wait() OSError after real exit", finding_a), ("B Off reports replacement worker", finding_b)):
        ok, detail = fn()
        print(f"{'PASS' if ok else 'FAIL'}  {name}: {detail}")
