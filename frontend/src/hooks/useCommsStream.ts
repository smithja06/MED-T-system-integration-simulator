import { useEffect, useRef, useState } from "react";
import type { CommsMessage } from "../contracts/comms";

export interface CommsStream {
  connection: "connecting" | "open" | "closed";
  /** true once THIS connection accepted a comms message (same per-connection rule as useLiveStream). */
  synced: boolean;
  message: CommsMessage | null;
}

type SocketFactory = (url: string) => WebSocket;
const defaultFactory: SocketFactory = (u) => new WebSocket(u);

export function commsUrl(loc: Location = window.location): string {
  return `${loc.protocol === "https:" ? "wss:" : "ws:"}//${loc.host}/ws/comms`;
}

/**
 * Subscribes to /ws/comms. Identity rules follow the live stream (Phase 2.4/2.5):
 * authority is per connection; superseded sockets are ignored; within a connection, messages must have a strictly
 * newer seq for the same backend epoch; a disconnect clears synchronisation (the UI then shows nothing as current).
 */
export function useCommsStream(url: string = commsUrl(), factory: SocketFactory = defaultFactory): CommsStream {
  const [state, setState] = useState<CommsStream>({ connection: "connecting", synced: false, message: null });
  const connId = useRef(0);
  const last = useRef<{ epoch: number; seq: number } | null>(null);
  const attempt = useRef(0);

  useEffect(() => {
    let ws: WebSocket | null = null;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let disposed = false;
    const connect = () => {
      const id = ++connId.current;
      last.current = null;
      setState((s) => ({ ...s, connection: "connecting", synced: false }));
      ws = factory(url);
      ws.onopen = () => { if (id === connId.current) { attempt.current = 0; setState((s) => ({ ...s, connection: "open" })); } };
      ws.onmessage = (ev: MessageEvent) => {
        if (id !== connId.current) return;
        let m: CommsMessage;
        try { m = JSON.parse(ev.data as string); } catch { return; }
        if (m.type !== "comms") return;
        if (last.current && last.current.epoch === m.epoch_wall_time && m.seq <= last.current.seq) return;
        last.current = { epoch: m.epoch_wall_time, seq: m.seq };
        setState({ connection: "open", synced: true, message: m });
      };
      ws.onclose = () => {
        if (disposed || id !== connId.current) return;
        const delay = Math.min(5000, 500 * 2 ** attempt.current++);
        setState((s) => ({ ...s, connection: "closed", synced: false }));
        timer = setTimeout(connect, delay);
      };
    };
    connect();
    return () => { disposed = true; if (timer) clearTimeout(timer); ws?.close(); };
  }, [url, factory]);

  return state;
}
