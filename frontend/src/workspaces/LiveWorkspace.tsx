import { useEffect, useState } from "react";
import type { LiveMessage } from "../contracts/generated";
import { PatchInspector } from "../components/PatchInspector";
import { PerformancePanel } from "../components/PerformancePanel";
import { ViewCanvas, type DecodedImages, type Overlay } from "../components/ViewCanvas";
import { decodeJpeg } from "../visualization/draw";

const COMP_STATUS: Record<string, string> = {
  no_history: "No previous frame",
  insufficient_features: "Insufficient ORB features / matches",
  estimation_failed: "Homography estimation failed",
  implausible: "Estimate rejected as implausible",
};

export function LiveWorkspace({ message, onGridMode }: { message: LiveMessage | null; onGridMode: (m: "6x4" | "4x4") => void }) {
  const f = message?.features ?? null;
  const [images, setImages] = useState<DecodedImages | null>(null);
  const [selected, setSelected] = useState<number | null>(null);
  const [overlay, setOverlay] = useState<Overlay>({ grid: true, ids: true, values: true, scale: "absolute" });

  useEffect(() => {
    if (!message?.features) return;
    const imgs = message.images ?? {};
    let cancelled = false;
    const dec = (k: string) => (imgs[k] ? decodeJpeg(imgs[k]).catch(() => null) : Promise.resolve(null));
    Promise.all([dec("original"), dec("gray"), dec("edges")]).then(([original, gray, edges]) => {
      if (!cancelled) setImages({ frameId: message.features!.frame_id, original, gray, edges });
    });
    return () => { cancelled = true; };
  }, [message]);

  useEffect(() => {
    if (f && selected != null && selected >= f.patches.length) setSelected(null);
  }, [f, selected]);

  const comp = f?.compensation;
  const compUnavailable = !f ? null
    : comp?.mode === "none" ? "Motion compensation disabled"
    : comp?.status !== "ok" ? `Compensation unavailable: ${COMP_STATUS[comp?.status ?? ""] ?? comp?.status}`
    : null;
  const flowUnavailable = f && !f.flow_interval ? `No flow: ${f.flow_reset_reason ?? "no previous frame"}` : null;
  const common = { features: f, images, overlay, selected, onSelect: setSelected };
  const tog = (k: keyof Overlay) => setOverlay((o) => ({ ...o, [k]: !o[k] }));

  return (
    <div className="live">
      <div className="toolbar" data-testid="toolbar">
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
        {f && (
          <span className="mono small muted">
            frame #{f.frame_id} · src {f.source_size.width}×{f.source_size.height} → {f.processed_size.width}×{f.processed_size.height}
            {f.flow_interval ? ` · Δt ${(f.flow_interval.dt_s * 1000).toFixed(1)} ms · gap ${f.flow_interval.frame_gap}` : ""}
          </span>
        )}
      </div>

      <div className="views">
        <ViewCanvas kind="original" title="Source frame" subtitle="processed resolution, unmirrored" {...common} />
        <ViewCanvas kind="gray" title="Preprocessed grayscale" subtitle="shared by both extractors" {...common} />
        <ViewCanvas kind="edges" title="Canny edges" subtitle={f ? `thresholds from config rev ${f.config_revision}` : undefined} {...common} />
        <ViewCanvas kind="edge_heat" title="Edge density" subtitle="edge px / valid px" {...common} />
        <ViewCanvas kind="flow_raw" title="DIS optical flow" subtitle="raw vectors ×2" flow={message?.flow_raw} unavailable={flowUnavailable} {...common} />
        <ViewCanvas kind="motion_heat" title="DIS motion magnitude" subtitle="mean |flow| px / frame pair" unavailable={flowUnavailable} {...common} />
        <ViewCanvas kind="flow_comp" title="Compensated flow" badge="Experimental" flow={message?.flow_comp}
          subtitle={comp && comp.mode !== "none" ? `inliers ${comp.inliers ?? "—"}/${comp.good_matches ?? "—"} · ${f?.stage_ms.motion_compensation?.toFixed(1) ?? "—"} ms` : undefined}
          unavailable={compUnavailable} {...common} />
      </div>

      <div className="side-by-side">
        <PatchInspector f={f} selected={selected} onSelect={setSelected} />
        <PerformancePanel perf={message?.performance ?? null} />
      </div>
    </div>
  );
}
