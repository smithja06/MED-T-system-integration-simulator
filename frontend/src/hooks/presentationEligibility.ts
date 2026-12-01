import type { LiveMessage } from "../contracts/generated";
import type { Presentation } from "./usePresentation";

/**
 * Phase 2.5 presentation invariant (PUB-01 presentation identity).
 *
 * The freshness shown for the RENDERED frame is derived in one place from authoritative state. It is never stored
 * per event handler. A rendered frame may be labelled with the server's freshness only if ALL of these hold:
 *   1. the current connection is synchronised (an accepted live message on this connection);
 *   2. there is a latest accepted message (the authoritative server state);
 *   3. the rendered frame belongs to the authoritative session;
 *   4. no current-session publisher error is outstanding (content may be frozen).
 * Otherwise it is "stale" (or "none" when nothing is rendered). The label then uses the LATEST authoritative
 * freshness (e.g. EOF/pause applied to an older same-session frame), never the freshness the frame was decoded with.
 *
 * Complementary rule in usePresentation: an authoritative message for a DIFFERENT session clears the rendered frame
 * immediately, so a pending replacement can never make the previous session's frame eligible.
 */
export type DisplayFreshness = "live" | "paused" | "historical" | "none" | "stale";

export interface LinkState {
  synced: boolean;
  publisherError: boolean;
}

export function displayFreshness(presented: Presentation | null, latest: LiveMessage | null, link: LinkState): DisplayFreshness {
  if (!presented) return "none";
  if (!link.synced || !latest) return "stale";
  const renderedSession = presented.message.features?.session_id ?? null;
  if (renderedSession === null || renderedSession !== latest.status.session_id) return "stale";
  if (link.publisherError) return latest.freshness === "live" ? "stale" : latest.freshness;
  if (latest.freshness === "none") return "stale"; // authoritative "no frame" while a render lingers
  return latest.freshness;
}
