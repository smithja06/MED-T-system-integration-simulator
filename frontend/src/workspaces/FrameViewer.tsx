/**
 * ADR-0017: frame-by-frame review of a run's per-frame record. The image is the input frame rebuilt on the host from
 * the recorded source index and checked against the run's fingerprint; values, timings and usage are what the run
 * recorded. External container samples are shown at their own times and associated with the nearest frame (never
 * interpolated).
 */
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { ApiError, api, exportUrls } from "../api/client";
import type { FrameDetail, FrameSummary } from "../contracts/perf";

const FRAME = "#0ea5e9"; // per-frame reading (line)        validated pair (dark surface): both pass CVD and
const SAMPLE = "#ec4899"; // external container sample (dots)  normal-vision separation; line vs dot is a second cue
const STAGE_ORDER = ["acquire", "preprocess", "resize", "grayscale", "edge_density", "canny", "edge_aggregation", "flow",
  "dis", "flow_aggregation", "compensation", "classify", "export", "encode"];
const SPEEDS = [0.25, 0.5, 1, 2];
const fmt = (x: number | null | undefined, d = 2, u = "") => (x == null ? "—" : `${x.toFixed(d)}${u ? ` ${u}` : ""}`);

interface Strip { key: string; label: string; unit: string; frame: (number | null)[]; frameLabel: string;
  samples?: (number | null)[]; d: number }

function nearestIndex(ts: number[], t: number): number {
  let lo = 0, hi = ts.length - 1;
  while (lo < hi) {
    const mid = (lo + hi) >> 1;
    if (ts[mid] < t) lo = mid + 1; else hi = mid;
  }
  return lo > 0 && Math.abs(ts[lo - 1] - t) <= Math.abs(ts[lo] - t) ? lo - 1 : lo;
}

function Timeline({ sum, index, onSeek }: { sum: FrameSummary; index: number; onSeek: (i: number) => void }) {
  const s = sum.series;
  const t0 = s.t[0] ?? 0, t1 = Math.max(t0 + 1e-6, s.t[s.t.length - 1] ?? 1);
  const x = (t: number) => ((t - t0) / (t1 - t0)) * 1000;
  const cg = s.cg_cpu_w.some((v) => v != null);
  const win = `${(sum.cpu_window_s * 1000).toFixed(0)} ms`;
  const strips: Strip[] = [
    { key: "ms", label: "Processing time per frame", unit: "ms", frame: s.total_ms, frameLabel: "per frame", d: 1 },
    { key: "cpu", label: "CPU", unit: "cores", frame: cg ? s.cg_cpu_w : s.proc_cpu_w,
      frameLabel: cg ? `per frame: container cgroup, ${win} ending at the frame` : `per frame: process, ${win} ending at the frame`,
      samples: sum.samples.map((p) => p.cpu), d: 2 },
    { key: "mem", label: "Memory", unit: "MiB", frame: s.cg_mem_mib.some((v) => v != null) ? s.cg_mem_mib : s.rss_mib,
      frameLabel: s.cg_mem_mib.some((v) => v != null) ? "per frame (container cgroup)" : "per frame (process RSS)",
      samples: sum.samples.map((p) => p.memory_mib), d: 1 },
  ];
  const warmEnd = s.t.find((_, i) => s.m[i]);
  const ref = useRef<SVGSVGElement[]>([]);
  const seek = (e: React.MouseEvent<SVGSVGElement>) => {
    const r = e.currentTarget.getBoundingClientRect();
    onSeek(nearestIndex(s.t, t0 + ((e.clientX - r.left) / r.width) * (t1 - t0)));
  };
  const cur = s.t[index] ?? t0;
  return (
    <div className="fv-timeline" data-testid="fv-timeline">
      {strips.map((st, k) => {
        const fv = st.frame.filter((v): v is number => v != null);
        // scale: samples inside the frames' time range only, and a robust top (99th percentile) so one start-up
        // spike does not flatten the run; values above it are drawn clamped at the top with a marker
        const sv = (st.samples ?? []).filter((v, i): v is number => v != null && sum.samples[i].t >= t0 && sum.samples[i].t <= t1);
        const all = [...fv, ...sv].sort((a, b) => a - b);
        const p99 = all.length ? all[Math.min(all.length - 1, Math.floor(all.length * 0.99))] : 0;
        const max = Math.max(1e-9, p99) * 1.15;
        const y = (v: number) => 56 - (Math.min(v, max) / max) * 52;
        let path = "";
        st.frame.forEach((v, i) => { if (v != null && s.k[i] === "f") path += `${path ? "L" : "M"}${x(s.t[i]).toFixed(1)},${y(v).toFixed(1)}`; });
        const curVal = st.frame[index];
        return (
          <div className="fv-strip" key={st.key}>
            <div className="fv-strip-head">
              <span>{st.label} <span className="muted">({st.unit}, axis top {max.toFixed(st.d)}{all.length && all[all.length - 1] > max
                ? `; higher values clamped (peak ${all[all.length - 1].toFixed(st.d)})` : ""})</span></span>
              <span className="fv-legend">
                <span><i style={{ background: FRAME }} className="fv-key-line" />{st.frameLabel}</span>
                {st.samples && sv.length > 0 && <span><i style={{ background: SAMPLE }} className="fv-key-dot" />external sample</span>}
                <span className="mono">{fmt(curVal, st.d, st.unit)}</span>
              </span>
            </div>
            <svg ref={(el) => { if (el) ref.current[k] = el; }} viewBox="0 0 1000 60" preserveAspectRatio="none" onClick={seek}
              role="img" aria-label={`${st.label} over the run; click to go to a frame`} data-testid={`fv-strip-${st.key}`}>
              {warmEnd != null && warmEnd > t0 && <rect x={0} y={0} width={x(warmEnd)} height={60} className="fv-warm" />}
              <line x1={0} y1={56} x2={1000} y2={56} className="fv-axis" />
              {st.key === "ms" && s.k.map((k2, i) => (k2 === "s"
                ? <line key={i} x1={x(s.t[i])} x2={x(s.t[i])} y1={56} y2={60} className="fv-superseded" /> : null))}
              {st.samples && sum.samples.map((p, i) => (st.samples![i] == null || p.t < t0 || p.t > t1 ? null
                : <circle key={i} cx={x(p.t)} cy={y(st.samples![i]!)} r={3} fill={SAMPLE} stroke="var(--surface-2)"
                  strokeWidth={2} vectorEffect="non-scaling-stroke"><title>{`external sample at ${p.t.toFixed(2)} s: ${st.samples![i]!.toFixed(st.d)} ${st.unit}`}</title></circle>))}
              {st.frame.map((v, i) => (v != null && v > max && s.k[i] === "f"
                ? <line key={`c${i}`} x1={x(s.t[i])} x2={x(s.t[i])} y1={0} y2={4} className="fv-clamped" /> : null))}
              {path && <path d={path} fill="none" stroke={FRAME} strokeWidth={2} vectorEffect="non-scaling-stroke" strokeLinejoin="round" />}
              <line x1={x(cur)} x2={x(cur)} y1={0} y2={60} className="fv-cursor" />
            </svg>
          </div>
        );
      })}
      <div className="fv-axis-labels small muted"><span>{t0.toFixed(1)} s</span>
        <span>{warmEnd != null && warmEnd > t0 ? "shaded: warm-up · " : ""}ticks under the first strip: superseded frames · time from input open</span>
        <span>{t1.toFixed(1)} s</span></div>
    </div>
  );
}

function FrameImage({ runId, index, detail, overlay }: { runId: string; index: number; detail: FrameDetail | null;
  overlay: boolean }) {
  const [img, setImg] = useState<{ url: string; verified: string; note: string; i: number } | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const busy = useRef(false);
  const want = useRef(index);
  want.current = index;
  const load = useCallback(async (i: number) => {
    if (busy.current) return;
    busy.current = true;
    try {
      const r = await fetch(exportUrls.frameImage(runId, i));
      if (!r.ok) {
        const b = await r.json().catch(() => ({}));
        setErr((b.detail && (b.detail.note ?? JSON.stringify(b.detail))) || r.statusText);
        setImg(null);
      } else {
        const url = URL.createObjectURL(await r.blob());
        setImg((old) => { if (old) URL.revokeObjectURL(old.url); return { url, i, verified: r.headers.get("X-Frame-Verified") ?? "unknown",
          note: r.headers.get("X-Frame-Note") ?? "" }; });
        setErr(null);
      }
    } finally {
      busy.current = false;
      if (want.current !== i) void load(want.current); // skip intermediate frames while playing
    }
  }, [runId]);
  useEffect(() => { void load(index); }, [index, load]);
  const line = detail?.line;
  const g = detail?.grid;
  const showOverlay = overlay && line && g && line.k === "f" && img && img.i === index;
  return (
    <div className="fv-image" data-testid="fv-image">
      {img ? <div className="fv-imgwrap">
        <img src={img.url} alt={`input frame ${img.i} rebuilt on the host`} data-testid="fv-img" />
        {showOverlay && (
          <svg className="fv-overlay" viewBox={`0 0 ${g.cols} ${g.rows}`} preserveAspectRatio="none" data-testid="fv-overlay">
            {Array.from({ length: g.rows * g.cols }, (_, pid) => {
              const r = Math.floor(pid / g.cols), c = pid % g.cols;
              const j = line.pid?.indexOf(pid) ?? -1;
              const state = j >= 0 ? line.s?.[j] : undefined;
              return (
                <g key={pid}>
                  <rect x={c} y={r} width={1} height={1} className={`fv-cell${state ? " on" : ""}`} />
                  <text x={c + 0.06} y={r + 0.22} className="fv-cell-id">{pid}</text>
                  <text x={c + 0.5} y={r + 0.62} className="fv-cell-cat" textAnchor="middle">
                    {j >= 0 ? (line.cat?.[j] ?? "no category").replace(/_/g, " ") : ""}</text>
                  <text x={c + 0.5} y={r + 0.88} className="fv-cell-state" textAnchor="middle">{state != null ? `state ${state}` : ""}</text>
                </g>);
            })}
          </svg>)}
      </div> : <div className="fv-noimg muted small">{err ?? "loading…"}</div>}
      <div className="small" data-testid="fv-verified">
        {img && img.i === index ? (
          <span className={img.verified === "verified" ? "res-accepted" : "res-rejected"}>
            {img.verified === "verified" ? "✓ verified" : img.verified === "mismatch" ? "✗ NOT verified" : img.verified}
          </span>) : err ? <span className="res-rejected">image unavailable</span> : <span className="muted">loading…</span>}
        <span className="muted"> · {img?.note || err || ""}</span>
      </div>
    </div>
  );
}

export function FrameViewer({ runId, onClose }: { runId: string; onClose: () => void }) {
  const [sum, setSum] = useState<FrameSummary | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [index, setIndex] = useState(0);
  const [detail, setDetail] = useState<FrameDetail | null>(null);
  const [playing, setPlaying] = useState(false);
  const [speed, setSpeed] = useState(1);
  const [overlay, setOverlay] = useState(true);
  useEffect(() => {
    setSum(null); setErr(null); setIndex(0); setPlaying(false);
    api.frames(runId).then(setSum).catch((e) => setErr(e instanceof ApiError ? e.message : String(e)));
  }, [runId]);
  useEffect(() => {
    if (!sum) return;
    let live = true;
    api.frame(runId, index).then((d) => { if (live) setDetail(d); }).catch((e) => setErr(String(e)));
    return () => { live = false; };
  }, [runId, index, sum]);
  const n = sum?.count ?? 0;
  // play at the run's recorded pace (time between frames), scaled by the speed
  useEffect(() => {
    if (!playing || !sum) return;
    if (index >= n - 1) { setPlaying(false); return; }
    const dt = Math.max(0.01, (sum.series.t[index + 1] - sum.series.t[index]) / speed);
    const h = window.setTimeout(() => setIndex((i) => Math.min(n - 1, i + 1)), dt * 1000);
    return () => window.clearTimeout(h);
  }, [playing, index, sum, speed, n]);
  const slowest = useMemo(() => {
    if (!sum) return 0;
    let b = 0;
    sum.series.total_ms.forEach((v, i) => { if (v != null && v > (sum.series.total_ms[b] ?? -1)) b = i; });
    return b;
  }, [sum]);
  const nextSuperseded = sum ? sum.series.k.findIndex((k, i) => i > index && k === "s") : -1;
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.target as HTMLElement)?.tagName === "INPUT" || (e.target as HTMLElement)?.tagName === "SELECT") return;
      if (e.key === "ArrowRight") { setPlaying(false); setIndex((i) => Math.min(n - 1, i + 1)); }
      if (e.key === "ArrowLeft") { setPlaying(false); setIndex((i) => Math.max(0, i - 1)); }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [n]);

  if (err && !sum) return <section className="panel" data-testid="frame-viewer"><h2>Frames <button type="button" className="link" onClick={onClose}>close</button></h2>
    <p className="res-rejected" data-testid="fv-error">{err}</p></section>;
  if (!sum) return <section className="panel" data-testid="frame-viewer"><p className="muted">Loading frames…</p></section>;
  const h = sum.header;
  const line = detail?.line;
  const u = detail?.usage;
  const ns = detail?.nearest_sample;
  const stages = line?.ms ? Object.entries(line.ms).filter(([k]) => k !== "total" && k !== "capture_to_done" && k !== "wait_in_slot")
    .sort((a, b) => (STAGE_ORDER.indexOf(a[0]) + 99 * +(STAGE_ORDER.indexOf(a[0]) < 0)) - (STAGE_ORDER.indexOf(b[0]) + 99 * +(STAGE_ORDER.indexOf(b[0]) < 0))) : [];
  const stageMax = Math.max(1e-9, ...stages.map(([, v]) => v));
  const cgAvail = !!h.usage_sources.cgroup;
  return (
    <section className="panel contained" data-testid="frame-viewer">
      <h2>Frames · {h.name} <span className="tag tag-measured">recorded by the run · images rebuilt and verified on this host</span>
        <button type="button" className="link" onClick={onClose} data-testid="fv-close">close</button></h2>
      <p className="muted small">
        {h.benchmark_mode} · {h.input.kind}{h.input.file ? ` ${h.input.file}` : ""} · grid {h.grid.rows}×{h.grid.cols} ·{" "}
        <span data-testid="fv-count">{sum.end.frames ?? 0} frames logged</span>
        {sum.end.superseded ? ` · ${sum.end.superseded} superseded` : ""}
        {sum.end.not_logged_after_cap ? ` · ${sum.end.not_logged_after_cap} after the ${h.max_s / 60} min cap not logged (summary only)` : ""}
        {sum.end.dropped_queue_full ? ` · ${sum.end.dropped_queue_full} lines dropped (writer queue full)` : ""}
        {" "}· usage per frame from {cgAvail ? "the container's own cgroup" : "the workload process"}; {sum.alignment.note}
      </p>
      <Timeline sum={sum} index={index} onSeek={(i) => { setPlaying(false); setIndex(i); }} />
      <div className="fv-controls" data-testid="fv-controls">
        <button type="button" onClick={() => { setPlaying(false); setIndex(0); }} title="first frame">⏮</button>
        <button type="button" onClick={() => { setPlaying(false); setIndex((i) => Math.max(0, i - 1)); }} data-testid="fv-prev" title="previous frame (←)">◀</button>
        <button type="button" onClick={() => setPlaying((p) => !p)} data-testid="fv-play">{playing ? "Pause" : "Play"}</button>
        <button type="button" onClick={() => { setPlaying(false); setIndex((i) => Math.min(n - 1, i + 1)); }} data-testid="fv-next" title="next frame (→)">▶</button>
        <button type="button" onClick={() => { setPlaying(false); setIndex(n - 1); }} title="last frame">⏭</button>
        <input type="range" min={0} max={Math.max(0, n - 1)} value={index} aria-label="frame"
          onChange={(e) => { setPlaying(false); setIndex(Number(e.target.value)); }} data-testid="fv-slider" />
        <span className="mono small" data-testid="fv-position">{index + 1} / {n}</span>
        <label className="small">speed <select value={speed} onChange={(e) => setSpeed(Number(e.target.value))}>
          {SPEEDS.map((s) => <option key={s} value={s}>{s}×</option>)}</select></label>
        <button type="button" className="link" onClick={() => { setPlaying(false); setIndex(slowest); }} data-testid="fv-slowest">slowest frame</button>
        <button type="button" className="link" disabled={nextSuperseded < 0} onClick={() => { setPlaying(false); setIndex(nextSuperseded); }}>next superseded</button>
        <label className="small"><input type="checkbox" checked={overlay} onChange={(e) => setOverlay(e.target.checked)} /> overlay</label>
      </div>
      <div className="fv-body">
        <FrameImage runId={runId} index={index} detail={detail && detail.index === index ? detail : null} overlay={overlay} />
        <div className="fv-details" data-testid="fv-details">
          {line && detail?.index === index ? <>
            <table><tbody>
              <tr><th>Frame</th><td className="mono" data-testid="fv-fid">id {line.fid} · source index {line.src} · source time {line.st.toFixed(3)} s</td></tr>
              <tr><th>Status</th><td data-testid="fv-status">{line.k === "s" ? <span className="res-incomplete">superseded (replaced by a newer frame before processing)</span>
                : <>completed · {line.m ? "measured" : "warm-up"} · at {line.t.toFixed(3)} s</>}</td></tr>
              {line.k === "f" && <tr><th>Command</th><td>{line.s ? <span className="res-accepted">actionable</span> : <span className="res-incomplete">not actionable</span>}
                {line.why ? <span className="muted small"> · {line.why}</span> : null}{line.fr ? <span className="muted small"> · flow reset: {line.fr}</span> : null}</td></tr>}
            </tbody></table>
            {line.k === "f" && <>
              <h3 className="small">Stage timings <span className="muted">(total <span className="mono" data-testid="fv-total">{fmt(line.ms?.total, 3, "ms")}</span>)</span></h3>
              <div className="fv-bars" data-testid="fv-stages">
                {stages.map(([k, v]) => (
                  <div key={k} className="fv-bar"><span className="fv-bar-k">{k.replace(/_/g, " ")}</span>
                    <span className="fv-bar-track"><span className="fv-bar-fill" style={{ width: `${(v / stageMax) * 100}%` }} /></span>
                    <span className="mono fv-bar-v">{v.toFixed(3)} ms</span></div>))}
                {line.ms?.capture_to_done != null && <p className="muted small">capture → done {line.ms.capture_to_done.toFixed(2)} ms
                  (waited {fmt(line.ms.wait_in_slot, 2, "ms")} in the latest-frame slot)</p>}
              </div>
              <h3 className="small">Usage at this frame</h3>
              <table data-testid="fv-usage"><tbody>
                <tr><th>CPU</th><td className="mono" data-testid="fv-cpu">{cgAvail ? `${fmt(u?.cg_cpu_w, 2, "cores")} container (cgroup)` : `${fmt(u?.proc_cpu_w, 2, "cores")} process`}
                  <span className="muted"> over the {fmt(u?.window_s != null ? u.window_s * 1000 : null, 0, "ms")} ending at this frame</span>
                  <br />{cgAvail ? fmt(u?.cg_cpu, 2, "cores") : fmt(u?.proc_cpu, 2, "cores")}
                  <span className="muted"> over the {fmt(u?.interval_s != null ? u.interval_s * 1000 : null, 1, "ms")} since the previous frame
                    {cgAvail ? "" : " (process CPU time is coarse on Windows: ~15.6 ms steps)"}</span></td></tr>
                <tr><th>Memory</th><td className="mono">{cgAvail ? `${fmt(u?.cg_mem_mib, 1, "MiB")} container (cgroup) · ` : ""}{fmt(u?.rss_mib, 1, "MiB")} process RSS</td></tr>
                <tr><th>Nearest external sample</th><td className="mono" data-testid="fv-sample">{ns
                  ? <>{fmt(ns.cpu, 2, "cores")} · {fmt(ns.memory_mib, 1, "MiB")}{ns.throttled_fraction != null ? ` · throttled ${(ns.throttled_fraction * 100).toFixed(1)} %` : ""}
                    <span className="muted"> · sample #{ns.index}, {ns.dt_s >= 0 ? "+" : ""}{(ns.dt_s * 1000).toFixed(0)} ms from this frame</span></>
                  : <span className="muted">none (local run: no container monitor)</span>}</td></tr>
              </tbody></table>
              <h3 className="small">Patches</h3>
              <div className="x-scroll"><table className="fv-patches" data-testid="fv-patches"><thead>
                <tr><th>patch</th><th>edge density</th><th>motion px</th><th>category</th><th>state</th></tr></thead>
                <tbody>{(line.pid ?? []).map((pid, j) => (
                  <tr key={pid}><td>{pid}</td><td>{fmt(line.ed?.[j], 4)}</td><td>{fmt(line.mo?.[j], 3)}</td>
                    <td>{line.cat?.[j] ?? "—"}</td><td>{line.s?.[j] ?? "—"}</td></tr>))}</tbody></table></div>
              <h3 className="small">V1 packet {line.wid != null ? <span className="muted">(wire frame id {line.wid})</span> : null}</h3>
              <pre className="mono small trace wrap" data-testid="fv-wire">{line.wire ?? "no packet (not actionable)"}</pre>
            </>}
          </> : <p className="muted">loading frame…</p>}
        </div>
      </div>
    </section>
  );
}
