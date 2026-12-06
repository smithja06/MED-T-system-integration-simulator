/** Phase 5B: constrained runs in the Performance Laboratory (read / compare / import; no launch control). */
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { resetToken } from "./api/client";
import type { ConstrainedRow } from "./contracts/perf";
import { ConstrainedRuns } from "./workspaces/ConstrainedRuns";

const base: ConstrainedRow = {
  id: "r-emb", name: "embedded cm4_budget", status: "completed", reason: null, imported: false, created_wall: 1,
  workload: "embedded_workload", workload_label: "Isolated embedded workload (CM4-intended boundary)", execution: "container",
  profile: "cm4_budget", profile_label: "CM4 application budget", cpuset: null,
  requested_cpus: 4, requested_memory_mib: 768, docker_limits_known: true, docker_cpus: 4, docker_memory_mib: 768,
  kernel_limits_known: true, kernel_cpus: 4, kernel_memory_mib: 768, verification_state: "verified",
  verification_source: "controller_start", valid_constrained_trial: true, workload_status: "completed",
  limits_verified: true, architecture: "amd64", emulated: false, platform: "Docker Desktop", software_commit: "abc1234",
  image_id: "sha256:0123456789ab", flags: ["cpu_throttled"], cpu_equivalents: 1.7, cpu_fraction_of_quota: 0.425,
  throttled_fraction: 0.02, throttled_time_s: 0.1, memory_current_max_mib: 49.6, anon_max_mib: 42.5,
  memory_peak_mib_kernel: 49.6, window_alignment: "workload MEDT_PHASE markers", window_samples: 12,
  benchmark_mode: "throughput", instrumentation: "full", receiver_profile: "experimental24", process_width: 320,
  compensation: "none", cv_threads: null, opencv_threads: 24, input: "synthetic global_translation 640x480@30 seed 1234",
  fps: 154.4, processing_only_fps: 160.1, latency_p50_ms: 6.25, latency_p95_ms: 7.9,
};
const sim: ConstrainedRow = { ...base, id: "r-sim", name: "simulator severe", workload: "complete_simulator",
  workload_label: "Complete simulator container", profile: "severe", requested_cpus: 1, requested_memory_mib: 256,
  kernel_limits_known: false, kernel_cpus: null, kernel_memory_mib: null, verification_state: "unavailable",
  limits_verified: false, valid_constrained_trial: false, workload_status: null, status: "oom_killed", reason: "workload OOM-killed", benchmark_mode: "realtime", flags: ["oom_kill"] };

// requested 1 CPU / 256 MiB but Docker and the kernel applied 2 CPU / 512 MiB (detected through the workload's own reading)
const mism: ConstrainedRow = { ...base, id: "r-mis", name: "mismatched severe", profile: "severe",
  requested_cpus: 1, requested_memory_mib: 256, docker_cpus: 2, docker_memory_mib: 512, kernel_cpus: 2, kernel_memory_mib: 512,
  verification_state: "mismatch", verification_source: "workload_start", limits_verified: false, valid_constrained_trial: false,
  status: "resource_limits_not_applied", workload_status: "completed", flags: ["limits_mismatch"] };

// 5B.2: memory limit raised to 512 MiB during the run and restored before the end; detected from the sampled limits
const midrun: ConstrainedRow = { ...mism, id: "r-mid", name: "mid-run mismatch", requested_cpus: 1, requested_memory_mib: 256,
  docker_cpus: 1, docker_memory_mib: 512, kernel_cpus: null, kernel_memory_mib: 512, kernel_cpus_observed: false,
  kernel_memory_observed: true, verification_source: "sampled_during_run" };

let calls: { url: string; init?: RequestInit }[];
let deleted: Set<string>;
beforeEach(() => {
  resetToken();
  calls = [];
  deleted = new Set();
  vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
    calls.push({ url, init });
    const json = (b: unknown, status = 200) => ({ ok: status < 400, status, statusText: "", json: async () => b });
    if (url === "/api/session-token") return json({ token: "t".repeat(32) });
    if (url === "/api/constrained") return json({ directory_configured: true,
      runs: [base, sim, mism, midrun].filter((r) => !deleted.has(r.id)) });
    if (init?.method === "DELETE" && url.startsWith("/api/constrained/")) {
      const id = decodeURIComponent(url.slice("/api/constrained/".length));
      if (id === "r-mid") return json({ error: "run_active", detail: "this run is still in progress" }, 409);
      deleted.add(id);
      return json({ deleted: id });
    }
    if (url.startsWith("/api/constrained/compare")) return json({ rows: [base, sim], differences: [
      { field: "workload", label: "workload boundary", values: { "r-emb": "embedded_workload", "r-sim": "complete_simulator" } }],
      warnings: ["Different workload boundaries: not the same work", "no figure here is physical Raspberry Pi CM4 performance."],
      diagnostic_only: ["r-sim"] });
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
    expect(within(d).getByText("Effective (kernel, verified)")).toBeTruthy();
    fireEvent.click(screen.getByLabelText("select simulator severe"));
    expect(screen.getByTestId("cr-csv").getAttribute("href")).toBe("/api/constrained/export.csv?ids=r-emb,r-sim");
    fireEvent.click(screen.getByTestId("cr-compare"));
    await waitFor(() => expect(screen.getByTestId("cr-comparison")).toBeTruthy());
    expect(screen.getByTestId("cr-cmp-diag-r-sim")).toBeTruthy();
    expect(screen.queryByTestId("cr-cmp-diag-r-emb")).toBeNull();
    expect(screen.getByText(/Different workload boundaries/)).toBeTruthy();
    expect(screen.getByText("workload boundary")).toBeTruthy();
    const file = new File([JSON.stringify({ schema: "medt-sim/container-experiment/1", id: "x" })], "r.json", { type: "application/json" });
    fireEvent.change(screen.getByTestId("cr-import"), { target: { files: [file] } });
    await waitFor(() => expect(screen.getByTestId("cr-msg").textContent).toBe("imported r-imp"));
    const post = calls.find((c) => c.url === "/api/constrained/import");
    expect((post?.init?.headers as Record<string, string>)["X-MEDT-Token"]).toBe("t".repeat(32));
    expect(calls.some((c) => c.url.includes("/api/containers"))).toBe(false); // no launch API
  });

  it("never shows requested limits as effective: mismatched and unavailable verification are explicit", async () => {
    render(<ConstrainedRuns />);
    await waitFor(() => expect(screen.getByTestId("cr-table")).toBeTruthy());
    const row = screen.getByTestId("cr-row-r-mis");
    expect(within(row).getByText("MISMATCH")).toBeTruthy();
    expect(within(row).getByText(/requested 1 CPU · 256 MiB limit/)).toBeTruthy();
    fireEvent.click(screen.getByLabelText("select mismatched severe"));
    const lim = screen.getByTestId("cr-limits");
    expect(within(lim).getByText("Requested").nextSibling?.textContent).toBe("1 CPU · 256 MiB limit");
    expect(within(lim).getByText("Docker configured").nextSibling?.textContent).toBe("2 CPU · 512 MiB limit");
    expect(within(lim).getByText("Kernel observed (MISMATCH)").nextSibling?.textContent).toBe("2 CPU · 512 MiB limit");
    expect(within(lim).queryByText(/Effective/)).toBeNull();
    expect(screen.getByTestId("cr-diagnostic")).toBeTruthy();
    expect(screen.getByText(/workload reported completed/)).toBeTruthy();
    fireEvent.click(screen.getByLabelText("select mismatched severe"));
    fireEvent.click(screen.getByLabelText("select simulator severe"));
    const lim2 = screen.getByTestId("cr-limits");
    expect(within(lim2).getByText("Kernel observed").nextSibling?.textContent).toBe("unavailable (no kernel reading)");
    expect(within(screen.getByTestId("cr-row-r-sim")).getByText("NOT verified")).toBeTruthy();
  });

  it("a mismatch sampled during the run shows the sampled ceiling and never an unobserved CPU value as 'no limit'", async () => {
    render(<ConstrainedRuns />);
    await waitFor(() => expect(screen.getByTestId("cr-table")).toBeTruthy());
    expect(within(screen.getByTestId("cr-row-r-mid")).getByText("MISMATCH")).toBeTruthy();
    fireEvent.click(screen.getByLabelText("select mid-run mismatch"));
    const lim = screen.getByTestId("cr-limits");
    expect(within(lim).getByText("Docker configured").nextSibling?.textContent).toBe("1 CPU · 512 MiB limit");
    expect(within(lim).getByText("Kernel observed (MISMATCH)").nextSibling?.textContent).toBe("CPU not observed · 512 MiB limit");
    expect(within(lim).getByText(/limits sampled during the run/)).toBeTruthy();
  });
});

describe("Constrained runs: delete and the scrolling footer", () => {
  const sel = async (name: string) => fireEvent.click(await screen.findByRole("checkbox", { name: `select ${name}` }));
  it("deletes the selected runs after an inline confirmation; Keep cancels; a refused run stays and says why", async () => {
    render(<ConstrainedRuns />);
    expect((await screen.findByTestId("cr-delete")).hasAttribute("disabled")).toBe(true); // nothing selected
    await sel("simulator severe");
    await sel("mid-run mismatch");
    fireEvent.click(screen.getByTestId("cr-delete"));
    expect(screen.getByTestId("cr-confirm").textContent).toMatch(/Delete 2 runs\? Their records and saved frames/);
    fireEvent.click(screen.getByTestId("cr-delete-no"));
    expect(calls.filter((c) => c.init?.method === "DELETE")).toHaveLength(0);
    fireEvent.click(screen.getByTestId("cr-delete"));
    fireEvent.click(screen.getByTestId("cr-delete-yes"));
    await waitFor(() => expect(screen.getByTestId("cr-msg").textContent).toMatch(/Deleted 1 run\. mid-run mismatch: .*in progress/));
    const dels = calls.filter((c) => c.init?.method === "DELETE");
    expect(dels.map((c) => c.url)).toEqual(["/api/constrained/r-sim", "/api/constrained/r-mid"]);
    expect(new Headers(dels[0].init?.headers).get("X-MEDT-Token")).toBe("t".repeat(32));
    await waitFor(() => expect(screen.queryByTestId("cr-row-r-sim")).toBeNull());
    expect(screen.getByTestId("cr-row-r-mid")).toBeTruthy();
    expect((screen.getByRole("checkbox", { name: "select mid-run mismatch" }) as HTMLInputElement).checked).toBe(true);
  });

  it("shows the footer only when the top toolbar has scrolled away and the list is still on screen", async () => {
    const pos = { toolbar: 100, list: 600 }; // bottom edges, px from the top of the window
    const spy = vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockImplementation(function (this: HTMLElement) {
      const b = this.dataset.testid === "cr-toolbar" ? pos.toolbar : this.dataset.testid === "cr-table-scroll" ? pos.list : 0;
      return { top: b - 40, bottom: b, left: 0, right: 0, width: 0, height: 40, x: 0, y: 0, toJSON: () => ({}) } as DOMRect;
    });
    try {
      render(<ConstrainedRuns />);
      await screen.findByTestId("cr-table");
      fireEvent.scroll(window);
      expect(screen.queryByTestId("cr-footer")).toBeNull(); // the toolbar is visible
      pos.toolbar = -20;
      fireEvent.scroll(window);
      expect(await screen.findByTestId("cr-footer")).toBeTruthy();
      await sel("embedded cm4_budget");
      await sel("simulator severe");
      expect(screen.getByTestId("cr-footer-count").textContent).toBe("2 selected");
      fireEvent.click(screen.getByTestId("cr-footer-compare"));
      expect(await screen.findByTestId("cr-comparison")).toBeTruthy();
      expect(screen.getByTestId("cr-footer-csv").getAttribute("href")).toContain("r-emb");
      fireEvent.click(screen.getByTestId("cr-footer-clear"));
      expect(screen.getByTestId("cr-footer-count").textContent).toBe("0 selected");
      pos.list = -5; // scrolled past the whole list
      fireEvent.scroll(window);
      await waitFor(() => expect(screen.queryByTestId("cr-footer")).toBeNull());
    } finally { spy.mockRestore(); }
  });
});
