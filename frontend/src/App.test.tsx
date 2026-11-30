/**
 * Component tests (jsdom). The live message fixture is real backend output captured from the engine
 * (src/test/fixtures/live-message.json), so these tests also check the frontend against the contract.
 */
import { act, render, renderHook, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { Shell } from "./App";
import type { LiveMessage, SimulatorConfig } from "./contracts/generated";
import { useLiveStream, type LiveStream } from "./hooks/useLiveStream";
import fixture from "./test/fixtures/live-message.json";

const live = fixture as unknown as LiveMessage;

function makeConfig(over: Partial<SimulatorConfig> = {}): SimulatorConfig {
  return {
    revision: live.status.config_revision, combined_strategy: "none", hardware_profile: "desktop_host",
    source: { kind: "synthetic", playback: "every_frame",
      synthetic: { scene: "global_translation", width: 160, height: 120, fps: 30, speed_px_per_frame: 2, seed: 1234, frame_count: null },
      video: { file: null, loop: false }, webcam: { device_index: 0, width: 640, height: 480, fps: 30, backend: "auto" } },
    preprocessing: { resize_mode: "preserve_aspect", process_width: 160, process_height: 426, rotation_deg: 0, mirror_horizontal: false },
    grid: { mode: "6x4" }, edge: { canny_low: 60, canny_high: 150 }, flow: { preset: "ultrafast", max_frame_gap_s: 0.5 },
    compensation: { mode: "none", orb_features: 1000, min_good_matches: 8, ransac_threshold_px: 3, min_inlier_ratio: 0.3, max_global_shift_px: 100 },
    processing: { max_fps: 0 }, visualization: { preview_fps: 10, jpeg_quality: 70, flow_vector_spacing_px: 12, send_images: true },
    ...over,
  } as SimulatorConfig;
}

type Handler = (body: any) => { status: number; body: unknown };
let routes: Record<string, Handler>;
let calls: { method: string; url: string; body: any }[];

beforeEach(() => {
  calls = [];
  routes = {
    "GET /api/config": () => ({ status: 200, body: makeConfig() }),
    "GET /api/sources": () => ({ status: 200, body: { synthetic_scenes: ["uniform", "global_translation"], video_files: [], media_dir_configured: true, combined_strategies: ["none"] } }),
    "PATCH /api/config": (b) => ({ status: 200, body: { ...makeConfig(), ...b, revision: live.status.config_revision + 1 } }),
    "POST /api/control/start": () => ({ status: 200, body: { ...live.status, state: "running" } }),
  };
  vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
    const method = init?.method ?? "GET";
    const body = init?.body ? JSON.parse(init.body as string) : undefined;
    calls.push({ method, url, body });
    const h = routes[`${method} ${url}`];
    const r = h ? h(body) : { status: 404, body: { error: "not_found" } };
    return new Response(JSON.stringify(r.body), { status: r.status });
  }));
});
afterEach(() => vi.unstubAllGlobals());

const stream = (over: Partial<LiveStream> = {}): LiveStream =>
  ({ connection: "open", message: live, receivedAt: Date.now(), retryInMs: null, ...over });

describe("Shell", () => {
  it("shows measured telemetry from the live message", async () => {
    render(<Shell live={stream()} />);
    expect(screen.getByTestId("connection")).toHaveTextContent("Live link");
    expect(screen.getByTestId("engine-state")).toHaveTextContent(`Engine: ${live.status.state}`);
    const fps = live.performance.processing_fps;
    expect(screen.getByTestId("processing-fps")).toHaveTextContent(fps == null ? "—" : fps.toFixed(1));
    expect(screen.getByTestId("grid-badge")).toHaveTextContent("6×4 · 24 patches");
    expect(within(screen.getByTestId("patch-table")).getAllByRole("row")).toHaveLength(25);
    await waitFor(() => expect(calls.some((c) => c.url === "/api/config")).toBe(true));
  });

  it("updates when a new telemetry message arrives", () => {
    const { rerender } = render(<Shell live={stream()} />);
    const next = structuredClone(live);
    next.performance.processing_fps = 12.345;
    next.features!.frame_id = 999999;
    rerender(<Shell live={stream({ message: next })} />);
    expect(screen.getByTestId("processing-fps")).toHaveTextContent("12.3");
    expect(screen.getByTestId("patch-inspector")).toHaveTextContent("frame #999999");
  });

  it("indicates disconnected state and disables Start", () => {
    render(<Shell live={stream({ connection: "closed", retryInMs: 2000 })} />);
    expect(screen.getByTestId("connection")).toHaveTextContent("Disconnected · retry 2s");
    expect(screen.getByTestId("ws-banner")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Start" })).toBeDisabled();
  });

  it("selects a patch from the table and shows its raw values", async () => {
    render(<Shell live={stream()} />);
    const p = live.features!.patches[7];
    await userEvent.click(within(screen.getByTestId("patch-table")).getAllByRole("row")[8]);
    expect(screen.getByTestId("inspector-patch-id")).toHaveTextContent("7");
    expect(screen.getByTestId("inspector-edge")).toHaveTextContent(p.edge_density!.toFixed(4));
    const motion = p.motion_raw_px == null ? "unavailable" : p.motion_raw_px.toFixed(3);
    expect(screen.getByTestId("inspector-motion")).toHaveTextContent(motion);
  });

  it("grid switching sends a validated config patch", async () => {
    render(<Shell live={stream()} />);
    await userEvent.click(screen.getByRole("button", { name: "4×4 legacy" }));
    await waitFor(() => expect(calls.find((c) => c.method === "PATCH")?.body).toEqual({ grid: { mode: "4x4" } }));
  });

  it("shows backend validation errors for config changes", async () => {
    routes["PATCH /api/config"] = () => ({ status: 422, body: { error: "invalid_config", detail: [{ loc: ["edge"], msg: "Value error, canny_low must be less than canny_high", type: "value_error" }] } });
    render(<Shell live={stream()} />);
    const low = await screen.findByLabelText("Canny low");
    await userEvent.clear(low);
    await userEvent.type(low, "300");
    await userEvent.click(screen.getByRole("button", { name: "Apply" }));
    expect(await screen.findByTestId("config-error")).toHaveTextContent("canny_low must be less than canny_high");
    expect(screen.getByTestId("edge-error")).toBeInTheDocument();
  });

  it("marks disabled compensation and missing flow as unavailable, not zero", () => {
    const first = structuredClone(live);
    first.features!.flow_interval = null;
    first.features!.flow_reset_reason = "no_previous_frame";
    first.features!.patches.forEach((p) => { p.motion_raw_px = null; p.motion_valid = false; });
    render(<Shell live={stream({ message: first })} />);
    expect(screen.getByTestId("unavailable-flow_comp")).toHaveTextContent("Motion compensation disabled");
    expect(screen.getByTestId("unavailable-flow_raw")).toHaveTextContent("No flow: no_previous_frame");
    expect(within(screen.getByTestId("patch-table")).getAllByText("—").length).toBeGreaterThanOrEqual(24);
  });

  it("labels the CM4 profile as not providing CM4 performance", () => {
    const m = structuredClone(live);
    m.performance.hardware_profile = "cm4_1gb";
    m.performance.hardware_profile_note = "CM4 profile selected for labelling only ... not CM4 performance.";
    render(<Shell live={stream({ message: m })} />);
    expect(screen.getByTestId("profile-note")).toHaveTextContent("not CM4 performance");
  });

  it("reports an unreachable backend", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => { throw new TypeError("Failed to fetch"); }));
    render(<Shell live={stream({ connection: "closed", message: null })} />);
    expect(await screen.findByTestId("load-error")).toHaveTextContent("Backend is not reachable");
  });
});

describe("useLiveStream", () => {
  it("tracks open, message and close with reconnect backoff", async () => {
    vi.useFakeTimers();
    const sockets: any[] = [];
    const factory = (url: string) => {
      const ws: any = { url, close: vi.fn() };
      sockets.push(ws);
      return ws as WebSocket;
    };
    const { result } = renderHook(() => useLiveStream("ws://x/ws/live", factory));
    expect(result.current.connection).toBe("connecting");
    act(() => sockets[0].onopen());
    expect(result.current.connection).toBe("open");
    act(() => sockets[0].onmessage({ data: JSON.stringify(live) }));
    expect(result.current.message?.features?.frame_id).toBe(live.features!.frame_id);
    act(() => sockets[0].onclose());
    expect(result.current.connection).toBe("closed");
    expect(result.current.retryInMs).toBe(500);
    act(() => { vi.advanceTimersByTime(600); });
    expect(sockets).toHaveLength(2);
    vi.useRealTimers();
  });
});
