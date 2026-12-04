/** Phase 5B: constrained runs in the Performance Laboratory (read / compare / import; no launch control). */
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { resetToken } from "./api/client";
import type { ConstrainedRow } from "./contracts/perf";
import { ConstrainedRuns } from "./workspaces/ConstrainedRuns";

const base: ConstrainedRow = {
  id: "r-emb", name: "embedded cm4_budget", status: "completed", reason: null, imported: false, created_wall: 1,
  workload: "embedded_workload", workload_label: "Isolated embedded workload (CM4-intended boundary)", execution: "container",
  profile: "cm4_budget", profile_label: "CM4 application budget", cpus: 4, memory_mib: 768, cpuset: null,
  limits_verified: true, architecture: "amd64", emulated: false, platform: "Docker Desktop", software_commit: "abc1234",
  image_id: "sha256:0123456789ab", flags: ["cpu_throttled"], cpu_equivalents: 1.7, cpu_fraction_of_quota: 0.425,
  throttled_fraction: 0.02, throttled_time_s: 0.1, memory_current_max_mib: 49.6, anon_max_mib: 42.5,
  memory_peak_mib_kernel: 49.6, window_alignment: "workload MEDT_PHASE markers", window_samples: 12,
  benchmark_mode: "throughput", instrumentation: "full", receiver_profile: "experimental24", process_width: 320,
  compensation: "none", cv_threads: null, opencv_threads: 24, input: "synthetic global_translation 640x480@30 seed 1234",
  fps: 154.4, processing_only_fps: 160.1, latency_p50_ms: 6.25, latency_p95_ms: 7.9,
};
const sim: ConstrainedRow = { ...base, id: "r-sim", name: "simulator severe", workload: "complete_simulator",
  workload_label: "Complete simulator container", profile: "severe", cpus: 1, memory_mib: 256, limits_verified: false,
  status: "oom_killed", reason: "workload OOM-killed", benchmark_mode: "realtime", flags: ["oom_kill"] };

let calls: { url: string; init?: RequestInit }[];
beforeEach(() => {
  resetToken();
  calls = [];
  vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
    calls.push({ url, init });
    const json = (b: unknown, status = 200) => ({ ok: status < 400, status, statusText: "", json: async () => b });
    if (url === "/api/session-token") return json({ token: "t".repeat(32) });
    if (url === "/api/constrained") return json({ directory_configured: true, runs: [base, sim] });
    if (url.startsWith("/api/constrained/compare")) return json({ rows: [base, sim], differences: [
      { field: "workload", label: "workload boundary", values: { "r-emb": "embedded_workload", "r-sim": "complete_simulator" } }],
      warnings: ["Different workload boundaries: not the same work", "no figure here is physical Raspberry Pi CM4 performance."] });
    if (url === "/api/constrained/import") return json({ imported: "r-imp" });
    return json({ error: "not_found" }, 404);
  }));
});
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

describe("Constrained runs", () => {
  it("lists runs with boundary, profile, verification and resource figures; unverified limits are explicit", async () => {
    render(<ConstrainedRuns />);
    await waitFor(() => expect(screen.getByTestId("cr-table")).toBeTruthy());
    const emb = screen.getByTestId("cr-row-r-emb");
    expect(within(emb).getByText("embedded workload")).toBeTruthy();
    expect(within(emb).getByText("verified")).toBeTruthy();
    expect(within(emb).getByText(/1\.70 \(42\.5 %\)/)).toBeTruthy();
    const s = screen.getByTestId("cr-row-r-sim");
    expect(within(s).getByText("NOT verified")).toBeTruthy();
    expect(within(s).getByText("oom_killed")).toBeTruthy();
    expect(screen.getByText(/never CM4 performance/)).toBeTruthy();
  });

  it("shows details for a selected run, compares two with warnings, exports CSV and imports a record", async () => {
    render(<ConstrainedRuns />);
    await waitFor(() => expect(screen.getByTestId("cr-table")).toBeTruthy());
    fireEvent.click(screen.getByLabelText("select embedded cm4_budget"));
    const d = screen.getByTestId("cr-details");
    expect(within(d).getByText("Linux container")).toBeTruthy();
    expect(within(d).getByText(/768 MiB \(swap disabled\)/)).toBeTruthy();
    fireEvent.click(screen.getByLabelText("select simulator severe"));
    expect(screen.getByTestId("cr-csv").getAttribute("href")).toBe("/api/constrained/export.csv?ids=r-emb,r-sim");
    fireEvent.click(screen.getByTestId("cr-compare"));
    await waitFor(() => expect(screen.getByTestId("cr-comparison")).toBeTruthy());
    expect(screen.getByText(/Different workload boundaries/)).toBeTruthy();
    expect(screen.getByText("workload boundary")).toBeTruthy();
    const file = new File([JSON.stringify({ schema: "medt-sim/container-experiment/1", id: "x" })], "r.json", { type: "application/json" });
    fireEvent.change(screen.getByTestId("cr-import"), { target: { files: [file] } });
    await waitFor(() => expect(screen.getByTestId("cr-msg").textContent).toBe("imported r-imp"));
    const post = calls.find((c) => c.url === "/api/constrained/import");
    expect((post?.init?.headers as Record<string, string>)["X-MEDT-Token"]).toBe("t".repeat(32));
    expect(calls.some((c) => c.url.includes("/api/containers"))).toBe(false); // no launch API
  });
});
