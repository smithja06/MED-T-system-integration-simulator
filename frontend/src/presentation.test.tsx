/**
 * Phase 2.5 presentation invariant regressions (A-H). Drives the REAL chain useLiveStream -> Shell -> LiveWorkspace
 * with fake sockets and a controllable image decoder, and asserts the rendered frame key and freshness label.
 */
import { act, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { resetToken } from "./api/client";
import { Shell } from "./App";
import type { LiveMessage } from "./contracts/generated";
import { useLiveStream } from "./hooks/useLiveStream";
import type { ImageDecoder } from "./hooks/usePresentation";
import fixture from "./test/fixtures/live-message.json";

const base = fixture as unknown as LiveMessage;
let seq = 1000;

function frame(session: string, frameId: number, freshness: LiveMessage["freshness"] = "live"): LiveMessage {
  const m = structuredClone(base);
  m.seq = ++seq;
  m.freshness = freshness;
  m.features!.session_id = session;
  m.features!.frame_id = frameId;
  m.status.session_id = session;
  m.status.state = freshness === "historical" ? "ended" : freshness === "paused" ? "paused" : "running";
  m.performance.session_id = session;
  m.images = { original: `${session}-${frameId}-o`, gray: `${session}-${frameId}-g`, edges: `${session}-${frameId}-e` };
  return m;
}

function stopped(): LiveMessage {
  const m = structuredClone(base);
  m.seq = ++seq;
  m.features = null;
  m.images = {};
  m.freshness = "none";
  m.status.session_id = null;
  m.status.state = "idle";
  return m;
}

/** Decoder whose completions are released per "session-frame" prefix; can also fail. */
function controllableDecoder() {
  const pending = new Map<string, { ok: (v: CanvasImageSource) => void; fail: (e: unknown) => void }[]>();
  const instant = new Set<string>();
  const decoder: ImageDecoder = (b64) => {
    const prefix = b64.split("-").slice(0, 2).join("-");
    if (instant.has(prefix)) return Promise.resolve({} as CanvasImageSource);
    return new Promise((ok, fail) => {
      pending.set(prefix, [...(pending.get(prefix) ?? []), { ok, fail }]);
    });
  };
  const settle = async (prefix: string, fail = false) => {
    await act(async () => {
      (pending.get(prefix) ?? []).forEach((p) => (fail ? p.fail(new Error("decode failed")) : p.ok({} as CanvasImageSource)));
      pending.delete(prefix);
      await new Promise((r) => setTimeout(r, 0));
    });
  };
  return { decoder, settle, instant };
}

function Harness({ factory, decoder }: { factory: (u: string) => WebSocket; decoder: ImageDecoder }) {
  return <Shell live={useLiveStream("ws://x/ws/live", factory)} decoder={decoder} />;
}

const flush = () => act(async () => { await new Promise((r) => setTimeout(r, 0)); });

function setup() {
  const sockets: any[] = [];
  const factory = (url: string) => {
    const ws: any = { url, close: vi.fn() };
    sockets.push(ws);
    return ws as WebSocket;
  };
  const dec = controllableDecoder();
  render(<Harness factory={factory} decoder={dec.decoder} />);
  const open = () => act(() => sockets[sockets.length - 1].onopen());
  const send = (m: unknown, i = sockets.length - 1) => act(() => sockets[i].onmessage({ data: JSON.stringify(m) }));
  const drop = async () => {
    act(() => sockets[sockets.length - 1].onclose());
    await act(async () => { vi.advanceTimersByTime(6000); });
  };
  const key = () => screen.getByTestId("toolbar").getAttribute("data-frame-key") ?? "";
  const fresh = () => screen.getByTestId("freshness").textContent ?? "";
  return { sockets, dec, open, send, drop, key, fresh };
}

function neverLiveAs(h: ReturnType<typeof setup>, session: string) {
  expect(h.key().startsWith(`${session}:`) && h.fresh() === "live frame").toBe(false);
}

beforeEach(() => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  resetToken();
  vi.stubGlobal("fetch", vi.fn(async (url: string) => {
    const body = url === "/api/session-token" ? { token: "t" }
      : url === "/api/sources" ? { synthetic_scenes: [], video_files: [], media_dir_configured: true, combined_strategies: ["none"] }
      : { error: "not_found" };
    return new Response(JSON.stringify(body), { status: url === "/api/config" ? 404 : 200 });
  }));
});
afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

async function showA(h: ReturnType<typeof setup>) {
  h.open();
  h.dec.instant.add("A-1");
  h.send(frame("A", 1));
  await flush();
  expect(h.key().startsWith("A:1:")).toBe(true);
  expect(h.fresh()).toBe("live frame");
}

describe("Phase 2.5 presentation invariant", () => {
  it("A: reconnect + successful B frame with delayed decode never makes A live", async () => {
    const h = setup();
    await showA(h);
    await h.drop();
    expect(h.fresh()).toBe("stale (awaiting live link)");
    h.open();
    h.send(frame("B", 0)); // authoritative B, decode pending
    neverLiveAs(h, "A");
    expect(h.key()).toBe(""); // A cleared at once
    expect(screen.getByTestId("empty-original")).toHaveTextContent("No frame");
    await h.dec.settle("B-0");
    expect(h.key().startsWith("B:0:")).toBe(true);
    expect(h.fresh()).toBe("live frame");
  });

  it("B: B decode fails -> A cannot remain live", async () => {
    const h = setup();
    await showA(h);
    await h.drop();
    h.open();
    h.send(frame("B", 0));
    await h.dec.settle("B-0", true);
    neverLiveAs(h, "A");
    expect(h.key().startsWith("A:")).toBe(false);
  });

  it("C: reconnect + genuine B error first (Phase 2.4 behaviour preserved)", async () => {
    const h = setup();
    await showA(h);
    await h.drop();
    h.open();
    h.send({ type: "error", seq: ++seq, published_ns: 1, session_id: "B", publication_generation: 3, error: "publisher failed (X)" });
    expect(screen.getByTestId("publisher-error")).toHaveTextContent("publisher failed");
    expect(h.key()).toBe("");
    neverLiveAs(h, "A");
  });

  it("D: replacement session without disconnect + delayed B decode -> A cleared, never live under B", async () => {
    const h = setup();
    await showA(h);
    h.send(frame("B", 0));
    neverLiveAs(h, "A");
    expect(h.key()).toBe("");
    await h.dec.settle("B-0");
    expect(h.key().startsWith("B:0:")).toBe(true);
  });

  it("E: B pending -> Stop -> delayed decode completion cannot resurrect", async () => {
    const h = setup();
    await showA(h);
    h.send(frame("B", 0));
    h.send(stopped());
    await h.dec.settle("B-0");
    expect(h.key()).toBe("");
    expect(h.fresh()).toBe("no frame");
  });

  it("F: B pending -> EOF (same frame, historical) -> decode completes with the latest freshness", async () => {
    const h = setup();
    h.open();
    h.send(frame("B", 4, "live"));
    h.send(frame("B", 4, "historical"));
    await h.dec.settle("B-4");
    expect(h.key().startsWith("B:4:")).toBe(true);
    expect(h.fresh()).toBe("historical (session ended)");
  });

  it("F2: same-session newer frame pending -> pause relabels the older rendered frame", async () => {
    const h = setup();
    await showA(h);
    h.send(frame("A", 2, "live")); // pending; A-1 stays rendered (same session: allowed)
    expect(h.key().startsWith("A:1:")).toBe(true);
    h.send(frame("A", 2, "paused"));
    expect(h.fresh()).toBe("paused (frozen)");
  });

  it("G: superseded connection callbacks and pre-disconnect decodes cannot overwrite the current presentation", async () => {
    const h = setup();
    h.open();
    h.send(frame("A", 1)); // decode pending
    await h.drop();
    h.open();
    h.dec.instant.add("B-0");
    h.send(frame("B", 0));
    await flush();
    expect(h.key().startsWith("B:0:")).toBe(true);
    h.send(frame("A", 9), 0); // late message on the OLD socket
    await h.dec.settle("A-1"); // pre-disconnect decode completes late
    expect(h.key().startsWith("B:0:")).toBe(true);
    expect(h.fresh()).toBe("live frame");
  });

  it("H: same-session reconnect and ordinary frame updates stay live", async () => {
    const h = setup();
    await showA(h);
    await h.drop();
    h.open();
    expect(h.fresh()).toBe("stale (awaiting live link)");
    h.dec.instant.add("A-2");
    h.send(frame("A", 2));
    await flush();
    expect(h.key().startsWith("A:2:")).toBe(true);
    expect(h.fresh()).toBe("live frame");
    h.dec.instant.add("A-3");
    h.send(frame("A", 3));
    await flush();
    expect(h.key().startsWith("A:3:")).toBe(true);
  });
});
