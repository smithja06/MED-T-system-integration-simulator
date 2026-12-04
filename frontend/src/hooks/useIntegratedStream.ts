import { useEffect, useRef, useState } from "react";
import type { IntegratedMessage } from "../contracts/integrated";

export interface IntegratedStream {
  connection: "connecting" | "open" | "closed";
  /** true once THIS connection accepted a message (same per-connection authority rule as the other streams). */
  synced: boolean;
  message: IntegratedMessage | null;
}

type SocketFactory = (url: string) => WebSocket;
const defaultFactory: SocketFactory = (u) => new WebSocket(u);

export function integratedUrl(loc: Location = window.location): string {
  return `${loc.protocol === "https:" ? "wss:" : "ws:"}//${loc.host}/ws/integrated`;
}

/**
 * Subscribes to /ws/integrated (Phase 4B). Identity rules follow useCommsStream: authority is per connection,
 * superseded sockets are ignored, messages must have a strictly newer seq for the same backend epoch, and a
 * disconnect clears synchronisation (the UI then shows nothing as current).
 */
export function useIntegratedStream(url: string = integratedUrl(), factory: SocketFactory = defaultFactory): IntegratedStream {
  const [state, setState] = useState<IntegratedStream>({ connection: "connecting", synced: false, message: null });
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
        let m: IntegratedMessage;
        try { m = JSON.parse(ev.data as string); } catch { return; }
        if (m.type !== "integrated") return;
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
