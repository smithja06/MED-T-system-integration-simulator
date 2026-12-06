/** ADR-0017: the launch panel and the frame viewer (fetch mocked; the real backend is covered by e2e/launch.spec.ts). */
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { resetToken } from "./api/client";
import type { FrameDetail, FrameSummary, LaunchStatus } from "./contracts/perf";
import { ConstrainedLaunch } from "./workspaces/ConstrainedLaunch";
import { FrameViewer } from "./workspaces/FrameViewer";

const options = { profiles: ["cm4_budget", "custom"], hardware: [{ id: "example:05_cm5", label: "CM5 2 GB (example)" }],
  media: [], image: "medt-sim:local", sampling_interval_s: 0.25, frame_log_max_s: 600,
  limits: { measure_s: 600, measure_frames: 18000, warmup_s: 60 } };
const idle: LaunchStatus = { enabled: true, disabled_reason: null, run: { state: "idle" }, usage: [], log_tail: [],
  options } as unknown as LaunchStatus;

const N = 4;
const summary: FrameSummary = {
  header: { name: "ui-x", benchmark_mode: "realtime", input: { kind: "synthetic" }, grid: { rows: 2, cols: 2 }, max_s: 600,
    usage_sources: { process: "p", cgroup: "c" } },
  end: { frames: 3, superseded: 1 }, count: N, cpu_window_s: 0.25,
  series: { k: ["f", "s", "f", "f"], fid: [0, 1, 2, 3], src: [0, 1, 2, 3], t: [0, 0.033, 0.066, 0.1], m: [false, true, true, true],
    total_ms: [2, null, 9, 3], cg_cpu: [null, null, 0.5, 0.4], proc_cpu: [null, null, 0.5, 0.4], cg_cpu_w: [null, null, 0.5, 0.45],
    proc_cpu_w: [null, null, 0.5, 0.45], cg_mem_mib: [50, null, 51, 52], rss_mib: [80, null, 81, 81], actionable: [true, null, true, true] },
  samples: [{ t: 0.05, cpu: 0.48, memory_mib: 51.5, throttled_fraction: 0 }],
  alignment: { clock_offset_s: 1, note: "aligned" },
} as unknown as FrameSummary;
const line = (i: number) => ({ k: "f", fid: i, src: i, st: i / 30, m: true, t: summary.series.t[i], fp: 1,
  ms: { total: summary.series.total_ms[i] ?? 0, canny: 1.5, classify: 0.5 }, pid: [0, 1, 2, 3], ed: [0.1, 0.2, 0.3, 0.4],
  mo: [0, 1, 2, 3], cat: [null, "edge_moving", "static", "edge_moving"], s: [0, 6, 2, 6], wire: "AA 01 02", wid: 7 });
const detail = (i: number): FrameDetail => ({ index: i, line: line(i), grid: { rows: 2, cols: 2 }, previous: i ? i - 1 : null,
  next: i < N - 1 ? i + 1 : null, usage: { cg_cpu: 0.4, cg_cpu_w: 0.45, window_s: 0.25, interval_s: 0.034, cg_mem_mib: 52, rss_mib: 81 },
  nearest_sample: { t: 0.05, cpu: 0.48, memory_mib: 51.5, throttled_fraction: 0, index: 0, dt_s: -0.05 } } as unknown as FrameDetail);

let calls: { url: string; init?: RequestInit }[];
let status: LaunchStatus;
beforeEach(() => {
  resetToken();
  calls = [];
  status = idle;
  vi.stubGlobal("URL", Object.assign(URL, { createObjectURL: () => "blob:x", revokeObjectURL: () => undefined }));
  vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
    calls.push({ url, init });
    const json = (b: unknown, st = 200) => ({ ok: st < 400, status: st, statusText: "", json: async () => b,
      headers: new Headers() });
    if (url === "/api/session-token") return json({ token: "t".repeat(32) });
    if (url === "/api/constrained/launch" && init?.method === "POST") {
      status = { ...idle, run: { state: "running", name: "ui-run", phase: "running", elapsed_s: 2,
        workload: { phase: "measuring", frames: 60, measured_frames: 10 }, limits: { valid: true } } } as unknown as LaunchStatus;
      return json(status, 202);
    }
    if (url === "/api/constrained/launch") return json(status);
    const img = url.match(/\/frames\/(\d+)\/image$/);
    if (img) return { ok: true, status: 200, blob: async () => new Blob(["x"]),
      headers: new Headers({ "X-Frame-Verified": "verified", "X-Frame-Note": "rebuilt frame matches" }) };
    const fr = url.match(/\/api\/constrained\/r1\/frames\/(\d+)$/);
    if (fr) return json(detail(Number(fr[1])));
    if (url === "/api/constrained/r1/frames") return json(summary);
    return json({ error: "not_found" }, 404);
  }));
});
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

describe("Launch panel", () => {
  it("explains how to enable launching when the server has it off", async () => {
    status = { ...idle, enabled: false, disabled_reason: "start the simulator with --allow-container-launch" };
    render(<ConstrainedLaunch onFinished={() => undefined} onViewFrames={() => undefined} />);
    expect((await screen.findByTestId("launch-disabled")).textContent).toMatch(/--allow-container-launch/);
    expect(screen.queryByTestId("launch-run")).toBeNull();
  });

  it("sends only the fields of the chosen target and shows the live progress", async () => {
    render(<ConstrainedLaunch onFinished={() => undefined} onViewFrames={() => undefined} />);
    fireEvent.change(await screen.findByTestId("launch-target"), { target: { value: "local" } });
    expect(screen.queryByTestId("launch-preflight")).toBeNull(); // a local run needs no Docker
    fireEvent.change(screen.getByTestId("launch-name"), { target: { value: "ui-run" } });
    fireEvent.click(screen.getByTestId("launch-run"));
    await waitFor(() => expect(screen.getByTestId("launch-frames").textContent).toMatch(/measuring · 60 frames \(10 measured\)/));
    const post = calls.find((c) => c.init?.method === "POST")!;
    const body = JSON.parse(String(post.init!.body));
    expect(body).toMatchObject({ name: "ui-run", target: "local", source: "synthetic" });
    expect(body).not.toHaveProperty("cpus");
    expect(body).not.toHaveProperty("hardware");
    expect(body).not.toHaveProperty("video");
    expect((screen.getByTestId("launch-run") as HTMLButtonElement).disabled).toBe(true);
    expect(screen.getByTestId("launch-cancel")).toBeTruthy();
    expect(screen.getByTestId("launch-progress").textContent).toMatch(/limits verified/);
  });
});

describe("Launch panel: boards", () => {
  const hw = (id: string, module: string, ram: number, cpus: number, mem: number, source = "example", name = "") => ({
    id, source, module, ram_mib: ram, cpus, memory_mib: mem, cv_threads: null, receiver_profile: "experimental24", name,
    board: module === "cm5" ? "Compute Module 5" : "Compute Module 4",
    label: `${module.toUpperCase()} ${ram / 1024} GB${source === "saved" ? ` · ${name}` : ""}` });
  it("groups the boards, shows each one's limits, names the run after the board and says what will run", async () => {
    status = { ...idle, options: { ...options, hardware: [hw("example:03", "cm4", 1024, 4, 768), hw("example:15", "cm5", 16384, 4, 12288),
      hw("saved:mine", "cm4", 2048, 4, 1536, "saved", "A very long saved configuration name for the bench rig")] } } as unknown as LaunchStatus;
    render(<ConstrainedLaunch onFinished={() => undefined} onViewFrames={() => undefined} />);
    const sel = (await screen.findByTestId("launch-hardware")) as HTMLSelectElement;
    expect([...sel.querySelectorAll("optgroup")].map((g) => g.label)).toEqual(["Compute Module 4", "Compute Module 5", "Your saved configurations"]);
    expect(sel.value).toBe("example:03"); // the first board is preselected
    expect([...sel.options].map((o) => o.text)).toEqual(["CM4 1 GB · 4 CPU, 768 MiB", "CM5 16 GB · 4 CPU, 12 GiB",
      "CM4 2 GB · A very long saved configuration… · 4 CPU, 1536 MiB"]); // long saved names are shortened
    await waitFor(() => expect((screen.getByTestId("launch-name") as HTMLInputElement).value).toBe("cm4-1-gb"));
    fireEvent.change(sel, { target: { value: "example:15" } });
    await waitFor(() => expect((screen.getByTestId("launch-name") as HTMLInputElement).value).toBe("cm5-16-gb"));
    expect(screen.getByTestId("launch-summary").textContent).toMatch(
      /Compute Module 5 16 GB \(budget: 75 % of its RAM\) in a Docker container limited to 4 CPUs and 12 GiB/);
    fireEvent.change(screen.getByTestId("launch-name"), { target: { value: "my-run" } }); // a typed name is kept
    fireEvent.change(sel, { target: { value: "example:03" } });
    expect((screen.getByTestId("launch-name") as HTMLInputElement).value).toBe("my-run");
    fireEvent.change(screen.getByTestId("launch-target"), { target: { value: "local" } });
    expect(screen.getByTestId("launch-summary").textContent).toMatch(/directly on this computer, with no limits/);
  });
});

describe("Launch panel: a server older than the page", () => {
  it("still lists every board (no source, no limits) and says to restart the server", async () => {
    const old = [{ id: "saved:Desktop_default", label: "Desktop default (saved)", module: "cm4", ram_mib: 2048 },
      { id: "example:03_cm4_1gb_constrained", label: "CM4 1 GB - Docker-constrained (example)", module: "cm4", ram_mib: 1024 },
      { id: "example:99_mystery", label: "Mystery board (example)", module: "custom", ram_mib: 512 }];
    status = { ...idle, options: { ...options, hardware: old } } as unknown as LaunchStatus;
    render(<ConstrainedLaunch onFinished={() => undefined} onViewFrames={() => undefined} />);
    const sel = (await screen.findByTestId("launch-hardware")) as HTMLSelectElement;
    expect([...sel.options].map((o) => o.value).sort()).toEqual(old.map((h) => h.id).sort()); // none dropped
    expect([...sel.options].map((o) => o.text)).not.toContain(expect.stringMatching(/undefined|NaN/));
    expect(screen.getByTestId("launch-old-server").textContent).toMatch(/Restart the server/);
    expect(screen.getByTestId("launch-summary").textContent).not.toMatch(/undefined|NaN|the ,/);
  });
});

describe("Frame viewer", () => {
  it("shows the recorded values, the nearest external sample and a verified image; a missing category is not a crash", async () => {
    render(<FrameViewer runId="r1" onClose={() => undefined} />);
    expect((await screen.findByTestId("fv-count")).textContent).toMatch(/3 frames logged/);
    await waitFor(() => expect(screen.getByTestId("fv-fid").textContent).toMatch(/id 0 · source index 0/));
    await waitFor(() => expect(screen.getByTestId("fv-verified").textContent).toMatch(/✓ verified/));
    const overlay = screen.getByTestId("fv-overlay");
    expect(overlay.querySelectorAll("rect").length).toBe(4);
    expect(overlay.textContent).toMatch(/no category/); // patch 0 has no category on this frame
    expect(screen.getByTestId("fv-sample").textContent).toMatch(/0\.48 cores · 51\.5 MiB · throttled 0\.0 % · sample #0, -50 ms/);
    expect(screen.getByTestId("fv-cpu").textContent).toMatch(/0\.45 cores container \(cgroup\) over the 250 ms ending at this frame/);
    expect(screen.getByTestId("fv-wire").textContent).toBe("AA 01 02");
    fireEvent.click(screen.getByTestId("fv-next"));
    await waitFor(() => expect(screen.getByTestId("fv-status").textContent).toMatch(/completed/));
    expect(screen.getByTestId("fv-position").textContent).toBe("2 / 4");
    fireEvent.click(screen.getByTestId("fv-slowest")); // total_ms 9 at index 2
    await waitFor(() => expect(screen.getByTestId("fv-position").textContent).toBe("3 / 4"));
    expect(within(screen.getByTestId("fv-patches")).getAllByRole("row").length).toBe(5);
  });
});
