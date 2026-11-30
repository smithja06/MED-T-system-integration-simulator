import { useEffect, useRef } from "react";
import type { FeatureFrame, FlowVectors } from "../contracts/generated";
import {
  drawFlow, drawGrid, drawHeatmap, drawImage, drawValues, heatRange, patchAt, sizeCanvas,
  type HeatScale, type PatchValue,
} from "../visualization/draw";

export interface DecodedImages {
  frameId: number;
  original: HTMLImageElement | null;
  gray: HTMLImageElement | null;
  edges: HTMLImageElement | null;
}

export type ViewKind = "original" | "gray" | "edges" | "edge_heat" | "flow_raw" | "motion_heat" | "flow_comp";

export interface Overlay {
  grid: boolean;
  ids: boolean;
  values: boolean;
  scale: HeatScale;
}

interface Props {
  kind: ViewKind;
  title: string;
  subtitle?: string;
  features: FeatureFrame | null;
  images: DecodedImages | null;
  flow?: FlowVectors | null;
  overlay: Overlay;
  selected: number | null;
  onSelect: (id: number) => void;
  unavailable?: string | null;
  badge?: string;
}

const edgeValue: PatchValue = (p) => p.edge_density;
const motionValue: PatchValue = (p) => p.motion_raw_px;

/** One visualisation panel. All drawing is imperative on a single <canvas>. */
export function ViewCanvas(props: Props) {
  const { kind, features: f, images, flow, overlay, selected, unavailable } = props;
  const ref = useRef<HTMLCanvasElement>(null);

  useEffect(() => {
    const canvas = ref.current;
    if (!canvas || !f) return;
    const ctx = canvas.getContext("2d");
    if (!ctx) return;
    const w = f.processed_size.width;
    const h = f.processed_size.height;
    sizeCanvas(canvas, w, h);
    const img = kind === "original" ? images?.original : kind === "edges" ? images?.edges : images?.gray;
    const dim = kind === "flow_raw" || kind === "flow_comp" ? 0.55 : kind.endsWith("heat") ? 0.35 : 1;
    drawImage(ctx, img ?? null, w, h, dim);
    if (kind === "edge_heat" || kind === "motion_heat") {
      const value = kind === "edge_heat" ? edgeValue : motionValue;
      const absMax = kind === "edge_heat" ? 1 : f.normalization.motion_display_full_scale_px;
      drawHeatmap(ctx, f, value, heatRange(f.patches, value, overlay.scale, absMax));
      if (overlay.values) drawValues(ctx, f, value, kind === "edge_heat" ? 3 : 2);
    }
    if (kind === "flow_raw") drawFlow(ctx, flow, "#34d399");
    if (kind === "flow_comp") drawFlow(ctx, flow, "#60a5fa");
    if (overlay.grid) drawGrid(ctx, f, overlay.ids, selected);
    else if (selected != null) drawGrid(ctx, { ...f, patches: f.patches.filter((p) => p.patch_id === selected) }, false, selected);
  }, [kind, f, images, flow, overlay, selected]);

  const onClick = (e: React.MouseEvent<HTMLCanvasElement>) => {
    if (!f || !ref.current) return;
    const id = patchAt(f, ref.current, e.clientX, e.clientY);
    if (id != null) props.onSelect(id);
  };

  return (
    <figure className="view" data-testid={`view-${kind}`}>
      <figcaption>
        <span className="view-title">{props.title}</span>
        {props.badge && <span className="tag tag-exp">{props.badge}</span>}
        {props.subtitle && <span className="view-sub">{props.subtitle}</span>}
      </figcaption>
      <div className="view-body">
        {!f ? (
          <div className="placeholder">No frame yet</div>
        ) : unavailable ? (
          <div className="placeholder unavailable" data-testid={`unavailable-${kind}`}>{unavailable}</div>
        ) : (
          <canvas ref={ref} onClick={onClick} aria-label={props.title} />
        )}
      </div>
    </figure>
  );
}
