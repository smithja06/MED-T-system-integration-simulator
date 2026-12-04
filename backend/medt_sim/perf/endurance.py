"""Phase 5B: bounded sustained-truncation endurance experiment (TD-13 follow-up). A deliberately FAULTED workload,
kept separate from the ordinary algorithm benchmarks.

    python -m medt_sim.perf.endurance --profile experimental24 --packets 50000 --out result.json

Phase 1: every frame truncated (delimiter lost) for ``--packets`` packets: the receiver's open frame spans all of them.
Checkpoints record the retained open-frame provenance (identities kept, exact total), process RSS and the
transport/outcome accounting. Phase 2: the fault clears; the next delimiter closes the giant frame (a mixed,
truncated-provenance, non-authoritative verdict) and later frames decode normally. Packets are driven with the comms
runtime's deterministic single-step API (``send_once``), so the run is bounded by the packet count, not by time.
"""
from __future__ import annotations

import argparse
import json
import sys
import time

import psutil

from ..comms.runtime import FRAME_SOURCE_KEEP, CommsEngine
from . import cgroup
from .embedded import environment


def ledger_ok(s) -> dict:
    led, uart = s.ledger, s.uart
    outstanding = [a for a in uart.unacknowledged() if a.seq >= led.accounted]
    checks = {"events_conserved": led.accounted + len(outstanding) == uart.events_issued,
              "bytes_consistent": led.bytes_delivered == led.accounted and uart.bytes_delivered == uart.events_issued,
              "packets_consistent": led.packets_delivered == uart.frames_delivered - sum(1 for a in outstanding if a.last),
              "generated_consistent": s.counts["generated"] == s.packet_seq}
    return {"ok": all(checks.values()), **checks}


def run(profile: str, packets: int, checkpoints: int, recovery: int) -> dict:
    proc = psutil.Process()
    e = CommsEngine(join_timeout_s=2.0, ipc_timeout_s=5.0)
    e.update_config({"profile": profile, "pattern": "fill", "state": 10, "uart": {"truncate_probability": 1.0, "seed": 7}})
    out: dict = {"profile": profile, "packets": packets, "frame_source_keep": FRAME_SOURCE_KEEP, "checkpoints": []}
    s = e.start()
    t0 = time.perf_counter()
    try:
        every = max(1, packets // checkpoints)
        for i in range(1, packets + 1):
            e.send_once()
            if i % every == 0 or i == packets:
                fs = s.rx_frame_sources
                out["checkpoints"].append({"packets_sent": i, "elapsed_s": round(time.perf_counter() - t0, 3),
                                           "open_frame_ids_retained": len(fs.ids()), "open_frame_total": len(fs),
                                           "truncated": fs.truncated, "rss_mb": round(proc.memory_info().rss / 2**20, 2),
                                           "incomplete": s.counts["incomplete"], "accepted": s.counts["accepted"]})
        out["fault_phase"] = {"incomplete": s.counts["incomplete"], "accepted": s.counts["accepted"],
                              "rejected": s.counts["rejected"], "ledger": ledger_ok(s)}
        s.uart.cfg = s.uart.cfg.model_copy(update={"truncate_probability": 0.0})
        for _ in range(recovery):
            e.send_once()
        e.advance_once()
        hist = list(s.history)
        closing = next(r for r in hist if r["packet_seq"] == packets)
        ev = (closing.get("receiver_events") or [{}])[-1]
        after = [r for r in hist if r["packet_seq"] > packets]
        out["recovery"] = {
            "closing_packet": {"result": closing["result"], "frame_provenance": closing.get("frame_provenance"),
                               "frame_sources_retained": len(closing.get("frame_sources") or []),
                               "frame_sources_total": closing.get("frame_sources_total"),
                               "frame_sources_truncated": closing.get("frame_sources_truncated"),
                               "event_mixed": ev.get("mixed"), "event_sources_total": ev.get("sources_total"),
                               "reason": (closing.get("reason") or "")[:200]},
            "after": {"packets": len(after), "accepted": sum(r["result"] in ("accepted", "accepted_not_observed")
                                                             for r in after),
                      "single_provenance": sum(r.get("frame_provenance") == "single" for r in after)},
            "open_frame_after": len(s.rx_frame_sources), "ledger": ledger_ok(s),
            "terminal_outcomes": s.counts["accepted"] + s.counts["rejected"] + s.counts["incomplete"],
            "generated": s.counts["generated"]}
    finally:
        e.stop()
        e.shutdown()
    cps = out["checkpoints"]
    out["bounded"] = all(c["open_frame_ids_retained"] <= 2 * FRAME_SOURCE_KEEP for c in cps)
    out["rss_growth_mb_after_first_checkpoint"] = round(cps[-1]["rss_mb"] - cps[0]["rss_mb"], 2) if cps else None
    rec = out["recovery"]
    out["checks"] = {
        "provenance_bounded": out["bounded"],
        "exact_total_kept": cps[-1]["open_frame_total"] == packets,
        "no_fabricated_decode_during_fault": out["fault_phase"]["accepted"] == 0,
        "closing_frame_mixed_not_authoritative": rec["closing_packet"]["frame_provenance"] == "mixed"
        and rec["closing_packet"]["frame_sources_truncated"] is True,
        "recovered": rec["after"]["accepted"] >= 1 and rec["after"]["single_provenance"] >= 1,
        "one_terminal_outcome_per_packet": rec["terminal_outcomes"] == rec["generated"],
        "ledger": rec["ledger"]["ok"] and out["fault_phase"]["ledger"]["ok"]}
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="medt_sim.perf.endurance")
    ap.add_argument("--profile", choices=["experimental24", "legacy16"], default="experimental24")
    ap.add_argument("--packets", type=int, default=20_000)
    ap.add_argument("--checkpoints", type=int, default=10)
    ap.add_argument("--recovery", type=int, default=5)
    ap.add_argument("--out")
    a = ap.parse_args(argv)
    print("MEDT_PHASE measure_start", file=sys.stderr, flush=True)
    try:
        res = run(a.profile, min(a.packets, 500_000), max(1, min(a.checkpoints, 200)), max(2, min(a.recovery, 100)))
        res["status"] = "completed" if all(res["checks"].values()) else "failed"
        res["reason"] = None if res["status"] == "completed" else "checks failed: " + ", ".join(
            k for k, v in res["checks"].items() if not v)
    except Exception as e:
        res = {"status": "failed", "reason": f"{type(e).__name__}: {e}"[:400]}
    print("MEDT_PHASE measure_end", file=sys.stderr, flush=True)
    res.update(experiment="sustained_truncation_endurance", fault_injected=True, environment=environment(),
               cgroup_end=cgroup.read_own())
    text = json.dumps(res, indent=1, default=str)
    if a.out:
        with open(a.out, "w", encoding="utf-8") as f:
            f.write(text)
    else:
        print(text)
    return 0 if res["status"] == "completed" else 1


if __name__ == "__main__":
    sys.exit(main())
