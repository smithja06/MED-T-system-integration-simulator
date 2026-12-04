/** Phase 5A Performance Laboratory. Fixtures are real backend responses (scrubbed host identity). */
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { resetToken } from "./api/client";
import type { ExperimentsStatus, PerfLive } from "./contracts/perf";
import { PerformanceWorkspace } from "./workspaces/PerformanceWorkspace";
import liveFx from "./test/fixtures/perf-live.json";
import runningFx from "./test/fixtures/experiments-running.json";
import doneFx from "./test/fixtures/experiments-done.json";
import compareFx from "./test/fixtures/experiments-compare.json";

const live = liveFx as unknown as PerfLive;
const running = runningFx as unknown as ExperimentsStatus;
const done = doneFx as unknown as ExperimentsStatus;

let state: { live: unknown; exps: unknown };
let calls: { url: string; init?: RequestInit }[];

beforeEach(() => {
  resetToken();
  state = { live, exps: done };
  calls = [];
  vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
    calls.push({ url, init });
    const json = (b: unknown, status = 200) => ({ ok: status < 400, status, statusText: "", json: async () => b });
    if (url === "/api/session-token") return json({ token: "t".repeat(32) });
    if (url === "/api/perf/live") return json(state.live);
    if (url === "/api/experiments") return json(state.exps);
    if (url.startsWith("/api/experiments/compare")) return json(compareFx);
    if (url === "/api/experiments/run") return json({ ...running, queued: ["exp-x"] });
    if (url === "/api/experiments/cancel") return json({ cancelled_active: "exp-x", removed_from_queue: [] });
    return json({ error: "not_found" }, 404);
  }));
});
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

describe("Performance laboratory", () => {
  it("shows live cards with rolling/cumulative labels and desktop provenance", async () => {
    render(<PerformanceWorkspace />);
    await waitFor(() => expect(screen.getByTestId("perf-live-state").textContent).toBe("live"));
    const cards = screen.getByTestId("perf-cards");
    expect(within(screen.getByTestId("card-processing")).getByText(/fps/)).toBeTruthy();
    expect(within(cards).getAllByText("rolling").length).toBeGreaterThan(0);
    expect(within(cards).getAllByText("cumulative (session)").length).toBeGreaterThan(0);
    expect(screen.getByText(/not CM4/)).toBeTruthy();
    expect(screen.getByTestId("card-cpu").textContent).toMatch(/% of 1 CPU/);
  });

  it("renders unavailable (never zero) when nothing runs and labels the series historical", async () => {
    state.live = { ...live, live: false, resources: { available: false }, comms: null,
      vision: { ...live.vision, throughput: null } };
    render(<PerformanceWorkspace />);
    await waitFor(() => expect(screen.getByTestId("perf-live-state").textContent).toBe("nothing running"));
    expect(within(screen.getByTestId("card-processing")).getByText("unavailable")).toBeTruthy();
    expect(within(screen.getByTestId("card-cpu")).getByText("unavailable")).toBeTruthy();
    expect(screen.getByText(/Historical: nothing is running/)).toBeTruthy();
  });

  it("stage table: real stages with statistics; disabled stages are unavailable", async () => {
    render(<PerformanceWorkspace />);
    const t = await screen.findByTestId("perf-stages");
    const canny = within(t).getByText("Canny").closest("tr")!;
    expect(canny.className).not.toContain("dim");
    const comp = within(t).getByText("motion compensation").closest("tr")!;
    expect(comp.className).toContain("dim");
    expect(within(comp).getByText("unavailable")).toBeTruthy();
    expect(screen.getByTestId("spark-processing_fps")).toBeTruthy();
  });

  it("starts a single run and a one-field sequential sweep through the token-protected API", async () => {
    render(<PerformanceWorkspace />);
    await screen.findByTestId("exp-form");
    fireEvent.click(screen.getByTestId("exp-run"));
    await waitFor(() => expect(calls.some((c) => c.url === "/api/experiments/run")).toBe(true));
    let post = calls.find((c) => c.url === "/api/experiments/run")!;
    expect((post.init!.headers as Record<string, string>)["X-MEDT-Token"]).toHaveLength(32);
    expect(JSON.parse(post.init!.body as string).runs).toHaveLength(1);
    calls.length = 0;
    fireEvent.change(screen.getByTestId("exp-sweep-field"), { target: { value: "process_width" } });
    fireEvent.change(screen.getByTestId("exp-sweep-values"), { target: { value: "160, 320, 640" } });
    expect(screen.getByTestId("exp-run").textContent).toBe("Queue 3 runs");
    fireEvent.click(screen.getByTestId("exp-run"));
    await waitFor(() => expect(calls.some((c) => c.url === "/api/experiments/run")).toBe(true));
    post = calls.find((c) => c.url === "/api/experiments/run")!;
    const runs = JSON.parse(post.init!.body as string).runs;
    expect(runs.map((r: { process_width: number }) => r.process_width)).toEqual([160, 320, 640]);
  });

  it("shows progress for a running experiment and cancels it", async () => {
    state.exps = running;
    render(<PerformanceWorkspace />);
    await waitFor(() => expect(screen.getByTestId("exp-phase").textContent).toContain("measuring"));
    fireEvent.click(screen.getByTestId("exp-cancel"));
    await waitFor(() => expect(calls.some((c) => c.url === "/api/experiments/cancel" && c.init?.method === "POST")).toBe(true));
  });

  it("history: compare two completed experiments and export links", async () => {
    render(<PerformanceWorkspace />);
    const hist = await screen.findByTestId("exp-history");
    expect(within(hist).getAllByTestId("exp-status").map((e) => e.textContent)).toEqual(["completed", "completed"]);
    const boxes = within(hist).getAllByRole("checkbox");
    await act(async () => { boxes.forEach((b) => fireEvent.click(b)); });
    fireEvent.click(screen.getByTestId("exp-compare-btn"));
    const cmp = await screen.findByTestId("exp-compare");
    expect(within(cmp).getByRole("columnheader", { name: /w160 \(baseline\)/ })).toBeTruthy();
    expect(within(cmp).getByText(/process_width: 160 vs 320/)).toBeTruthy();
    expect(within(cmp).getByText(/not a better tactile mapping/)).toBeTruthy();
    const links = within(screen.getByTestId("exp-export")).getAllByRole("link");
    expect(links.map((a) => a.getAttribute("href"))).toEqual(
      ["summary", "stages", "samples", "timeline"].map((t) => expect.stringContaining(`table=${t}`)));
  });
  it("5A.1: comparison order follows backend chronology, not ids (same-second runs)", async () => {
    // newest first, as the backend sends it; the random suffixes sort the OTHER way
    const [newer, older] = done.history;
    state.exps = { ...done, history: [
      { ...newer, id: "exp-20261204-154603-000000", started_utc: "2026-12-04T15:46:03+00:00", order_key: [2, 2, 0] },
      { ...older, id: "exp-20261204-154603-ffffff", started_utc: "2026-12-04T15:46:03+00:00", order_key: [1, 1, 0] }] };
    render(<PerformanceWorkspace />);
    const hist = await screen.findByTestId("exp-history");
    const boxes = within(hist).getAllByRole("checkbox");
    await act(async () => { boxes.forEach((b) => fireEvent.click(b)); });
    fireEvent.click(screen.getByTestId("exp-compare-btn"));
    await screen.findByTestId("exp-compare");
    const url = calls.map((c) => c.url).find((u) => u.startsWith("/api/experiments/compare"))!;
    expect(decodeURIComponent(url)).toContain("ids=exp-20261204-154603-ffffff,exp-20261204-154603-000000");
  });

  it("5A.1: rolling statistics of a session that is no longer current are labelled historical", async () => {
    state.live = { ...live, rolling_session: { integrated_session: "old", current: false,
      note: "historical: classification, virtual and motor statistics below belong to a session that is no longer current" } };
    render(<PerformanceWorkspace />);
    const card = await screen.findByTestId("card-virtual");
    expect(within(card).getByText("historical (previous session)")).toBeTruthy();
  });
});
