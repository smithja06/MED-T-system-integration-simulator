"""TD-13 reproduction: retained open-frame provenance vs packets sent under sustained truncation.

    PYTHONPATH=backend python scripts/repro_td13.py [experimental24|legacy16]

Runs against the checkout it is executed from. Prints the number of packet identities and the bytes retained for the
receiver's open frame after N sustained-truncation packets, then the closing frame's evidence after the fault clears.
"""
import sys
import tracemalloc
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
from medt_sim.comms.runtime import CommsEngine  # noqa: E402


def retained(fs):
    ids = fs.ids() if hasattr(fs, "ids") else list(fs)
    return len(ids), (len(fs) if hasattr(fs, "ids") else len(ids))


def main():
    profile = sys.argv[1] if len(sys.argv) > 1 else "experimental24"
    e = CommsEngine(join_timeout_s=1.0)
    e.update_config({"profile": profile, "pattern": "fill", "state": 10, "uart": {"truncate_probability": 1.0, "seed": 3}})
    s = e.start()
    tracemalloc.start()
    marks = (100, 1000, 5000)
    sent = 0
    for m in marks:
        while sent < m:
            e.send_once()
            sent += 1
        cur, _ = tracemalloc.get_traced_memory()
        n_ids, total = retained(s.rx_frame_sources)
        print(f"{profile}: packets sent={m:5d} | open-frame identities retained={n_ids:5d} | distinct packets in "
              f"frame={total:5d} | traced python memory={cur / 1024:8.1f} KiB", flush=True)
    s.uart.cfg = s.uart.cfg.model_copy(update={"truncate_probability": 0.0})
    e.send_once()
    e.send_once()
    closing, alone = s.history[-2], s.history[-1]
    ev = closing["receiver_events"][-1]
    print(f"closing frame: result={closing['result']} provenance={closing['frame_provenance']} "
          f"sources retained={len(ev['sources'])} sources_total={ev.get('sources_total')} "
          f"truncated={ev.get('sources_truncated')} | next frame: result={alone['result']} "
          f"provenance={alone['frame_provenance']} sources={alone['receiver_events'][0]['sources']}")
    e.stop()
    e.shutdown()


if __name__ == "__main__":
    main()
