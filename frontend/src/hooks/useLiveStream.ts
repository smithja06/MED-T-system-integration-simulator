import { useEffect, useRef, useState } from "react";
import type { LiveMessage } from "../contracts/generated";

export type ConnectionState = "connecting" | "open" | "closed";

export interface LiveStream {
  connection: ConnectionState;
  message: LiveMessage | null;
  receivedAt: number | null;
  retryInMs: number | null;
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
  const [state, setState] = useState<LiveStream>({ connection: "connecting", message: null, receivedAt: null, retryInMs: null });
  const attempt = useRef(0);

  useEffect(() => {
    let ws: WebSocket | null = null;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let disposed = false;

    const connect = () => {
      setState((s) => ({ ...s, connection: "connecting", retryInMs: null }));
      ws = factory(url);
      ws.onopen = () => {
        attempt.current = 0;
        setState((s) => ({ ...s, connection: "open" }));
      };
      ws.onmessage = (ev: MessageEvent) => {
        try {
          const msg = JSON.parse(ev.data as string);
          if (msg.type === "live") setState({ connection: "open", message: msg as LiveMessage, receivedAt: Date.now(), retryInMs: null });
        } catch {
          /* ignore malformed frame */
        }
      };
      ws.onclose = () => {
        if (disposed) return;
        const delay = Math.min(5000, 500 * 2 ** attempt.current++);
        setState((s) => ({ ...s, connection: "closed", retryInMs: delay }));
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
