/** Phase 4B integrated workspace tests (jsdom). Fixtures are REAL backend output (src/test/fixtures/integrated-*.json). */
import { act, cleanup, fireEvent, render, renderHook, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { resetToken } from "./api/client";
import type { IntegratedMessage } from "./contracts/integrated";
import { useIntegratedStream, type IntegratedStream } from "./hooks/useIntegratedStream";
import { IntegratedWorkspace } from "./workspaces/IntegratedWorkspace";
import expFixture from "./test/fixtures/integrated-message-exp24.json";
import legFixture from "./test/fixtures/integrated-message-legacy16.json";

const exp = expFixture as unknown as IntegratedMessage;
const leg = legFixture as unknown as IntegratedMessage;

// Key-set contract check: the hand-written TS interfaces must name exactly what the backend sends.
const MESSAGE_KEYS = ["type", "seq", "epoch_wall_time", "requested_config", "options", "native", "current", "state", "error",
  "session", "classification", "last_actionable_seq", "decisions", "applications", "skipped_applications", "counts", "trajectory", "metrics",
  "motors", "comms"];
const SESSION_KEYS = ["id", "profile", "rows", "cols", "config", "normalization", "classifier_id", "classifier_strategy",
  "normalization_id", "mapping_id", "mapping_name", "mapping_label", "legacy_mapping_id", "legacy_mapping_name",
  "legacy_mapping_label", "vision_session_id", "vision_sessions", "vision_state", "comms_session_id", "started_wall"];
const CLASS_KEYS = ["result_seq", "provenance", "actionable", "states", "reason", "patches", "grid_rows", "grid_cols",
  "classify_ms", "classified_wall", "capture_to_classified_ms"];
const PATCH_KEYS = ["patch_id", "row", "col", "edge_density", "motion", "motion_source", "edge_norm", "motion_norm", "category",
  "valid", "reasons", "wire_state", "command", "legacy_state"];
const COMMS_KEYS = ["session_id", "state", "error", "vt_us", "settled_us", "counts", "uart", "send_hz", "valid_nibbles",
  "no_command_reason", "fifo_bytes", "in_flight", "native_failed", "packets", "output", "output_authority"];
const PACKET_KEYS = ["packet_seq", "wire_frame_id", "states", "result_seq", "frame_id", "vt_enqueue_us", "vt_delivered_us",
  "vt_applied_us", "stage", "result", "reason", "reason_basis", "fault", "wire_bytes", "decoded_states", "frame_provenance"];
const MOTOR_KEYS = ["off", "duty", "pattern", "on_ms", "off_ms", "active", "expired", "gate_on", "speed_norm", "omega_rpm", "command_t_us"];
const APP_KEYS = ["index", "packet_seq", "wire_frame_id", "vt_applied_us", "vt_motor_us", "states", "result_seq", "frame_id",
  "vision_session_id", "basis", "frame_provenance"];

const sorted = (o: object) => Object.keys(o).sort();

let calls: { url: string; method: string; headers: Record<string, string> }[];
beforeEach(() => {
  resetToken();
  calls = [];
  vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
    calls.push({ url, method: init?.method ?? "GET", headers: (init?.headers ?? {}) as Record<string, string> });
    if (url === "/api/session-token") return new Response(JSON.stringify({ token: "tok" }));
    if (url === "/api/integrated/config") return new Response(JSON.stringify(exp.requested_config));
    return new Response(JSON.stringify(exp));
  }));
});
afterEach(() => vi.unstubAllGlobals());

const stream = (m: IntegratedMessage, over: Partial<IntegratedStream> = {}): IntegratedStream =>
  ({ connection: "open", synced: true, message: m, ...over });
const view = (m: IntegratedMessage, over: Partial<IntegratedStream> = {}) =>
  render(<IntegratedWorkspace stream={stream(m, over)} live={null} liveSynced={false} />);

describe("integrated contracts", () => {
  it.each([["experimental", exp], ["legacy", leg]])("%s message key sets match real backend output", (_n, m) => {
    expect(sorted(m)).toEqual([...MESSAGE_KEYS].sort());
    expect(sorted(m.session!)).toEqual([...SESSION_KEYS].sort());
    expect(sorted(m.classification!)).toEqual([...CLASS_KEYS].sort());
    expect(sorted(m.classification!.patches![0])).toEqual([...PATCH_KEYS].sort());
    expect(sorted(m.comms!)).toEqual([...COMMS_KEYS].sort());
    expect(sorted(m.comms!.packets[0])).toEqual([...PACKET_KEYS].sort());
  });
  it("experimental motors and receiver applications match real backend output", () => {
    expect(sorted(exp.motors!.channels[0])).toEqual([...MOTOR_KEYS].sort());
    expect(sorted(exp.applications![0])).toEqual([...APP_KEYS].sort());
    expect(leg.motors).toBeNull();
  });
});

describe("IntegratedWorkspace", () => {
  it("experimental profile: 24-patch classification, receiver-authorized motor grid and labels", () => {
    view(exp);
    const grid = screen.getByTestId("int-class-grid");
    expect(grid.dataset.rows).toBe("6");
    expect(within(grid).getAllByRole("button")).toHaveLength(24);
    expect(within(screen.getByTestId("int-motor-grid")).getAllByRole("button")).toHaveLength(24);
    expect(screen.getByTestId("int-authority").textContent).toBe("receiver-authorized");
    expect(screen.getByTestId("int-labels").textContent).toMatch(/not production ESP32-S3 firmware/);
    expect(screen.getByTestId("int-labels").textContent).toMatch(/example/i);
    expect(screen.getByTestId("int-last-app").textContent).toContain(`packet ${exp.applications![0].packet_seq}`);
    expect(screen.queryByTestId("int-led-grid")).toBeNull();
    expect(screen.getByTestId("int-nibbles").textContent).toMatch(/Experimental receiver policy.*pinned mapping/);
  });

  it("legacy profile: 4x4 canonical grid and firmware-observed LED output, no motor model", () => {
    view(leg);
    expect(within(screen.getByTestId("int-class-grid")).getAllByRole("button")).toHaveLength(16);
    expect(screen.getByTestId("int-led-grid").children).toHaveLength(16);
    expect(screen.queryByTestId("int-motor-grid")).toBeNull();
    expect(screen.getByTestId("int-labels").textContent).toMatch(/Legacy state 0 is NOT off/);
    expect(screen.queryByTestId("int-nibbles")).toBeNull();
  });

  it("an unsynchronised link shows nothing as current", () => {
    view(exp, { synced: false, connection: "closed" });
    expect(screen.getByTestId("int-stale")).toBeTruthy();
    expect(screen.queryByTestId("int-motor-grid")).toBeNull();
    expect(screen.queryByTestId("int-class-grid")).toBeNull();
  });

  it("a historical (non-current) session is never shown as live output", () => {
    view({ ...exp, current: false, state: "idle" });
    expect(screen.getByTestId("int-historical")).toBeTruthy();
    expect(screen.queryByTestId("int-motor-grid")).toBeNull();
    expect(screen.getByTestId("int-start")).toBeTruthy();
  });

  it("selecting a patch drives the patch inspector", () => {
    view(exp);
    fireEvent.click(within(screen.getByTestId("int-class-grid")).getAllByRole("button")[17]);
    const pi = screen.getByTestId("int-patch-inspector");
    expect(pi.dataset.patch).toBe("17");
    expect(pi.textContent).toContain("row 4 · col 1");
    const p = exp.classification!.patches![17];
    expect(screen.getByTestId("pi-category").textContent).toBe(p.category ?? "—");
    expect(screen.getByTestId("pi-received").textContent).toContain(String(exp.applications![0].states[17]));
  });

  it("receiver-event loss is shown as an incomplete trajectory (TD-15)", () => {
    view(exp);
    expect(screen.queryByTestId("int-trajectory-incomplete")).toBeNull();
    cleanup();
    view({ ...exp, trajectory: { complete: false, lost_events: 5, note: "lost" } });
    expect(screen.getByTestId("int-trajectory-incomplete").textContent).toContain("5 receiver-applied event(s) lost");
  });

  it("a non-actionable result explains why no command is sent", () => {
    const cl = { ...exp.classification!, actionable: false, states: null, reason: "patch 3 unavailable: no flow history" };
    view({ ...exp, classification: cl });
    expect(screen.getByTestId("int-not-actionable").textContent).toContain("no flow history");
    expect(screen.getByTestId("int-actionable").textContent).toBe("not actionable");
  });

  it("stop is a token-protected control request", async () => {
    view(exp);
    fireEvent.click(screen.getByTestId("int-stop"));
    await waitFor(() => expect(calls.some((c) => c.url === "/api/integrated/stop" && c.method === "POST")).toBe(true));
    const c = calls.find((x) => x.url === "/api/integrated/stop")!;
    expect(c.headers["X-MEDT-Token"]).toBe("tok");
  });
});

describe("useIntegratedStream", () => {
  it("per-connection authority, seq ordering and superseded sockets", async () => {
    vi.useFakeTimers();
    const sockets: any[] = [];
    const factory = (u: string) => { const ws: any = { url: u, close: vi.fn() }; sockets.push(ws); return ws as WebSocket; };
    const { result } = renderHook(() => useIntegratedStream("ws://x/ws/integrated", factory));
    act(() => sockets[0].onopen());
    act(() => sockets[0].onmessage({ data: JSON.stringify({ ...exp, seq: 50 }) }));
    act(() => sockets[0].onmessage({ data: JSON.stringify({ ...exp, seq: 49 }) }));
    expect(result.current.message?.seq).toBe(50);
    act(() => sockets[0].onmessage({ data: JSON.stringify({ ...exp, type: "comms", seq: 60 }) })); // wrong stream
    expect(result.current.message?.seq).toBe(50);
    act(() => sockets[0].onclose());
    expect(result.current.synced).toBe(false);
    await act(async () => { vi.advanceTimersByTime(6000); });
    act(() => sockets[1].onopen());
    act(() => sockets[1].onmessage({ data: JSON.stringify({ ...exp, seq: 3 }) }));
    expect(result.current.message?.seq).toBe(3);
    act(() => sockets[0].onmessage({ data: JSON.stringify({ ...exp, seq: 999 }) }));
    expect(result.current.message?.seq).toBe(3);
    vi.useRealTimers();
  });
});
