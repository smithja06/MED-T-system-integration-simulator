/**
 * Component tests (jsdom). The live message fixture is real backend output captured from the engine
 * (src/test/fixtures/live-message.json), so these tests also check the frontend against the contract.
 */
import { act, render, renderHook, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { resetToken } from "./api/client";
import { Shell } from "./App";
import type { LiveMessage, SimulatorConfig } from "./contracts/generated";
import { useLiveStream, type LiveStream } from "./hooks/useLiveStream";
import { frameKey, usePresentation, type ImageDecoder } from "./hooks/usePresentation";
import { displayVector, patchAtPoint } from "./visualization/draw";
import fixture from "./test/fixtures/live-message.json";

const live = fixture as unknown as LiveMessage;
const TOKEN = "tkn";

function makeConfig(over: Partial<SimulatorConfig> = {}): SimulatorConfig {
  return {
    revision: live.status.requested_config_revision, combined_strategy: "none", hardware_profile: "desktop_host",
    source: { kind: "synthetic", playback: "every_frame",
      synthetic: { scene: "global_translation", width: 160, height: 120, fps: 30, speed_px_per_frame: 2, seed: 1234, frame_count: null },
      video: { file: null, loop: false }, webcam: { device_index: 0, width: 640, height: 480, fps: 30, backend: "auto" } },
    preprocessing: { resize_mode: "preserve_aspect", process_width: 160, process_height: 426, rotation_deg: 0 },
    grid: { mode: "6x4" }, edge: { canny_low: 60, canny_high: 150 }, flow: { preset: "ultrafast", max_frame_gap_s: 0.5 },
    compensation: { mode: "none", orb_features: 1000, min_good_matches: 8, ransac_threshold_px: 3, min_inlier_ratio: 0.3, max_global_shift_px: 100 },
    processing: { max_fps: 0 }, visualization: { preview_fps: 10, jpeg_quality: 70, flow_vector_spacing_px: 12, send_images: true, mirror_display: false },
    ...over,
  } as SimulatorConfig;
}

type Handler = (body: any, headers: Record<string, string>) => { status: number; body: unknown };
let routes: Record<string, Handler>;
let calls: { method: string; url: string; body: any; headers: Record<string, string> }[];

beforeEach(() => {
  resetToken();
  calls = [];
  routes = {
    "GET /api/session-token": () => ({ status: 200, body: { token: TOKEN } }),
    "GET /api/config": () => ({ status: 200, body: makeConfig() }),
    "GET /api/sources": () => ({ status: 200, body: { synthetic_scenes: ["uniform", "global_translation"], video_files: [], media_dir_configured: true, combined_strategies: ["none"] } }),
    "PATCH /api/config": (b, h) => h["X-MEDT-Token"] === TOKEN
      ? { status: 200, body: { ...makeConfig(), ...b, revision: live.status.requested_config_revision + 1 } }
      : { status: 403, body: { error: "missing_or_invalid_token" } },
    "POST /api/control/start": () => ({ status: 200, body: { ...live.status, state: "running" } }),
  };
  vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
    const method = init?.method ?? "GET";
    const body = init?.body ? JSON.parse(init.body as string) : undefined;
    const headers = (init?.headers ?? {}) as Record<string, string>;
    calls.push({ method, url, body, headers });
    const h = routes[`${method} ${url}`];
    const r = h ? h(body, headers) : { status: 404, body: { error: "not_found" } };
    return new Response(JSON.stringify(r.body), { status: r.status });
  }));
});
afterEach(() => vi.unstubAllGlobals());

const stream = (over: Partial<LiveStream> = {}): LiveStream =>
  ({ connection: "open", message: live, receivedAt: Date.now(), retryInMs: null, publisherError: null, synced: true, ...over });

const instantDecoder: ImageDecoder = async () => ({}) as CanvasImageSource;

function withFrame(m: LiveMessage, frameId: number, session = m.features!.session_id): LiveMessage {
  const c = structuredClone(m);
  c.features!.frame_id = frameId;
  c.features!.session_id = session;
  c.status.session_id = session;
  c.performance.session_id = session;
  c.images = { original: `img-${session}-${frameId}`, gray: `g-${frameId}`, edges: `e-${frameId}` };
  return c;
}

describe("Shell", () => {
  it("shows measured telemetry with labelled windows", async () => {
    render(<Shell live={stream()} decoder={instantDecoder} />);
    expect(screen.getByTestId("connection")).toHaveTextContent("Live link");
    const fps = live.performance.throughput?.processing_fps;
    expect(screen.getByTestId("processing-fps")).toHaveTextContent(fps == null ? "—" : fps.toFixed(1));
    expect(screen.getByTestId("throughput-window")).toHaveTextContent("window");
    expect(screen.getByTestId("completed-total")).toHaveTextContent(String(live.performance.accounting!.completed));
    expect(await screen.findByTestId("grid-badge")).toHaveTextContent("6×4 · 24 patches");
    expect(within(screen.getByTestId("patch-table")).getAllByRole("row")).toHaveLength(25);
  });

  it("updates when a new frame is presented", async () => {
    const { rerender } = render(<Shell live={stream()} decoder={instantDecoder} />);
    const next = withFrame(live, 999999);
    next.performance.throughput!.processing_fps = 12.345;
    rerender(<Shell live={stream({ message: next })} decoder={instantDecoder} />);
    expect(screen.getByTestId("processing-fps")).toHaveTextContent("12.3");
    await waitFor(() => expect(screen.getByTestId("patch-inspector")).toHaveTextContent("frame #999999"));
  });

  it("indicates disconnected state and disables Start", () => {
    render(<Shell live={stream({ connection: "closed", retryInMs: 2000 })} decoder={instantDecoder} />);
    expect(screen.getByTestId("connection")).toHaveTextContent("Disconnected · retry 2s");
    expect(screen.getByTestId("ws-banner")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Start" })).toBeDisabled();
  });

  it("surfaces publisher error envelopes separately from connection health", () => {
    render(<Shell live={stream({ publisherError: { type: "error", seq: 9, published_ns: 1, session_id: live.status.session_id, publication_generation: 1, error: "publisher failed (RuntimeError)" } })} decoder={instantDecoder} />);
    expect(screen.getByTestId("connection")).toHaveTextContent("Live link");
    expect(screen.getByTestId("publisher-error")).toHaveTextContent("publisher failed (RuntimeError)");
  });

  it("selects a patch from the table and shows its raw values", async () => {
    render(<Shell live={stream()} decoder={instantDecoder} />);
    const p = live.features!.patches[7];
    await userEvent.click(within(await screen.findByTestId("patch-table")).getAllByRole("row")[8]);
    expect(screen.getByTestId("inspector-patch-id")).toHaveTextContent("7");
    expect(screen.getByTestId("inspector-edge")).toHaveTextContent(p.edge_density!.toFixed(4));
  });

  it("grid switching sends a token-authenticated config patch", async () => {
    render(<Shell live={stream()} decoder={instantDecoder} />);
    await userEvent.click(screen.getByRole("button", { name: "4×4 legacy" }));
    await waitFor(() => {
      const c = calls.find((x) => x.method === "PATCH");
      expect(c?.body).toEqual({ grid: { mode: "4x4" } });
      expect(c?.headers["X-MEDT-Token"]).toBe(TOKEN);
    });
  });

  it("shows backend validation errors for config changes", async () => {
    routes["PATCH /api/config"] = () => ({ status: 422, body: { error: "invalid_config", detail: [{ loc: ["edge"], msg: "Value error, canny_low must be less than canny_high", type: "value_error" }] } });
    render(<Shell live={stream()} decoder={instantDecoder} />);
    const low = await screen.findByLabelText("Canny low");
    await userEvent.clear(low);
    await userEvent.type(low, "300");
    await userEvent.click(screen.getByRole("button", { name: "Apply" }));
    expect(await screen.findByTestId("config-error")).toHaveTextContent("canny_low must be less than canny_high");
  });

  it("marks disabled compensation and missing flow as unavailable, not zero", async () => {
    const first = structuredClone(live);
    first.features!.flow_interval = null;
    first.features!.flow_reset_reason = "resumed_after_pause";
    first.features!.patches.forEach((p) => { p.motion_raw_px = null; p.motion_valid = false; });
    render(<Shell live={stream({ message: first })} decoder={instantDecoder} />);
    expect(await screen.findByTestId("unavailable-flow_comp")).toHaveTextContent("Motion compensation disabled");
    expect(screen.getByTestId("unavailable-flow_raw")).toHaveTextContent("No flow: resumed_after_pause");
    expect(within(screen.getByTestId("patch-table")).getAllByText("—").length).toBeGreaterThanOrEqual(24);
  });

  it("clears the presentation when the session stops (no stale preview)", async () => {
    const { rerender } = render(<Shell live={stream()} decoder={instantDecoder} />);
    await screen.findByTestId("grid-badge");
    await waitFor(() => expect(screen.getByTestId("grid-badge")).toHaveTextContent("24 patches"));
    const stopped = structuredClone(live);
    stopped.features = null;
    stopped.images = {};
    stopped.freshness = "none";
    rerender(<Shell live={stream({ message: stopped })} decoder={instantDecoder} />);
    await waitFor(() => expect(screen.getByTestId("empty-original")).toHaveTextContent("No frame"));
    expect(screen.getByTestId("freshness")).toHaveTextContent("no frame");
  });

  it("a stale live revision does not reload config or wipe unsaved edits", async () => {
    routes["GET /api/config"] = () => ({ status: 200, body: makeConfig({ revision: 50 } as Partial<SimulatorConfig>) });
    const stale = structuredClone(live);
    stale.status.requested_config_revision = 49; // WebSocket status lags behind REST
    render(<Shell live={stream({ message: stale })} decoder={instantDecoder} />);
    const low = await screen.findByLabelText("Canny low");
    await userEvent.clear(low);
    await userEvent.type(low, "42");
    await new Promise((r) => setTimeout(r, 50));
    expect(calls.filter((c) => c.url === "/api/config" && c.method === "GET")).toHaveLength(1);
    expect(screen.getByLabelText("Canny low")).toHaveValue(42);
  });

  it("labels the CM4 profile as not providing CM4 performance", () => {
    const m = structuredClone(live);
    m.performance.hardware_profile = "cm4_1gb";
    m.performance.hardware_profile_note = "CM4 profile selected for labelling only ... not CM4 performance.";
    render(<Shell live={stream({ message: m })} decoder={instantDecoder} />);
    expect(screen.getByTestId("profile-note")).toHaveTextContent("not CM4 performance");
  });

  it("reports an unreachable backend", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => { throw new TypeError("Failed to fetch"); }));
    render(<Shell live={stream({ connection: "closed", message: null })} decoder={instantDecoder} />);
    expect(await screen.findByTestId("load-error")).toHaveTextContent("Backend is not reachable");
  });
});

describe("usePresentation (UI-01)", () => {
  function controllableDecoder() {
    const pending = new Map<string, () => void>();
    const decoder: ImageDecoder = (b64) => new Promise((resolve) => pending.set(b64, () => resolve({ id: b64 } as unknown as CanvasImageSource)));
    return { decoder, release: (b64: string) => act(async () => { pending.get(b64)?.(); await Promise.resolve(); }) };
  }

  async function settle() {
    await act(async () => { await new Promise((r) => setTimeout(r, 0)); });
  }

  it("keeps the previous coherent frame while the newest frame is still decoding", async () => {
    const { decoder, release } = controllableDecoder();
    const m1 = withFrame(live, 101);
    const m2 = withFrame(live, 102);
    const { result, rerender } = renderHook(({ m }) => usePresentation(m, decoder), { initialProps: { m: m1 } });
    for (const k of ["img", "g", "e"]) await release(k === "img" ? `img-${m1.features!.session_id}-101` : `${k}-101`);
    await settle();
    expect(result.current.presented?.message.features?.frame_id).toBe(101);
    rerender({ m: m2 });
    await settle();
    expect(result.current.pending).toBe(true);
    expect(result.current.presented?.key).toBe(frameKey(m1)); // old pixels + old features together
    expect((result.current.presented?.images.original as any).id).toContain("-101");
  });

  it("ignores an older frame whose decode finishes after a newer one (out of order)", async () => {
    const { decoder, release } = controllableDecoder();
    const sid = live.features!.session_id;
    const m1 = withFrame(live, 1);
    const m2 = withFrame(live, 2);
    const { result, rerender } = renderHook(({ m }) => usePresentation(m, decoder), { initialProps: { m: m1 } });
    rerender({ m: m2 });
    for (const k of [`img-${sid}-2`, "g-2", "e-2"]) await release(k);
    await settle();
    expect(result.current.presented?.message.features?.frame_id).toBe(2);
    for (const k of [`img-${sid}-1`, "g-1", "e-1"]) await release(k); // late completion of frame 1
    await settle();
    expect(result.current.presented?.message.features?.frame_id).toBe(2);
    expect((result.current.presented?.images.original as any).id).toBe(`img-${sid}-2`);
  });

  it("treats a reused frame id in a new session as a new frame", async () => {
    const { result, rerender } = renderHook(({ m }) => usePresentation(m, instantDecoder), { initialProps: { m: withFrame(live, 0, "sessionA") } });
    await settle();
    expect(result.current.presented?.key.startsWith("sessionA:0:")).toBe(true);
    rerender({ m: withFrame(live, 0, "sessionB") });
    await settle();
    expect(result.current.presented?.key.startsWith("sessionB:0:")).toBe(true);
  });

  it("clears on a message without features, and a late decode cannot resurrect it", async () => {
    const { decoder, release } = controllableDecoder();
    const sid = live.features!.session_id;
    const m1 = withFrame(live, 5);
    const stopped = structuredClone(live);
    stopped.features = null;
    const { result, rerender } = renderHook(({ m }) => usePresentation(m, decoder), { initialProps: { m: m1 as LiveMessage } });
    rerender({ m: stopped });
    for (const k of [`img-${sid}-5`, "g-5", "e-5"]) await release(k);
    await settle();
    expect(result.current.presented).toBeNull();
  });
});

describe("Phase 2.2: publication identity and status-only freshness", () => {
  it("applies a status-only freshness change for the same frame without re-decoding (UI-01 remainder)", async () => {
    let decodes = 0;
    const counting: ImageDecoder = async () => { decodes++; return ({}) as CanvasImageSource; };
    const m1 = withFrame(live, 7);
    m1.freshness = "live";
    const { result, rerender } = renderHook(({ m }) => usePresentation(m, counting), { initialProps: { m: m1 } });
    await act(async () => { await new Promise((r) => setTimeout(r, 0)); });
    expect(result.current.presented?.message.freshness).toBe("live");
    const n = decodes;
    const ended = structuredClone(m1);
    ended.freshness = "historical";
    ended.status.state = "ended";
    rerender({ m: ended });
    await act(async () => { await new Promise((r) => setTimeout(r, 0)); });
    expect(result.current.presented?.message.freshness).toBe("historical");
    expect(result.current.presented?.message.status.state).toBe("ended");
    expect(decodes).toBe(n); // no re-decode for unchanged pixels
  });

  it("drops obsolete (lower seq) and cross-session messages", () => {
    const sockets: any[] = [];
    const factory = (url: string) => { const ws: any = { url, close: vi.fn() }; sockets.push(ws); return ws as WebSocket; };
    const { result } = renderHook(() => useLiveStream("ws://x/ws/live", factory));
    act(() => sockets[0].onopen());
    const m10 = structuredClone(live); m10.seq = 10;
    const m9 = withFrame(live, 999); m9.seq = 9;
    act(() => sockets[0].onmessage({ data: JSON.stringify(m10) }));
    act(() => sockets[0].onmessage({ data: JSON.stringify(m9) })); // delayed obsolete message
    expect(result.current.message?.seq).toBe(10);
    const mixed = withFrame(live, 5, "other-session"); mixed.seq = 11; mixed.status.session_id = "current-session";
    act(() => sockets[0].onmessage({ data: JSON.stringify(mixed) }));
    expect(result.current.message?.seq).toBe(10);
    const restarted = structuredClone(live); restarted.seq = 1; restarted.status.epoch_wall_time = live.status.epoch_wall_time + 100;
    act(() => sockets[0].onmessage({ data: JSON.stringify(restarted) })); // backend restart: new epoch accepted
    expect(result.current.message?.seq).toBe(1);
  });
});

describe("Phase 2.3: obsolete error envelopes and EOF during initial decode", () => {
  function socketHarness() {
    const sockets: any[] = [];
    const factory = (url: string) => { const ws: any = { url, close: vi.fn() }; sockets.push(ws); return ws as WebSocket; };
    const send = (m: unknown) => act(() => sockets[0].onmessage({ data: JSON.stringify(m) }));
    return { sockets, factory, send };
  }

  it("drops an obsolete error envelope that arrives after the Stop status (Test F, hook level)", () => {
    const { sockets, factory, send } = socketHarness();
    const { result } = renderHook(() => useLiveStream("ws://x/ws/live", factory));
    act(() => sockets[0].onopen());
    const liveFrame = { ...structuredClone(live), seq: 20 };
    send(liveFrame);
    const stopped = structuredClone(live);
    stopped.seq = 21; stopped.features = null; stopped.images = {}; stopped.freshness = "none";
    stopped.status.state = "idle"; stopped.status.session_id = null;
    send(stopped);
    // obsolete error from the stopped session: older seq, or other session -> ignored
    send({ type: "error", seq: 19, published_ns: 1, session_id: live.status.session_id, publication_generation: 1, error: "late" });
    send({ type: "error", seq: 22, published_ns: 1, session_id: live.status.session_id, publication_generation: 1, error: "late" });
    expect(result.current.publisherError).toBeNull();
    expect(result.current.message?.features).toBeNull();
    // a genuine current-session error (matches current status session) is shown
    send({ type: "error", seq: 23, published_ns: 1, session_id: null, publication_generation: 2, error: "current" });
    expect(result.current.publisherError?.error).toBe("current");
  });

  it("labels a frozen preview as stale while a current-session publisher error persists", async () => {
    render(<Shell live={stream({ publisherError: { type: "error", seq: live.seq + 1, published_ns: 1, session_id: live.status.session_id, publication_generation: 1, error: "publisher failed (X)" } })} decoder={instantDecoder} />);
    await waitFor(() => expect(screen.getByTestId("freshness")).toHaveTextContent("stale (publisher error)"));
  });

  it("EOF arriving while the frame's first JPEG is still decoding is not presented as live (secondary A)", async () => {
    const pending: ((v: CanvasImageSource) => void)[] = [];
    const slow: ImageDecoder = () => new Promise((r) => { pending.push(r); });
    const release = () => pending.splice(0).forEach((r) => r({} as CanvasImageSource));
    const m = withFrame(live, 40);
    m.freshness = "live";
    const { result, rerender } = renderHook(({ x }) => usePresentation(x, slow), { initialProps: { x: m } });
    const ended = structuredClone(m);
    ended.freshness = "historical";
    ended.status.state = "ended";
    rerender({ x: ended }); // same frame identity, status-only update while decoding
    expect(result.current.presented).toBeNull(); // still decoding the frame's first images
    await act(async () => { release(); await new Promise((r) => setTimeout(r, 0)); });
    await waitFor(() => expect(result.current.presented?.message.features?.frame_id).toBe(40));
    expect(result.current.presented?.message.freshness).toBe("historical");
    expect(result.current.presented?.message.status.state).toBe("ended");
  });
});

describe("Phase 2.4: reconnect synchronisation (PUB-01 reconnect)", () => {
  function harness() {
    const sockets: any[] = [];
    const factory = (url: string) => { const ws: any = { url, close: vi.fn() }; sockets.push(ws); return ws as WebSocket; };
    const send = (i: number, m: unknown) => act(() => sockets[i].onmessage({ data: JSON.stringify(m) }));
    return { sockets, factory, send };
  }
  const errB = (seq: number, msg = "publisher failed (RuntimeError)") =>
    ({ type: "error", seq, published_ns: 1, session_id: "sessionB", publication_generation: 7, error: msg });

  async function reconnect(sockets: any[]) {
    act(() => sockets[sockets.length - 1].onclose());
    await act(async () => { vi.advanceTimersByTime(6000); });
    act(() => sockets[sockets.length - 1].onopen());
  }

  it("session B's first message is a genuine error after reconnect: visible, A's preview dropped, then recovery", async () => {
    vi.useFakeTimers();
    const { sockets, factory, send } = harness();
    const { result } = renderHook(() => useLiveStream("ws://x/ws/live", factory));
    act(() => sockets[0].onopen());
    const a = withFrame(live, 50, "sessionA"); a.seq = 100;
    send(0, a);
    expect(result.current.synced).toBe(true);
    act(() => sockets[0].onclose());
    expect(result.current.synced).toBe(false); // disconnect invalidates freshness immediately
    await act(async () => { vi.advanceTimersByTime(6000); });
    act(() => sockets[1].onopen());
    expect(result.current.synced).toBe(false); // connected, not yet synchronised
    send(1, errB(5)); // seq lower than A's: the server may have restarted, or simply a new authority
    expect(result.current.publisherError?.session_id).toBe("sessionB"); // genuine error is visible
    expect(result.current.message).toBeNull(); // session A preview cannot remain
    send(1, errB(6));
    send(1, errB(7));
    expect(result.current.publisherError?.seq).toBe(7);
    expect(result.current.message).toBeNull();
    expect(result.current.synced).toBe(false);
    const b = withFrame(live, 0, "sessionB"); b.seq = 8;
    send(1, b);
    expect(result.current.synced).toBe(true);
    expect(result.current.publisherError).toBeNull();
    expect(result.current.message?.features?.session_id).toBe("sessionB");
    vi.useRealTimers();
  });

  it("reconnect to the same session, then a valid status-only message", async () => {
    vi.useFakeTimers();
    const { sockets, factory, send } = harness();
    const { result } = renderHook(() => useLiveStream("ws://x/ws/live", factory));
    act(() => sockets[0].onopen());
    const a = withFrame(live, 10, "sessionA"); a.seq = 40;
    send(0, a);
    await reconnect(sockets);
    const a2 = withFrame(live, 11, "sessionA"); a2.seq = 41;
    send(1, a2);
    expect(result.current.synced).toBe(true);
    expect(result.current.message?.features?.frame_id).toBe(11);
    const statusOnly = structuredClone(a2); statusOnly.seq = 42; statusOnly.features = null; statusOnly.images = {};
    statusOnly.freshness = "none"; statusOnly.status.state = "idle";
    send(1, statusOnly);
    expect(result.current.message?.features).toBeNull();
    vi.useRealTimers();
  });

  it("reconnect with no messages yet keeps the old preview stale, never live", async () => {
    vi.useFakeTimers();
    const { sockets, factory, send } = harness();
    const { result } = renderHook(() => useLiveStream("ws://x/ws/live", factory));
    act(() => sockets[0].onopen());
    send(0, withFrame(live, 3, "sessionA"));
    await reconnect(sockets);
    expect(result.current.connection).toBe("open");
    expect(result.current.synced).toBe(false);
    vi.useRealTimers();
  });

  it("callbacks from a superseded socket cannot modify state", async () => {
    vi.useFakeTimers();
    const { sockets, factory, send } = harness();
    const { result } = renderHook(() => useLiveStream("ws://x/ws/live", factory));
    act(() => sockets[0].onopen());
    await reconnect(sockets);
    const ghost = withFrame(live, 99, "sessionOld"); ghost.seq = 10_000;
    send(0, ghost); // late message on the OLD socket
    act(() => sockets[0].onclose()); // late close on the OLD socket
    expect(result.current.message?.features?.session_id).not.toBe("sessionOld");
    expect(result.current.connection).toBe("open");
    expect(sockets).toHaveLength(2); // the ghost close did not schedule another reconnect
    vi.useRealTimers();
  });

  it("a server restart (new epoch, lower seq) on the same connection is accepted", () => {
    const { sockets, factory, send } = harness();
    const { result } = renderHook(() => useLiveStream("ws://x/ws/live", factory));
    act(() => sockets[0].onopen());
    const a = withFrame(live, 1, "sessionA"); a.seq = 500;
    send(0, a);
    const r = withFrame(live, 0, "sessionR"); r.seq = 2; r.status.epoch_wall_time = live.status.epoch_wall_time + 50;
    send(0, r);
    expect(result.current.message?.features?.session_id).toBe("sessionR");
  });

  it("the shell labels an unsynchronised preview stale, and clears it when session B's error arrives", async () => {
    const { rerender } = render(<Shell live={stream({ synced: false, connection: "open" })} decoder={instantDecoder} />);
    await waitFor(() => expect(screen.getByTestId("freshness")).toHaveTextContent("stale (awaiting live link)"));
    rerender(<Shell live={stream({ synced: false, message: null, publisherError: errB(9) as any })} decoder={instantDecoder} />);
    await waitFor(() => expect(screen.getByTestId("empty-original")).toHaveTextContent("No frame"));
    expect(screen.getByTestId("publisher-error")).toHaveTextContent("publisher failed");
  });

  it("a delayed decode from before the disconnect cannot present session A after session B's error", async () => {
    const pending: ((v: CanvasImageSource) => void)[] = [];
    const slow: ImageDecoder = () => new Promise((r) => { pending.push(r); });
    const a = withFrame(live, 77, "sessionA");
    const { result, rerender } = renderHook(({ m }) => usePresentation(m, slow), { initialProps: { m: a as LiveMessage | null } });
    rerender({ m: null }); // reconnect: session B error cleared the message
    await act(async () => { pending.splice(0).forEach((r) => r({} as CanvasImageSource)); await new Promise((r) => setTimeout(r, 0)); });
    expect(result.current.presented).toBeNull();
  });
});

describe("canonical vs display coordinates (CV-01)", () => {
  it("maps clicks and vectors through the mirror transform without changing patch ids", () => {
    const f = live.features!;
    const W = f.processed_size.width;
    const p0 = f.patches[0]; // canonical top-left
    const cx = (p0.bounds.x0 + p0.bounds.x1) / 2;
    const cy = (p0.bounds.y0 + p0.bounds.y1) / 2;
    expect(patchAtPoint(f, cx, cy, false)).toBe(0);
    expect(patchAtPoint(f, W - cx, cy, true)).toBe(0); // clicked on the right in a mirrored view
    expect(patchAtPoint(f, cx, cy, true)).toBe(f.grid_cols - 1);
    expect(displayVector(10, 5, 3, 1, W, true)).toEqual([W - 10, 5, -3, 1]);
    expect(displayVector(10, 5, 3, 1, W, false)).toEqual([10, 5, 3, 1]);
  });
});

describe("useLiveStream", () => {
  it("tracks open, message, publisher error and close with reconnect backoff", async () => {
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
    act(() => sockets[0].onmessage({ data: JSON.stringify({ type: "error", seq: live.seq + 1, published_ns: 1, session_id: live.status.session_id, publication_generation: 1, error: "publisher failed (X)" }) }));
    expect(result.current.publisherError?.error).toBe("publisher failed (X)");
    expect(result.current.message?.features?.frame_id).toBe(live.features!.frame_id);
    act(() => sockets[0].onmessage({ data: JSON.stringify({ ...live, seq: live.seq + 5 }) })); // newer commit
    expect(result.current.publisherError).toBeNull();
    act(() => sockets[0].onclose());
    expect(result.current.connection).toBe("closed");
    expect(result.current.retryInMs).toBe(500);
    act(() => { vi.advanceTimersByTime(600); });
    expect(sockets).toHaveLength(2);
    vi.useRealTimers();
  });
});
