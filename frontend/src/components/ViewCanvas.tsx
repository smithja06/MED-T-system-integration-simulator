import { useEffect, useRef } from "react";
import type { FlowVectors } from "../contracts/generated";
import type { Presentation } from "../hooks/usePresentation";
import {
  drawFlow, drawGrid, drawHeatmap, drawImage, drawValues, heatRange, patchAt, sizeCanvas,
  type HeatScale, type PatchValue,
} from "../visualization/draw";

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
  /** One coherent frame: features, images and vectors all share the same identity (UI-01). */
  presentation: Presentation | null;
  overlay: Overlay;
  mirror: boolean;
  selected: number | null;
  onSelect: (id: number) => void;
  unavailable?: string | null;
  badge?: string;
}

const edgeValue: PatchValue = (p) => p.edge_density;
const motionValue: PatchValue = (p) => p.motion_raw_px;

/** One visualisation panel. All drawing is imperative on a single <canvas>. */
export function ViewCanvas(props: Props) {
  const { kind, presentation, overlay, selected, unavailable, mirror } = props;
  const f = presentation?.message.features ?? null;
  const ref = useRef<HTMLCanvasElement>(null);

  useEffect(() => {
    const canvas = ref.current;
    if (!canvas || !f || !presentation) return;
    const ctx = canvas.getContext("2d");
    if (!ctx) return;
    const w = f.processed_size.width;
    const h = f.processed_size.height;
    sizeCanvas(canvas, w, h);
    const imgs = presentation.images;
    const img = kind === "original" ? imgs.original : kind === "edges" ? imgs.edges : imgs.gray;
    const dim = kind === "flow_raw" || kind === "flow_comp" ? 0.55 : kind.endsWith("heat") ? 0.35 : 1;
    drawImage(ctx, img ?? null, w, h, dim, mirror);
    if (kind === "edge_heat" || kind === "motion_heat") {
      const value = kind === "edge_heat" ? edgeValue : motionValue;
      const absMax = kind === "edge_heat" ? 1 : f.normalization.motion_display_full_scale_px;
      drawHeatmap(ctx, f, value, heatRange(f.patches, value, overlay.scale, absMax), mirror);
      if (overlay.values) drawValues(ctx, f, value, kind === "edge_heat" ? 3 : 2, mirror);
    }
    const flows: FlowVectors | null | undefined = kind === "flow_raw" ? presentation.message.flow_raw
      : kind === "flow_comp" ? presentation.message.flow_comp : null;
    if (kind === "flow_raw") drawFlow(ctx, flows, "#34d399", w, mirror);
    if (kind === "flow_comp") drawFlow(ctx, flows, "#60a5fa", w, mirror);
    drawGrid(ctx, f, overlay.ids, selected, mirror, overlay.grid);
  }, [kind, f, presentation, overlay, selected, mirror]);

  const onClick = (e: React.MouseEvent<HTMLCanvasElement>) => {
    if (!f || !ref.current) return;
    const id = patchAt(f, ref.current, e.clientX, e.clientY, mirror);
    if (id != null) props.onSelect(id);
  };

  return (
    <figure className="view" data-testid={`view-${kind}`} data-frame-key={presentation?.key ?? ""}>
      <figcaption>
        <span className="view-title">{props.title}</span>
        {props.badge && <span className="tag tag-exp">{props.badge}</span>}
        {mirror && <span className="tag" title="Presentation only; patch ids and values are canonical (unmirrored)">mirrored view</span>}
        {props.subtitle && <span className="view-sub">{props.subtitle}</span>}
      </figcaption>
      <div className="view-body">
        {!f ? (
          <div className="placeholder" data-testid={`empty-${kind}`}>No frame</div>
        ) : unavailable ? (
          <div className="placeholder unavailable" data-testid={`unavailable-${kind}`}>{unavailable}</div>
        ) : (
          <canvas ref={ref} onClick={onClick} aria-label={props.title} data-frame-key={presentation?.key ?? ""} />
        )}
      </div>
    </figure>
  );
}
