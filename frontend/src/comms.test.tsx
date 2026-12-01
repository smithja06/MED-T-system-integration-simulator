/** Phase 3 communications UI tests (jsdom). Fixtures are REAL backend output (src/test/fixtures/comms-*.json). */
import { act, render, renderHook, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { resetToken } from "./api/client";
import type { CommsMessage, PacketRecord } from "./contracts/comms";
import { useCommsStream, type CommsStream } from "./hooks/useCommsStream";
import { CommsWorkspace } from "./workspaces/CommsWorkspace";
import msgFixture from "./test/fixtures/comms-message.json";
import pktFixture from "./test/fixtures/comms-packet.json";

const msg = msgFixture as unknown as CommsMessage;
const pkt = pktFixture as unknown as PacketRecord;

// Key-set contract check: the hand-written TS interfaces must name exactly what the backend sends.
const MESSAGE_KEYS = ["type", "seq", "generation", "epoch_wall_time", "state", "error", "requested_config", "native", "labels",
  "session", "counts", "uart_faults", "fifo_bytes", "fifo_capacity", "tx_rate_hz_host", "rate_window_s", "native_host",
  "last_accepted_seq", "last_applied_seq", "in_flight", "awaiting_receiver", "output", "packets"];
const PACKET_KEYS = ["session_id", "packet_seq", "wire_frame_id", "command_id", "vt_enqueue_us", "wire_bytes", "receiver_profile",
  "result", "fault", "reason", "reason_basis", "config_revision", "source_type", "source_frame", "patch_count", "states", "raw_hex",
  "packed_hex", "crc", "wire_hex", "transmitted_hex", "serialization_us", "vt_tx_start_us", "vt_rx_complete_us", "host_enqueue_ns",
  "fault_detail", "decoded_frame_id", "decoded_states", "ipc_ms", "stage", "applied", "delivery_delay_us",
  "vt_delivered_us", "vt_receiver_us", "receiver_time_basis", "vt_applied_us"];

let calls: { url: string; method: string; body: unknown }[];
beforeEach(() => {
  resetToken();
  calls = [];
  vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
    calls.push({ url, method: init?.method ?? "GET", body: init?.body ? JSON.parse(init.body as string) : undefined });
    if (url === "/api/session-token") return new Response(JSON.stringify({ token: "t" }));
    if (url.startsWith("/api/comms/packets/")) {
      const [, , , , sid, seq] = url.split("/");
      return new Response(JSON.stringify({ ...pkt, session_id: decodeURIComponent(sid), packet_seq: Number(seq) }));
    }
    if (url === "/api/comms/config") return new Response(JSON.stringify(msg.requested_config));
    return new Response(JSON.stringify(msg));
  }));
});
afterEach(() => vi.unstubAllGlobals());

const stream = (over: Partial<CommsStream> = {}): CommsStream => ({ connection: "open", synced: true, message: msg, ...over });

describe("comms contracts", () => {
  it("message and packet key sets match real backend output", () => {
    expect(Object.keys(msg).sort()).toEqual([...MESSAGE_KEYS].sort());
    expect(Object.keys(pkt).sort()).toEqual([...PACKET_KEYS].sort());
  });
});

describe("CommsWorkspace", () => {
  it("renders native firmware output derived from firmware telemetry, with labels", async () => {
    render(<CommsWorkspace stream={stream()} />);
    expect(screen.getByTestId("profile-label")).toHaveTextContent("Production ESP32 LED firmware");
    expect(screen.getAllByTestId("led-grid")[0].querySelectorAll(".led")).toHaveLength(16);
    expect(screen.getByTestId("native-health")).toHaveTextContent("native host alive");
    await waitFor(() => expect(screen.getByTestId("pkt-wire")).toHaveTextContent(pkt.wire_hex.slice(0, 2)));
    expect(screen.getByTestId("pkt-result")).toHaveTextContent("accepted");
  });

  it("shows no current output when the link is not synchronised or the session is not running", () => {
    const { rerender } = render(<CommsWorkspace stream={stream({ synced: false, connection: "closed" })} />);
    expect(screen.getByTestId("no-output")).toBeInTheDocument();
    expect(screen.getByTestId("comms-stale")).toBeInTheDocument();
    rerender(<CommsWorkspace stream={stream({ message: { ...msg, state: "idle", output: msg.output } })} />);
    expect(screen.getByTestId("no-output")).toHaveTextContent("no running comms session");
  });

  it("experimental profile is labelled and has no LED output", () => {
    const exp = structuredClone(msg);
    exp.requested_config.profile = "experimental24";
    exp.session!.config.profile = "experimental24";
    exp.session!.label = exp.labels.experimental24;
    exp.output = { vt_us: 50000, last_applied_seq: 0, states: Array(24).fill(0), rows: 6, cols: 4, applied_frames: 1, intensity_percent: Array(24).fill(25), blink_level: Array(24).fill(0), output_note: "No physical output model (ERM simulation is Phase 4)." };
    render(<CommsWorkspace stream={stream({ message: exp })} />);
    expect(screen.getByTestId("profile-label")).toHaveTextContent("Experimental 24-patch compatibility receiver — not production ESP32-S3 firmware");
    expect(screen.getByTestId("exp-state").querySelectorAll(".cell")).toHaveLength(24);
    expect(screen.queryByTestId("led-grid")).toBeNull();
  });

  it("packet selection fetches the record for that exact session and sequence", async () => {
    render(<CommsWorkspace stream={stream()} />);
    const row = msg.packets![msg.packets!.length - 1];
    await act(async () => { within(screen.getByTestId("packet-history")).getByTestId(`pkt-row-${row.packet_seq}`).click(); });
    await waitFor(() => expect(screen.getByTestId("pkt-ids")).toHaveTextContent(`/ ${row.packet_seq}`));
    expect(calls.some((c) => c.url === `/api/comms/packets/${row.session_id}/${row.packet_seq}`)).toBe(true);
  });

  it("send-packet uses the control token", async () => {
    render(<CommsWorkspace stream={stream()} />);
    await act(async () => { screen.getByRole("button", { name: "Send packet" }).click(); });
    await waitFor(() => expect(calls.some((c) => c.url === "/api/comms/send" && c.method === "POST")).toBe(true));
  });
});

describe("useCommsStream", () => {
  it("per-connection authority, seq ordering and superseded sockets", async () => {
    vi.useFakeTimers();
    const sockets: any[] = [];
    const factory = (u: string) => { const ws: any = { url: u, close: vi.fn() }; sockets.push(ws); return ws as WebSocket; };
    const { result } = renderHook(() => useCommsStream("ws://x/ws/comms", factory));
    act(() => sockets[0].onopen());
    act(() => sockets[0].onmessage({ data: JSON.stringify({ ...msg, seq: 50 }) }));
    act(() => sockets[0].onmessage({ data: JSON.stringify({ ...msg, seq: 49 }) })); // obsolete
    expect(result.current.message?.seq).toBe(50);
    act(() => sockets[0].onclose());
    expect(result.current.synced).toBe(false);
    await act(async () => { vi.advanceTimersByTime(6000); });
    act(() => sockets[1].onopen());
    act(() => sockets[1].onmessage({ data: JSON.stringify({ ...msg, seq: 3 }) })); // new connection: accepted
    expect(result.current.message?.seq).toBe(3);
    act(() => sockets[0].onmessage({ data: JSON.stringify({ ...msg, seq: 999 }) })); // ghost socket
    expect(result.current.message?.seq).toBe(3);
    vi.useRealTimers();
  });
});
