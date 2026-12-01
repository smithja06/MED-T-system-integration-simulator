import { useEffect, useRef, useState } from "react";
import type { LiveMessage, PublisherError } from "../contracts/generated";

export type ConnectionState = "connecting" | "open" | "closed";

export interface LiveStream {
  connection: ConnectionState;
  message: LiveMessage | null;
  receivedAt: number | null;
  retryInMs: number | null;
  /** Latest publisher error envelope from the backend, cleared by the next good message (UI-01). */
  publisherError: PublisherError | null;
  /** Phase 2.4: true once THIS connection has received an authoritative live message. A disconnect or a new
   *  connection resets it; until then nothing may be presented as live (transport != synchronised state). */
  synced: boolean;
}

type SocketFactory = (url: string) => WebSocket;

export function liveUrl(loc: Location = window.location): string {
  const proto = loc.protocol === "https:" ? "wss:" : "ws:";
  return `${proto}//${loc.host}/ws/live`;
}

const defaultFactory: SocketFactory = (u) => new WebSocket(u);

/** Subscribes to /ws/live. Reconnects with capped backoff. Never sends anything that controls the engine.
 *  `factory` must be referentially stable (module-level), or the socket is re-created every render. */
export function useLiveStream(url: string = liveUrl(), factory: SocketFactory = defaultFactory): LiveStream {
  const [state, setState] = useState<LiveStream>({ connection: "connecting", message: null, receivedAt: null, retryInMs: null, publisherError: null, synced: false });
  const attempt = useRef(0);
  // PUB-01: reject obsolete messages by identity, not arrival order alone. `seq` is the server's monotonic
  // cache-commit sequence. Phase 2.4: this authority is PER CONNECTION. A new connection starts with none, so the
  // previous connection's session identity (or a pre-restart seq) is never used to reject the new server state.
  const last = useRef<{ epoch: number | null; seq: number; session: string | null } | null>(null);
  const connId = useRef(0); // callbacks of a superseded socket are ignored

  useEffect(() => {
    let ws: WebSocket | null = null;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let disposed = false;

    const connect = () => {
      const id = ++connId.current;
      last.current = null; // no identity carries over between connections
      setState((s) => ({ ...s, connection: "connecting", retryInMs: null, synced: false }));
      ws = factory(url);
      ws.onopen = () => {
        if (id !== connId.current) return;
        attempt.current = 0;
        setState((s) => ({ ...s, connection: "open" }));
      };
      ws.onmessage = (ev: MessageEvent) => {
        if (id !== connId.current) return; // superseded connection
        let msg: { type?: string };
        try {
          msg = JSON.parse(ev.data as string);
        } catch {
          return; // ignore malformed frame
        }
        if (msg.type === "live") {
          const m = msg as LiveMessage;
          const epoch = m.status.epoch_wall_time;
          if (last.current && last.current.epoch === epoch && m.seq <= last.current.seq) return; // obsolete
          if (m.features && m.features.session_id !== m.status.session_id) return; // never mix sessions
          if (last.current && last.current.epoch !== null && last.current.epoch !== epoch) last.current = null; // server restart
          if (last.current && m.seq <= last.current.seq) return;
          last.current = { epoch, seq: m.seq, session: m.status.session_id };
          setState({ connection: "open", message: m, receivedAt: Date.now(), retryInMs: null, publisherError: null, synced: true });
        } else if (msg.type === "error") {
          // Phase 2.3: an error envelope is subject to the same identity rules as a live message. The server only
          // commits current-session errors; this filter also drops delayed/obsolete ones already in flight.
          const err = msg as PublisherError;
          if (last.current && err.seq <= last.current.seq) return;
          if (last.current && err.session_id !== last.current.session) return;
          if (!last.current) {
            // Phase 2.4: first message of this connection. The server only commits CURRENT-session errors, so the
            // envelope itself establishes the authoritative session. Anything displayed from another session
            // (e.g. session A before the reconnect) is obsolete and is dropped rather than left labelled live.
            last.current = { epoch: null, seq: err.seq, session: err.session_id ?? null };
            setState((s) => ({
              ...s, connection: "open", publisherError: err, receivedAt: Date.now(), synced: false,
              message: s.message && s.message.status.session_id !== err.session_id ? null : s.message,
            }));
            return;
          }
          last.current = { ...last.current, seq: err.seq };
          setState((s) => ({ ...s, connection: "open", publisherError: err, receivedAt: Date.now() }));
        }
      };
      ws.onclose = () => {
        if (disposed || id !== connId.current) return;
        const delay = Math.min(5000, 500 * 2 ** attempt.current++);
        setState((s) => ({ ...s, connection: "closed", retryInMs: delay, synced: false })); // freshness invalid now
        timer = setTimeout(connect, delay);
      };
    };
    connect();
    return () => {
      disposed = true;
      if (timer) clearTimeout(timer);
      ws?.close();
    };
  }, [url, factory]);

  return state;
}
