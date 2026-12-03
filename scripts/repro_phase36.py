"""Phase 3.6 reproductions of Codex's native IPC reply-integrity findings on 1aac2ca (needs the native host).

Invalid or uncorrelated replies are placed in the REAL reply queue ahead of the child's real reply; only public
host/engine methods are used, so the same script runs before and after remediation.
A scenario PASSES when the host fails closed (marked failed, the request rejected with a NativeHostError, later
requests refused) and the session does not keep reporting a healthy running receiver.
Run:  PYTHONPATH=backend python scripts/repro_phase36.py
"""
import json

from medt_sim.comms import native_host
from medt_sim.comms.native_host import NativeHostError
from medt_sim.comms.runtime import CommsEngine


def host():
    h = native_host.NativeFirmwareHost(native_host.find_executable()[0], owner="repro36", timeout_s=1.0)
    h.start()
    return h


def outcome(fn):
    try:
        r = fn()
        return f"returned {r.get('cmd') if isinstance(r, dict) else r!r}"
    except NativeHostError as e:
        return f"NativeHostError({str(e)[:60]})"
    except Exception as e:
        return f"UNSTRUCTURED {type(e).__name__}"


def scenario_a():
    h = host()
    try:
        h._replies.put("[]")  # valid JSON, wrong shape, ahead of the real RUN reply
        first = outcome(lambda: h.run(4000))
        failed = bool(h.failed)
        later = outcome(h.state)  # must be refused, never consume the earlier RUN reply
        ok = first.startswith("NativeHostError") and failed and later.startswith("NativeHostError")
        return ok, f"RUN -> {first}; host failed={failed}; next STATE -> {later}"
    finally:
        h.close()


def scenario_b():
    h = host()
    try:
        stray = dict(h.state())  # a well-formed STATE reply
        stray["cmd"] = "state"
        h._replies.put(json.dumps(stray))
        first = outcome(lambda: h.run(8000))
        ok = first.startswith("NativeHostError") and bool(h.failed)
        return ok, f"RUN with a STATE reply queued first -> {first}; host failed={bool(h.failed)}"
    finally:
        h.close()


def scenario_c():
    e = CommsEngine(join_timeout_s=0.5, ipc_timeout_s=1.0)
    try:
        s = e.start()
        results = []
        for bad in ("[]", '{"ok": true}'):
            if s.state != "running":
                results.append(f"{bad} -> send refused (session {s.state})")
                continue
            s.host._replies.put(bad)
            results.append(f"{bad} -> {outcome(e.send_once)}")
        snap = e.snapshot()
        unstructured = any("UNSTRUCTURED" in r for r in results)
        ok = not unstructured and snap["state"] != "running" and snap["native_host"]["failed"]
        return ok, f"{'; '.join(results)}; session state={snap['state']}; host failed={bool(snap['native_host']['failed'])}"
    finally:
        for _ in range(3):
            try:
                e.stop()
                break
            except Exception:
                pass
        e.shutdown()


if __name__ == "__main__":
    for name, fn in (("A valid JSON, invalid shape ([])", scenario_a),
                     ("B well-formed reply for the wrong command", scenario_b),
                     ("C manual Send with invalid replies", scenario_c)):
        ok, detail = fn()
        print(f"{'PASS' if ok else 'FAIL'}  {name}: {detail}")
