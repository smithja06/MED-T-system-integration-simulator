import { useEffect, useState } from "react";
import type { LiveMessage } from "../contracts/generated";
import { PatchInspector } from "../components/PatchInspector";
import { PerformancePanel } from "../components/PerformancePanel";
import { ViewCanvas, type Overlay } from "../components/ViewCanvas";
import { defaultDecoder, usePresentation, type ImageDecoder } from "../hooks/usePresentation";
import { displayFreshness } from "../hooks/presentationEligibility";

const COMP_STATUS: Record<string, string> = {
  no_history: "No previous frame",
  insufficient_features: "Insufficient ORB features / matches",
  estimation_failed: "Homography estimation failed",
  implausible: "Estimate rejected as implausible",
  invalid_transform: "Transform produced non-finite values",
};

interface Props {
  message: LiveMessage | null;
  /** Link state used by the presentation invariant (presentationEligibility.ts). */
  synced?: boolean;
  publisherError?: boolean;
  mirror: boolean;
  onGridMode: (m: "6x4" | "4x4") => void;
  decoder?: ImageDecoder;
}

export function LiveWorkspace({ message, mirror, onGridMode, decoder = defaultDecoder, synced = true, publisherError = false }: Props) {
  const { presented, pending } = usePresentation(message, decoder);
  const f = presented?.message.features ?? null;
  const [selected, setSelected] = useState<number | null>(null);
  const [overlay, setOverlay] = useState<Overlay>({ grid: true, ids: true, values: true, scale: "absolute" });

  useEffect(() => {
    if (f && selected != null && selected >= f.patches.length) setSelected(null);
  }, [f, selected]);

  const comp = f?.compensation;
  const compUnavailable = !f ? null
    : comp?.mode === "none" ? "Motion compensation disabled"
    : comp?.status !== "ok" ? `Compensation unavailable: ${COMP_STATUS[comp?.status ?? ""] ?? comp?.status}`
    : null;
  const flowUnavailable = f && !f.flow_interval ? `No flow: ${f.flow_reset_reason ?? "no previous frame"}` : null;
  const common = { presentation: presented, overlay, selected, onSelect: setSelected, mirror };
  const tog = (k: keyof Overlay) => setOverlay((o) => ({ ...o, [k]: !o[k] }));
  const freshness = displayFreshness(presented, message, { synced, publisherError });
  const staleReason = !synced ? "awaiting live link" : publisherError ? "publisher error" : "not the current session";
  const fi = f?.flow_interval;

  return (
    <div className="live">
      <div className="toolbar" data-testid="toolbar" data-frame-key={presented?.key ?? ""}>
        <div className="seg" role="group" aria-label="Grid mode">
          {(["6x4", "4x4"] as const).map((m) => (
            <button key={m} type="button" className={f?.grid_mode === m ? "on" : ""} aria-pressed={f?.grid_mode === m} onClick={() => onGridMode(m)}>
              {m === "6x4" ? "6×4 system" : "4×4 legacy"}
            </button>
          ))}
        </div>
        <span className="grid-badge" data-testid="grid-badge">Grid {f ? `${f.grid_rows}×${f.grid_cols} · ${f.patches.length} patches` : "—"}</span>
        <label className="check"><input type="checkbox" checked={overlay.grid} onChange={() => tog("grid")} /> Grid</label>
        <label className="check"><input type="checkbox" checked={overlay.ids} onChange={() => tog("ids")} /> Patch ids</label>
        <label className="check"><input type="checkbox" checked={overlay.values} onChange={() => tog("values")} /> Values</label>
        <label>Heatmap scale
          <select value={overlay.scale} onChange={(e) => setOverlay((o) => ({ ...o, scale: e.target.value as Overlay["scale"] }))}>
            <option value="absolute">Absolute (edge 0–1, motion 0–20 px)</option>
            <option value="frame_relative">Frame-relative (display only)</option>
          </select>
        </label>
        <span className={`pill fresh-${freshness}`} data-testid="freshness">
          {freshness === "live" ? "live frame" : freshness === "stale" ? `stale (${staleReason})` : freshness === "paused" ? "paused (frozen)" : freshness === "historical" ? "historical (session ended)" : "no frame"}
        </span>
        {pending && <span className="pill warn" data-testid="pending">decoding newer frame…</span>}
        {f && (
          <span className="mono small muted" data-testid="frame-label">
            session {f.session_id.slice(0, 8)} · frame #{f.frame_id} · rev {f.config_revision} · gen {f.continuity_generation} ·
            src {f.source_size.width}×{f.source_size.height} → {f.processed_size.width}×{f.processed_size.height}
            {fi ? ` · Δt ${(fi.dt_s * 1000).toFixed(1)} ms (${f.time_basis}) · capture gap ${fi.capture_frame_gap}` +
              (fi.source_frame_gap == null ? "" : ` · source gap ${fi.source_frame_gap}`) : ""}
          </span>
        )}
      </div>

      <div className="views">
        <ViewCanvas kind="original" title="Source frame" subtitle={mirror ? "displayed mirrored (presentation only)" : "processed resolution, canonical orientation"} {...common} />
        <ViewCanvas kind="gray" title="Preprocessed grayscale" subtitle="shared by both extractors" {...common} />
        <ViewCanvas kind="edges" title="Canny edges" subtitle={f ? `config rev ${f.config_revision}` : undefined} {...common} />
        <ViewCanvas kind="edge_heat" title="Edge density" subtitle="edge px / valid px" {...common} />
        <ViewCanvas kind="flow_raw" title="DIS optical flow" subtitle="raw vectors ×2" unavailable={flowUnavailable} {...common} />
        <ViewCanvas kind="motion_heat" title="DIS motion magnitude" subtitle="mean |flow| px / frame pair" unavailable={flowUnavailable} {...common} />
        <ViewCanvas kind="flow_comp" title="Compensated flow" badge="Experimental"
          subtitle={comp && comp.mode !== "none" ? `inliers ${comp.inliers ?? "—"}/${comp.good_matches ?? "—"} · ${f?.stage_ms.motion_compensation?.toFixed(1) ?? "—"} ms` : undefined}
          unavailable={compUnavailable} {...common} />
      </div>

      <div className="side-by-side">
        <PatchInspector f={f} frameKey={presented?.key ?? null} selected={selected} onSelect={setSelected} />
        <PerformancePanel perf={message?.performance ?? null} />
      </div>
    </div>
  );
}
