/** Imperative canvas rendering. Nothing here creates React elements per pixel, vector or patch.
 *
 * Coordinates (CV-01): all backend data (patch bounds, flow vectors) are in CANONICAL, unmirrored processed-image
 * pixels. `mirror` is a presentation transform only: x_display = W - x_canonical, dx_display = -dx. Patch ids
 * never change. `patchAt` maps a click back to canonical coordinates before hit-testing.
 */
import type { FeatureFrame, FlowVectors, PatchFeature } from "../contracts/generated";

export type HeatScale = "absolute" | "frame_relative";

// Viridis control points (perceptually uniform, colour-blind safe).
const VIRIDIS: [number, number, number][] = [
  [68, 1, 84], [59, 82, 139], [33, 145, 140], [94, 201, 98], [253, 231, 37],
];

export function viridis(t: number): string {
  const x = Math.min(1, Math.max(0, t)) * (VIRIDIS.length - 1);
  const i = Math.min(VIRIDIS.length - 2, Math.floor(x));
  const f = x - i;
  const [a, b] = [VIRIDIS[i], VIRIDIS[i + 1]];
  const c = a.map((v, k) => Math.round(v + (b[k] - v) * f));
  return `rgb(${c[0]},${c[1]},${c[2]})`;
}

/** Display rectangle of a canonical [x0,x1) span under optional mirroring. */
export function displayX(x0: number, x1: number, w: number, mirror: boolean): [number, number] {
  return mirror ? [w - x1, w - x0] : [x0, x1];
}

export function sizeCanvas(canvas: HTMLCanvasElement, w: number, h: number) {
  if (canvas.width !== w) canvas.width = w;
  if (canvas.height !== h) canvas.height = h;
}

export function drawImage(ctx: CanvasRenderingContext2D, img: CanvasImageSource | null, w: number, h: number,
                          dim = 1, mirror = false) {
  ctx.fillStyle = "#0b0f14";
  ctx.fillRect(0, 0, w, h);
  if (!img) return;
  ctx.save();
  ctx.globalAlpha = dim;
  if (mirror) ctx.setTransform(-1, 0, 0, 1, w, 0);
  ctx.drawImage(img, 0, 0, w, h);
  ctx.restore();
}

export type PatchValue = (p: PatchFeature) => number | null | undefined;

export function heatRange(patches: PatchFeature[], value: PatchValue, scale: HeatScale, absMax: number): [number, number] {
  if (scale === "absolute") return [0, absMax];
  const vals = patches.map(value).filter((v): v is number => v != null);
  if (!vals.length) return [0, 1];
  const lo = Math.min(...vals);
  const hi = Math.max(...vals);
  return hi > lo ? [lo, hi] : [lo, lo + 1e-9];
}

export function drawHeatmap(ctx: CanvasRenderingContext2D, f: FeatureFrame, value: PatchValue, range: [number, number],
                            mirror = false) {
  const [lo, hi] = range;
  const W = f.processed_size.width;
  for (const p of f.patches) {
    const b = p.bounds;
    const [x0, x1] = displayX(b.x0, b.x1, W, mirror);
    const w = x1 - x0;
    const h = b.y1 - b.y0;
    const v = value(p);
    if (v == null) {
      // unavailable: hatched grey, visibly different from a zero value
      ctx.save();
      ctx.beginPath();
      ctx.rect(x0, b.y0, w, h);
      ctx.clip();
      ctx.fillStyle = "rgba(51,58,70,0.9)";
      ctx.fillRect(x0, b.y0, w, h);
      ctx.strokeStyle = "rgba(148,163,184,0.35)";
      ctx.beginPath();
      for (let k = -h; k < w; k += 10) {
        ctx.moveTo(x0 + k, b.y0 + h);
        ctx.lineTo(x0 + k + h, b.y0);
      }
      ctx.stroke();
      ctx.restore();
      continue;
    }
    ctx.globalAlpha = 0.78;
    ctx.fillStyle = viridis((v - lo) / (hi - lo));
    ctx.fillRect(x0, b.y0, w, h);
    ctx.globalAlpha = 1;
  }
}

export function drawValues(ctx: CanvasRenderingContext2D, f: FeatureFrame, value: PatchValue, digits: number, mirror = false) {
  const W = f.processed_size.width;
  const fs = Math.max(9, Math.round(W / 30));
  ctx.font = `${fs}px ui-monospace, "Cascadia Mono", Consolas, monospace`;
  ctx.textAlign = "center";
  ctx.textBaseline = "middle";
  for (const p of f.patches) {
    const v = value(p);
    const [x0, x1] = displayX(p.bounds.x0, p.bounds.x1, W, mirror);
    const txt = v == null ? "n/a" : v.toFixed(digits);
    const x = (x0 + x1) / 2;
    const y = (p.bounds.y0 + p.bounds.y1) / 2;
    ctx.lineWidth = 3;
    ctx.strokeStyle = "rgba(0,0,0,0.75)";
    ctx.strokeText(txt, x, y);
    ctx.fillStyle = "#f1f5f9";
    ctx.fillText(txt, x, y);
  }
}

/** Transform one canonical vector [x, y, dx, dy] to display space. */
export function displayVector(x: number, y: number, dx: number, dy: number, w: number, mirror: boolean): [number, number, number, number] {
  return mirror ? [w - x, y, -dx, dy] : [x, y, dx, dy];
}

/** Reference DIS.py drawing: arrows scaled by FLOW_DISPLAY_SCALE=2, skipping |v|<0.5 or >30. */
export function drawFlow(ctx: CanvasRenderingContext2D, fv: FlowVectors | null | undefined, color: string, w: number,
                         mirror = false, scale = 2, minMag = 0.5, maxMag = 30) {
  if (!fv) return;
  const d = fv.data;
  ctx.strokeStyle = color;
  ctx.lineWidth = 1;
  ctx.beginPath();
  for (let i = 0; i + 3 < d.length; i += 4) {
    const [x, y, dx, dy] = displayVector(d[i], d[i + 1], d[i + 2], d[i + 3], w, mirror);
    const m = Math.hypot(dx, dy);
    if (m < minMag || m > maxMag) continue;
    const ex = x + dx * scale;
    const ey = y + dy * scale;
    ctx.moveTo(x, y);
    ctx.lineTo(ex, ey);
    const a = Math.atan2(dy, dx);
    const hl = Math.max(2, m * scale * 0.3);
    ctx.moveTo(ex, ey);
    ctx.lineTo(ex - hl * Math.cos(a - 0.5), ey - hl * Math.sin(a - 0.5));
    ctx.moveTo(ex, ey);
    ctx.lineTo(ex - hl * Math.cos(a + 0.5), ey - hl * Math.sin(a + 0.5));
  }
  ctx.stroke();
}

export function drawGrid(ctx: CanvasRenderingContext2D, f: FeatureFrame, showIds: boolean, selected: number | null,
                         mirror = false, showGrid = true) {
  const W = f.processed_size.width;
  ctx.strokeStyle = "rgba(226,232,240,0.55)";
  ctx.lineWidth = 1;
  if (showGrid) {
    for (const p of f.patches) {
      const [x0, x1] = displayX(p.bounds.x0, p.bounds.x1, W, mirror);
      ctx.strokeRect(x0 + 0.5, p.bounds.y0 + 0.5, x1 - x0 - 1, p.bounds.y1 - p.bounds.y0 - 1);
    }
  }
  if (showGrid && showIds) {
    const fs = Math.max(8, Math.round(W / 36));
    ctx.font = `${fs}px ui-monospace, "Cascadia Mono", Consolas, monospace`;
    ctx.textAlign = "left";
    ctx.textBaseline = "top";
    for (const p of f.patches) {
      const [x0] = displayX(p.bounds.x0, p.bounds.x1, W, mirror);
      ctx.fillStyle = "rgba(0,0,0,0.55)";
      ctx.fillRect(x0 + 2, p.bounds.y0 + 2, fs * 1.6, fs + 2);
      ctx.fillStyle = "#7dd3fc";
      ctx.fillText(String(p.patch_id), x0 + 4, p.bounds.y0 + 3);
    }
  }
  if (selected != null) {
    const p = f.patches.find((q) => q.patch_id === selected);
    if (p) {
      const [x0, x1] = displayX(p.bounds.x0, p.bounds.x1, W, mirror);
      ctx.strokeStyle = "#2dd4bf";
      ctx.lineWidth = 3;
      ctx.strokeRect(x0 + 1.5, p.bounds.y0 + 1.5, x1 - x0 - 3, p.bounds.y1 - p.bounds.y0 - 3);
    }
  }
}

/** Map a click in CSS pixels to a canonical patch id using the frame's real patch bounds. */
export function patchAtPoint(f: FeatureFrame, xDisplay: number, y: number, mirror: boolean): number | null {
  const x = mirror ? f.processed_size.width - xDisplay : xDisplay;
  const p = f.patches.find((q) => x >= q.bounds.x0 && x < q.bounds.x1 && y >= q.bounds.y0 && y < q.bounds.y1);
  return p ? p.patch_id : null;
}

export function patchAt(f: FeatureFrame, canvas: HTMLCanvasElement, clientX: number, clientY: number, mirror = false): number | null {
  const r = canvas.getBoundingClientRect();
  if (!r.width || !r.height) return null;
  const x = ((clientX - r.left) / r.width) * f.processed_size.width;
  const y = ((clientY - r.top) / r.height) * f.processed_size.height;
  return patchAtPoint(f, x, y, mirror);
}
