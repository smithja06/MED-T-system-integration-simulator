/**
 * Phase 3.1 B-04: packet inspector session and profile integrity (jsdom).
 * Fixtures are REAL backend output: a native legacy16 session (comms-message.json / comms-packet.json) and an
 * experimental24 session (comms-message-exp24.json / comms-packets-exp24.json).
 */
import { act, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { resetToken } from "./api/client";
import type { CommsMessage, PacketRecord } from "./contracts/comms";
import type { CommsStream } from "./hooks/useCommsStream";
import { CommsWorkspace } from "./workspaces/CommsWorkspace";
import legacyMsgFx from "./test/fixtures/comms-message.json";
import legacyPktFx from "./test/fixtures/comms-packet.json";
import expMsgFx from "./test/fixtures/comms-message-exp24.json";
import expPktsFx from "./test/fixtures/comms-packets-exp24.json";

const legacyMsg = legacyMsgFx as unknown as CommsMessage;
const legacyPkt = legacyPktFx as unknown as PacketRecord;
const expMsg = expMsgFx as unknown as CommsMessage;
const expPkts = expPktsFx as unknown as PacketRecord[];

/** Packet store served by the fetch mock; optional gates hold individual responses (delayed/obsolete fetches). */
let store: Map<string, PacketRecord>;
let gates: Map<string, Promise<void>>;
let fetched: string[];

function key(sid: string, seq: number) { return `${sid}/${seq}`; }
function gate(sid: string, seq: number) {
  let release!: () => void;
  gates.set(key(sid, seq), new Promise<void>((r) => { release = r; }));
  return () => release();
}

beforeEach(() => {
  resetToken();
  store = new Map();
  gates = new Map();
  fetched = [];
  for (const r of [legacyPkt, ...expPkts]) store.set(key(r.session_id, r.packet_seq), r);
  vi.stubGlobal("fetch", vi.fn(async (url: string) => {
    if (url === "/api/session-token") return new Response(JSON.stringify({ token: "t" }));
    const m = url.match(/^\/api\/comms\/packets\/([^/]+)\/(\d+)$/);
    if (m) {
      const k = key(decodeURIComponent(m[1]), Number(m[2]));
      fetched.push(k);
      const g = gates.get(k);
      if (g) await g;
      const r = store.get(k);
      return r ? new Response(JSON.stringify(r)) : new Response(JSON.stringify({ error: "not_found" }), { status: 404 });
    }
    return new Response("{}");
  }));
});
afterEach(() => vi.unstubAllGlobals());

const stream = (message: CommsMessage, over: Partial<CommsStream> = {}): CommsStream => ({ connection: "open", synced: true, message, ...over });
const inspector = () => screen.getByTestId("packet-inspector");
const cells = (id: string) => screen.getByTestId(id).querySelectorAll(".cell");

/** A replacement session B: new id, no packets yet, requested profile legacy16. */
function sessionB(base: CommsMessage, over: Partial<CommsMessage> = {}): CommsMessage {
  const b = structuredClone(base);
  b.session = { ...b.session!, id: "b".repeat(32), packet_seq_next: 0, vt_us: 0 };
  b.packets = [];
  b.seq += 10;
  return { ...b, ...over };
}

function stoppedWithLegacyRequested(base: CommsMessage): CommsMessage {
  const m = structuredClone(base);
  m.state = "idle";
  m.output = null;
  m.requested_config = { ...m.requested_config, profile: "legacy16", revision: m.requested_config.revision + 1 };
  m.seq += 5;
  return m;
}

describe("B-04 packet inspector integrity", () => {
  it("1. inspects a 24-patch packet with dimensions from the packet", async () => {
    render(<CommsWorkspace stream={stream(expMsg)} />);
    await waitFor(() => expect(screen.getByTestId("pkt-identity")).toHaveTextContent("experimental24 · 24 patches"));
    expect(screen.getByTestId("pkt-header")).toHaveTextContent("count 24");
    expect(screen.getByTestId("tx-grid")).toHaveAttribute("data-rows", "6");
    expect(cells("tx-grid")).toHaveLength(24);
    expect(cells("rx-grid")).toHaveLength(24);
    expect(screen.getByTestId("pkt-current")).toBeInTheDocument();
  });

  it("2-3. stop + requested profile switched to Legacy 16 keeps the 24-patch packet as historical", async () => {
    const { rerender } = render(<CommsWorkspace stream={stream(expMsg)} />);
    await waitFor(() => expect(cells("tx-grid")).toHaveLength(24));
    rerender(<CommsWorkspace stream={stream(stoppedWithLegacyRequested(expMsg))} />);
    expect(cells("manual-grid")).toHaveLength(16); // the editor follows the requested profile
    expect(cells("tx-grid")).toHaveLength(24); // the packet keeps its own dimensions
    expect(cells("rx-grid")).toHaveLength(24);
    expect(screen.getByTestId("tx-grid")).toHaveAttribute("data-rows", "6");
    expect(screen.getByTestId("pkt-identity")).toHaveTextContent("experimental24 · 24 patches");
    expect(screen.getByTestId("pkt-historical")).toBeInTheDocument();
    expect(screen.getByTestId("no-output")).toBeInTheDocument(); // historical inspection is not current output
  });

  it("4. inspects a legacy 16-patch packet as 4x4", async () => {
    render(<CommsWorkspace stream={stream(legacyMsg)} />);
    await waitFor(() => expect(screen.getByTestId("pkt-identity")).toHaveTextContent("legacy16 · 16 patches"));
    expect(screen.getByTestId("tx-grid")).toHaveAttribute("data-rows", "4");
    expect(cells("tx-grid")).toHaveLength(16);
    expect(screen.getByTestId("pkt-header")).toHaveTextContent("count 16");
  });

  it("5. session replacement while a packet is selected clears the selection and shows no old data", async () => {
    const { rerender } = render(<CommsWorkspace stream={stream(expMsg)} />);
    const old = expPkts[0];
    await act(async () => { within(screen.getByTestId("packet-history")).getByTestId(`pkt-row-${old.packet_seq}`).click(); });
    await waitFor(() => expect(inspector()).toHaveAttribute("data-seq", String(old.packet_seq)));
    rerender(<CommsWorkspace stream={stream(sessionB(expMsg))} />);
    expect(inspector()).toHaveAttribute("data-session", "");
    expect(inspector()).toHaveTextContent("No packet yet.");
    expect(inspector()).not.toHaveTextContent(old.session_id.slice(0, 8));
    expect(screen.queryByTestId("tx-grid")).toBeNull();
  });

  it("6. stop while details are selected keeps that packet, labelled historical", async () => {
    const { rerender } = render(<CommsWorkspace stream={stream(expMsg)} />);
    const p0 = expPkts[0];
    await act(async () => { within(screen.getByTestId("packet-history")).getByTestId(`pkt-row-${p0.packet_seq}`).click(); });
    await waitFor(() => expect(inspector()).toHaveAttribute("data-seq", "0"));
    const stopped = structuredClone(expMsg);
    stopped.state = "idle";
    stopped.output = null;
    stopped.seq += 1;
    rerender(<CommsWorkspace stream={stream(stopped)} />);
    expect(inspector()).toHaveAttribute("data-session", p0.session_id);
    expect(inspector()).toHaveAttribute("data-seq", "0");
    expect(screen.getByTestId("pkt-historical")).toBeInTheDocument();
  });

  it("7. a delayed fetch from an obsolete session never renders after the new session is current", async () => {
    // Session A packet shown; then session B arrives with its own packet whose fetch is held.
    const { rerender } = render(<CommsWorkspace stream={stream(expMsg)} />);
    const a = expPkts[1];
    await waitFor(() => expect(inspector()).toHaveAttribute("data-session", a.session_id));
    const releaseA = gate(a.session_id, 0); // A's older packet: a fetch that will only complete late
    await act(async () => { within(screen.getByTestId("packet-history")).getByTestId("pkt-row-0").click(); });
    const bRec: PacketRecord = { ...expPkts[0], session_id: "b".repeat(32), packet_seq: 0, wire_frame_id: 0 };
    store.set(key(bRec.session_id, 0), bRec);
    const releaseB = gate(bRec.session_id, 0);
    const b = sessionB(expMsg, { packets: [{ ...expMsg.packets![1], session_id: bRec.session_id, packet_seq: 0 }] });
    rerender(<CommsWorkspace stream={stream(b)} />);
    // B pending: A's detail must not be shown under session B
    expect(inspector()).toHaveAttribute("data-session", "");
    expect(inspector()).toHaveTextContent("Loading packet…");
    await act(async () => { releaseA(); }); // late obsolete response
    expect(inspector()).toHaveAttribute("data-session", "");
    expect(inspector()).not.toHaveTextContent(a.session_id.slice(0, 8));
    await act(async () => { releaseB(); });
    await waitFor(() => expect(inspector()).toHaveAttribute("data-session", bRec.session_id));
    expect(screen.getByTestId("pkt-identity")).toHaveTextContent(`session ${"b".repeat(8)} · seq 0`);
  });

  it("8. historical inspection of an older packet fetches exactly that (session, seq)", async () => {
    const stopped = stoppedWithLegacyRequested(expMsg);
    render(<CommsWorkspace stream={stream(stopped)} />);
    await act(async () => { within(screen.getByTestId("packet-history")).getByTestId("pkt-row-0").click(); });
    await waitFor(() => expect(inspector()).toHaveAttribute("data-seq", "0"));
    expect(fetched).toContain(key(expPkts[0].session_id, 0));
    expect(screen.getByTestId("pkt-ids")).toHaveTextContent(`${expPkts[0].wire_frame_id} / 0`);
    expect(screen.getByTestId("pkt-historical")).toBeInTheDocument();
  });

  it("9. transmitted and received grids carry the same packet identity as the inspector", async () => {
    render(<CommsWorkspace stream={stream(expMsg)} />);
    await waitFor(() => expect(inspector()).toHaveAttribute("data-session", expPkts[1].session_id));
    const id = `${inspector().getAttribute("data-session")}:${inspector().getAttribute("data-seq")}`;
    expect(screen.getByTestId("tx-grid")).toHaveAttribute("data-packet", id);
    expect(screen.getByTestId("rx-grid")).toHaveAttribute("data-packet", id);
    const tx = [...cells("tx-grid")].map((c) => c.getAttribute("data-state"));
    expect(tx).toEqual(expPkts[1].states.map(String));
  });

  it("pending packet: shows its stage and no decoded states or diff marks", async () => {
    const pending: PacketRecord = { ...expPkts[1], stage: "queued", result: null, decoded_states: null, applied: null,
      vt_delivered_us: null, vt_receiver_us: null, vt_applied_us: null, receiver_time_basis: null };
    store.set(key(pending.session_id, pending.packet_seq), pending);
    const msg = structuredClone(expMsg);
    msg.packets![0] = { ...msg.packets![0], stage: "queued", result: null };
    render(<CommsWorkspace stream={stream(msg)} />);
    await waitFor(() => expect(screen.getByTestId("pkt-result")).toHaveTextContent("pending (queued)"));
    expect(screen.getByTestId("rx-grid").querySelectorAll(".cell.diff")).toHaveLength(0);
    expect(screen.getByTestId("rx-grid").querySelectorAll(".cell.na")).toHaveLength(24);
  });

  it("TD-02: an unset firmware state renders as unavailable, never NaN", () => {
    const m = structuredClone(legacyMsg);
    const out = m.output as { depth: number[]; blink: number[] };
    out.depth = Array(16).fill(0);
    out.blink = Array(16).fill(0);
    render(<CommsWorkspace stream={stream(m)} />);
    const states = [...cells("native-state")].map((c) => c.getAttribute("data-state"));
    expect(states.every((s) => s === "")).toBe(true);
    expect(screen.getByTestId("native-state")).not.toHaveTextContent("NaN");
  });
});
