import { useEffect, useRef, useState } from "react";
import type { LiveMessage } from "../contracts/generated";

/**
 * UI-01: atomic frame presentation.
 *
 * A "presentation" is one LiveMessage plus its decoded images. It is committed only when ALL of its images
 * have decoded, and only if no NEWER message has been committed meanwhile (monotonic arrival sequence).
 * Every view, overlay, inspector and toolbar reads from the same presentation, so pixels, patch bounds,
 * vectors and feature values always share one (session_id, frame_id, config_revision) identity.
 *
 * While the newest frame is still decoding, the previous coherent presentation stays visible and `pending`
 * is true. A message without features (stopped session, error) clears the presentation immediately.
 */

export type ImageDecoder = (b64: string) => Promise<CanvasImageSource>;

export const defaultDecoder: ImageDecoder = async (b64) => {
  const img = new Image();
  img.src = `data:image/jpeg;base64,${b64}`;
  await img.decode();
  return img;
};

export interface DecodedImages {
  original: CanvasImageSource | null;
  gray: CanvasImageSource | null;
  edges: CanvasImageSource | null;
}

export interface Presentation {
  key: string;
  message: LiveMessage;
  images: DecodedImages;
}

export function frameKey(m: LiveMessage | null | undefined): string | null {
  const f = m?.features;
  return f ? `${f.session_id}:${f.frame_id}:${f.config_revision}` : null;
}

const VIEWS = ["original", "gray", "edges"] as const;

export function usePresentation(message: LiveMessage | null, decoder: ImageDecoder = defaultDecoder) {
  const [presented, setPresented] = useState<Presentation | null>(null);
  const arrival = useRef(0); // sequence of messages that started decoding
  const committed = useRef(0); // sequence of the committed presentation
  const lastKey = useRef<string | null>(null);
  // Phase 2.3: newest message seen for lastKey, so a decode that completes after a status-only update (e.g. EOF)
  // commits with the latest freshness/status rather than the one it started with.
  const latestForKey = useRef<LiveMessage | null>(null);
  const renderedSession = useRef<string | null>(null); // session of the newest frame-bearing message

  useEffect(() => {
    const key = frameKey(message);
    if (!message || !key) {
      // stopped / no data: drop the presentation so stale (camera) imagery is not shown as live
      arrival.current += 1;
      committed.current = arrival.current;
      lastKey.current = null;
      renderedSession.current = null;
      setPresented(null);
      return;
    }
    if (key === lastKey.current) {
      latestForKey.current = message;
      // Same frame identity, possibly new status/freshness (e.g. video EOF: live -> historical, or pause).
      // Apply it without re-decoding. Only if the presented frame IS this frame (never relabel an older one).
      setPresented((p) => (p && p.key === key && (p.message.freshness !== message.freshness || p.message.status.state !== message.status.state)
        ? { ...p, message: { ...p.message, freshness: message.freshness, status: message.status } }
        : p));
      return;
    }
    // Phase 2.5: an authoritative message for a DIFFERENT session invalidates the rendered frame and every pending
    // decode at once. A pending replacement must never leave the previous session's pixels on screen.
    const newSession = message.features!.session_id;
    if (renderedSession.current !== null && renderedSession.current !== newSession) {
      committed.current = arrival.current;
      setPresented(null);
    }
    renderedSession.current = newSession;
    lastKey.current = key;
    latestForKey.current = message;
    const seq = ++arrival.current;
    const imgs = message.images ?? {};
    Promise.all(VIEWS.map((v) => (imgs[v] ? decoder(imgs[v]).catch(() => null) : Promise.resolve(null)))).then(
      ([original, gray, edges]) => {
        if (seq <= committed.current) return; // a newer frame (or a clear) was already committed
        committed.current = seq;
        const newest = lastKey.current === key && latestForKey.current ? latestForKey.current : message;
        const merged = newest === message ? message : { ...message, freshness: newest.freshness, status: newest.status };
        setPresented({ key, message: merged, images: { original, gray, edges } });
      },
    );
  }, [message, decoder]);

  const latestKey = frameKey(message);
  return { presented, pending: latestKey != null && presented?.key !== latestKey };
}
