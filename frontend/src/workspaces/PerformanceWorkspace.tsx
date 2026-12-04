/**
 * Phase 5A Performance Laboratory. Real backend data only: every value comes from /api/perf/live or a stored
 * experiment result; null is shown as "unavailable", never as zero. Desktop measurements, never CM4.
 */
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { ApiError, api, exportUrls } from "../api/client";
import type { StatSummary } from "../contracts/generated";
import type { Comparison, ExperimentRow, ExperimentSpec, ExperimentsStatus, PerfLive, SeriesPoint } from "../contracts/perf";
import { ConstrainedRuns } from "./ConstrainedRuns";

const NA = "unavailable";
const f = (x: number | null | undefined, d = 1) => (x == null ? NA : x.toFixed(d));
const fu = (x: number | null | undefined, unit: string, d = 0) => (x == null ? NA : `${x.toFixed(d)} ${unit}`);

function usePoll<T>(fn: () => Promise<T>, periodMs: number): [T | null, string | null, () => void] {
  const [data, setData] = useState<T | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const alive = useRef(true);
  const tick = useCallback(() => {
    fn().then((d) => { if (alive.current) { setData(d); setErr(null); } })
      .catch((e) => { if (alive.current) setErr(e instanceof Error ? e.message : String(e)); });
  }, [fn]);
  useEffect(() => {
    alive.current = true;
    tick();
    const t = setInterval(tick, periodMs);
    return () => { alive.current = false; clearInterval(t); };
  }, [tick, periodMs]);
  return [data, err, tick];
}

// ---------------------------------------------------------------------------------------------- A live cards
function Card({ label, value, unit, kind, title, testid }:
  { label: string; value: string; unit?: string; kind: "rolling" | "cumulative" | "sample" | "historical"; title?: string; testid?: string }) {
  return (
    <div className="metric" title={title} data-testid={testid}>
      <span className={`mv ${value === NA ? "na" : ""}`}>{value}{value !== NA && unit ? <span className="unit"> {unit}</span> : null}</span>
      <span className="ml">{label}</span>
      <span className="ml kind">{kind === "rolling" ? "rolling" : kind === "cumulative" ? "cumulative (session)"
        : kind === "historical" ? "historical (previous session)" : "latest sample"}</span>
    </div>
  );
}

function LiveCards({ live }: { live: PerfLive }) {
  const tp = live.vision.throughput;
  const fresh = live.live && tp && !tp.frozen;
  const acc = live.vision.accounting;
  const last = live.series[live.series.length - 1];
  const res = live.resources;
  const cc = live.comms?.counts;
  const hist = !!live.rolling_session && !live.rolling_session.current;  // 5A.1: never shown as current work
  return (
    <div className="metrics" data-testid="perf-cards">
      <Card label="capture" value={fresh ? f(tp!.capture_fps) : NA} unit="fps" kind="rolling" testid="card-capture" />
      <Card label="processing" value={fresh ? f(tp!.processing_fps) : NA} unit="fps" kind="rolling" testid="card-processing" />
      <Card label="processing (mean)" value={live.live ? f(live.vision.stage_ms.total?.mean, 2) : NA} unit="ms" kind="rolling" />
      <Card label="classification" value={f(last?.classification_hz)} unit="Hz" kind="rolling" />
      <Card label="send" value={f(last?.send_hz)} unit="Hz" kind="rolling" />
      <Card label="application" value={f(last?.apply_hz)} unit="Hz" kind="rolling" />
      <Card label="backend CPU" value={res?.available ? f(res.cpu_pct_one_cpu, 0) : NA} unit="% of 1 CPU" kind="sample"
        title={live.resources_note} testid="card-cpu" />
      <Card label="backend RSS" value={res?.available ? f(res.rss_mb, 0) : NA} unit="MiB" kind="sample" />
      <Card label="native RSS" value={f(res?.native_rss_mb ?? null, 0)} unit="MiB" kind="sample" title="medt_fw_host children (legacy profile only)" />
      <Card label="superseded" value={acc ? String(acc.superseded) : NA} kind="cumulative" />
      <Card label="packets acc / rej / drop" value={cc ? `${cc.accepted} / ${cc.rejected} / ${cc.dropped}` : NA} kind="cumulative" />
      <Card label="FIFO" value={live.comms?.fifo_bytes != null ? `${live.comms.fifo_bytes} / ${live.comms.fifo_capacity}` : NA} unit="B" kind="sample" />
      <Card label="virtual enqueue→applied" value={f(live.virtual.virtual_enqueue_to_applied.mean, 0)} unit="µs (virtual)"
        kind={hist ? "historical" : "rolling"} title={hist ? live.rolling_session?.note ?? undefined : undefined} testid="card-virtual" />
    </div>
  );
}

// ---------------------------------------------------------------------------------------------- B stage timing
const VISION_ROWS: [string, string, number][] = [
  ["acquire", "acquire", 0], ["preprocess", "preprocess", 0], ["resize", "resize", 1], ["grayscale", "grayscale", 1],
  ["edge_density", "edge density", 0], ["canny", "Canny", 1], ["edge_aggregation", "edge aggregation", 1],
  ["dis_flow", "DIS flow", 0], ["flow_aggregation", "motion aggregation", 0],
  ["motion_compensation", "motion compensation", 0], ["combined_strategy", "combined strategy", 0],
  ["jpeg_encode", "JPEG encode", 0], ["publish_serialize", "publish serialize", 0], ["total", "total vision", 0],
];

function StageTable({ live }: { live: PerfLive }) {
  const rows: { key: string; label: string; indent: number; s: StatSummary | undefined; unit: string }[] = [
    ...VISION_ROWS.map(([k, l, i]) => ({ key: k, label: l, indent: i, s: live.vision.stage_ms[k], unit: "ms" })),
    { key: "classify", label: "classify (incl. normalization)", indent: 0, s: live.classification.classify, unit: "ms" },
    { key: "export", label: "export", indent: 0, s: live.classification.export, unit: "ms" },
    { key: "packet_encode", label: "packet encode (V1+COBS)", indent: 0, s: live.comms?.packet_encode as unknown as StatSummary | undefined, unit: "ms" },
    { key: "motor_apply", label: "motor apply", indent: 0, s: live.motors.motor_apply, unit: "ms" },
    { key: "motor_advance", label: "motor advance", indent: 0, s: live.motors.motor_advance, unit: "ms" },
  ];
  const hist = !!live.rolling_session && !live.rolling_session.current;
  const SESSION_ROWS = ["classify", "export", "motor_apply", "motor_advance"];
  const maxMean = Math.max(1e-9, ...rows.filter((r) => r.key !== "total").map((r) => r.s?.mean ?? 0));
  return (
    <table data-testid="perf-stages">
      <thead><tr><th>stage (wall clock)</th><th>n</th><th>mean</th><th>p50</th><th>p95</th><th>p99</th><th>max</th><th style={{ width: "28%" }}>mean (relative)</th></tr></thead>
      <tbody>
        {rows.map((r) => {
          const s = r.s;
          const avail = s && s.count > 0;
          return (
            <tr key={r.key} className={avail ? "" : "dim"} title={live.definitions.metrics[r.key]?.what}>
              <td style={{ paddingLeft: 6 + r.indent * 14 }}>{r.label}
                {hist && SESSION_ROWS.includes(r.key) && avail && <span className="muted small"> (historical)</span>}</td>
              <td>{avail ? s!.count : 0}</td>
              {avail ? (["mean", "p50", "p95", "p99", "max"] as const).map((k) => <td key={k}>{f(s![k], 3)}</td>)
                : <td colSpan={5} className="muted">{NA}</td>}
              <td>{avail && r.key !== "total" && <div className="bar" style={{ width: `${Math.max(1, (s!.mean ?? 0) / maxMean * 100)}%` }} />}</td>
            </tr>
          );
        })}
      </tbody>
    </table>
  );
}

// ---------------------------------------------------------------------------------------------- C time series
function Spark({ points, field, label, unit, digits = 1 }:
  { points: SeriesPoint[]; field: keyof SeriesPoint; label: string; unit: string; digits?: number }) {
  const [hover, setHover] = useState<number | null>(null);
  const W = 300, H = 64, P = 4;
  const vals = points.map((p) => p[field] as number | null);
  const finite = vals.filter((v): v is number => v != null);
  const max = finite.length ? Math.max(...finite) : 1;
  const min = finite.length ? Math.min(0, ...finite) : 0;
  const n = Math.max(1, points.length - 1);
  const x = (i: number) => P + (i / n) * (W - 2 * P);
  const y = (v: number) => H - P - ((v - min) / (max - min || 1)) * (H - 2 * P);
  // nulls break the line (unavailable is a gap, not zero)
  const paths: string[] = [];
  const isolated: number[] = [];  // a run of one point has no line: drawn as a dot
  let cur = "", run = 0;
  const flush = (i: number) => { if (run > 1) paths.push(cur); else if (run === 1) isolated.push(i - 1); cur = ""; run = 0; };
  vals.forEach((v, i) => {
    if (v == null) { flush(i); return; }
    cur += `${cur ? "L" : "M"}${x(i).toFixed(1)},${y(v).toFixed(1)}`;
    run += 1;
  });
  flush(vals.length);
  const hv = hover != null ? vals[hover] : null;
  const latest = vals.length ? vals[vals.length - 1] : null;
  return (
    <div className="spark" data-testid={`spark-${String(field)}`}>
      <div className="spark-head"><span>{label}</span>
        <span className="mono">{hover != null
          ? `${f(hv, digits)}${hv != null ? ` ${unit}` : ""} · ${new Date(points[hover].t_wall * 1000).toLocaleTimeString()}`
          : `${f(latest, digits)}${latest != null ? ` ${unit}` : ""}`}</span></div>
      <svg viewBox={`0 0 ${W} ${H}`} preserveAspectRatio="none" role="img" aria-label={`${label} time series`}
        onMouseMove={(e) => {
          const r = e.currentTarget.getBoundingClientRect();
          const i = Math.round(((e.clientX - r.left) / r.width * W - P) / (W - 2 * P) * n);
          setHover(points.length ? Math.max(0, Math.min(points.length - 1, i)) : null);
        }} onMouseLeave={() => setHover(null)}>
        <line x1={P} x2={W - P} y1={H - P} y2={H - P} className="axis" />
        {paths.map((d, i) => <path key={i} d={d} className="line" />)}
        {isolated.map((i) => <circle key={`p${i}`} cx={x(i)} cy={y(vals[i]!)} r={2} className="pt" />)}
        {hover != null && <line x1={x(hover)} x2={x(hover)} y1={P} y2={H - P} className="cross" />}
        {hover != null && hv != null && <circle cx={x(hover)} cy={y(hv)} r={4} className="dot" />}
      </svg>
      <div className="spark-foot muted small mono">{finite.length ? `min ${f(Math.min(...finite), digits)} · max ${f(max, digits)}` : "no data"}</div>
    </div>
  );
}

function TimeSeries({ live }: { live: PerfLive }) {
  const pts = live.series;
  return (
    <>
      <div className="notice small">1 Hz samples, last {pts.length} s (bounded to 300). Gaps are unavailable values.
        {!live.live && pts.length > 0 && <strong> Historical: nothing is running; the series shows the last session(s).</strong>}</div>
      <div className="spark-grid">
        <Spark points={pts} field="processing_fps" label="processing" unit="fps" />
        <Spark points={pts} field="processing_total_ms" label="vision total (rolling mean)" unit="ms" digits={2} />
        <Spark points={pts} field="classification_hz" label="classification" unit="Hz" />
        <Spark points={pts} field="send_hz" label="send" unit="Hz" />
        <Spark points={pts} field="apply_hz" label="application" unit="Hz" />
        <Spark points={pts} field="cpu_pct_one_cpu" label="backend CPU" unit="% of 1 CPU" digits={0} />
        <Spark points={pts} field="rss_mb" label="backend RSS" unit="MiB" digits={0} />
        <Spark points={pts} field="fifo_bytes" label="UART FIFO" unit="B" digits={0} />
      </div>
    </>
  );
}

// ---------------------------------------------------------------------------------------------- D configuration
const SWEEPABLE: Record<string, { label: string; parse: (s: string) => unknown }> = {
  process_width: { label: "process width", parse: (s) => parseInt(s, 10) },
  strategy: { label: "strategy", parse: (s) => s.trim() },
  compensation: { label: "compensation", parse: (s) => s.trim() },
  profile: { label: "receiver profile", parse: (s) => s.trim() },
  send_hz: { label: "send rate (Hz)", parse: (s) => parseFloat(s) },
  dis_preset: { label: "DIS preset", parse: (s) => s.trim() },
  instrumentation: { label: "instrumentation", parse: (s) => s.trim() },
};

function ConfigForm({ st, videos, onRun, busy }:
  { st: ExperimentsStatus; videos: string[]; onRun: (runs: Partial<ExperimentSpec>[]) => void; busy: boolean }) {
  const [spec, setSpec] = useState<ExperimentSpec>(() => ({ ...st.defaults, name: "baseline" }));
  const [sweepField, setSweepField] = useState("");
  const [sweepValues, setSweepValues] = useState("");
  const set = <K extends keyof ExperimentSpec>(k: K, v: ExperimentSpec[K]) => setSpec((s) => ({ ...s, [k]: v }));
  const num = (k: keyof ExperimentSpec, step = 1, min?: number, max?: number) => (
    <input type="number" step={step} min={min} max={max} value={spec[k] as number}
      onChange={(e) => set(k, (e.target.value === "" ? 0 : Number(e.target.value)) as never)} data-testid={`exp-${String(k)}`} />
  );
  const sweepList = sweepField ? sweepValues.split(",").map((v) => v.trim()).filter(Boolean) : [];
  const runs = (): Partial<ExperimentSpec>[] => {
    const base: Partial<ExperimentSpec> = { ...spec };
    if (spec.source_kind !== "video") delete base.video_file;
    if (!sweepField || !sweepList.length) return [base];
    return sweepList.map((v) => ({ ...base, [sweepField]: SWEEPABLE[sweepField].parse(v), name: `${spec.name} · ${sweepField}=${v}` }));
  };
  const total = (spec.warmup_s + spec.measure_s) * Math.max(1, sweepList.length);
  return (
    <form className="config exp-form" onSubmit={(e) => { e.preventDefault(); onRun(runs()); }} data-testid="exp-form">
      <fieldset><legend>Run</legend>
        <label>Name <input value={spec.name} maxLength={80} onChange={(e) => set("name", e.target.value)} data-testid="exp-name" /></label>
        <div className="row3">
          <label>Warm-up (s) {num("warmup_s", 0.5, 0, 30)}</label>
          <label>Measure (s) {num("measure_s", 1, 1, 120)}</label>
          <label>Instrumentation
            <select value={spec.instrumentation} onChange={(e) => set("instrumentation", e.target.value as ExperimentSpec["instrumentation"])} data-testid="exp-instrumentation">
              <option value="full">full</option><option value="reduced">reduced (counters only)</option></select></label>
        </div>
      </fieldset>
      <fieldset><legend>Input</legend>
        <div className="row3">
          <label>Source
            <select value={spec.source_kind} onChange={(e) => set("source_kind", e.target.value as ExperimentSpec["source_kind"])} data-testid="exp-source">
              <option value="synthetic">synthetic (reproducible)</option>
              <option value="video" disabled={!videos.length}>recorded video (content hash)</option>
              <option value="webcam">webcam (NON-reproducible)</option></select></label>
          {spec.source_kind === "video" && <label>Video
            <select value={spec.video_file ?? ""} onChange={(e) => set("video_file", e.target.value)}>
              <option value="">select…</option>{videos.map((v) => <option key={v}>{v}</option>)}</select></label>}
          <label>Playback
            <select value={spec.playback} onChange={(e) => set("playback", e.target.value as ExperimentSpec["playback"])}>
              <option value="realtime">realtime</option><option value="every_frame">every frame</option></select></label>
        </div>
        {spec.source_kind === "webcam" && <p className="notice warn small">Live camera input is not reproducible; results are observational.</p>}
      </fieldset>
      <fieldset><legend>Vision</legend>
        <div className="row3">
          <label>Process width {num("process_width", 16, 64, 1920)}</label>
          <label>Canny low {num("canny_low", 1, 0, 1000)}</label>
          <label>Canny high {num("canny_high", 1, 1, 1000)}</label>
          <label>DIS preset <select value={spec.dis_preset} onChange={(e) => set("dis_preset", e.target.value)}>
            {["ultrafast", "fast", "medium"].map((p) => <option key={p}>{p}</option>)}</select></label>
          <label>Compensation <select value={spec.compensation} onChange={(e) => set("compensation", e.target.value as ExperimentSpec["compensation"])} data-testid="exp-compensation">
            <option value="none">off</option><option value="homography_orb">ORB homography</option></select></label>
        </div>
      </fieldset>
      <fieldset><legend>Classification · communications · motors</legend>
        <div className="row3">
          <label>Profile <select value={spec.profile} onChange={(e) => set("profile", e.target.value as ExperimentSpec["profile"])} data-testid="exp-profile">
            <option value="experimental24">6×4 experimental</option><option value="legacy16">4×4 native legacy</option></select></label>
          <label>Strategy <select value={spec.strategy} onChange={(e) => set("strategy", e.target.value)} data-testid="exp-strategy">
            {st.options.strategies.map((s) => <option key={s}>{s}</option>)}</select></label>
          <label>Send (Hz) {num("send_hz", 1, 1, 200)}</label>
          <label>Drop p {num("drop_probability", 0.01, 0, 1)}</label>
          <label>Corrupt p {num("corrupt_probability", 0.01, 0, 1)}</label>
          <label title="Limited until TD-13 is fixed">Truncate p (≤ {st.options.truncate_limit}) {num("truncate_probability", 0.01, 0, st.options.truncate_limit)}</label>
        </div>
      </fieldset>
      <fieldset><legend>Sequential sweep (one field; no Cartesian product)</legend>
        <div className="row3">
          <label>Field <select value={sweepField} onChange={(e) => setSweepField(e.target.value)} data-testid="exp-sweep-field">
            <option value="">none (single run)</option>
            {Object.entries(SWEEPABLE).map(([k, v]) => <option key={k} value={k}>{v.label}</option>)}</select></label>
          <label style={{ gridColumn: "span 2" }}>Values (comma separated)
            <input value={sweepValues} disabled={!sweepField} placeholder="e.g. 160, 320, 640" onChange={(e) => setSweepValues(e.target.value)} data-testid="exp-sweep-values" /></label>
        </div>
      </fieldset>
      <div className="actions">
        <button type="submit" className="primary" disabled={busy || (spec.source_kind === "video" && !spec.video_file) || sweepList.length > st.max_queue} data-testid="exp-run">
          {sweepList.length > 1 ? `Queue ${sweepList.length} runs` : "Run experiment"}</button>
        <span className="muted small">planned ≈ {total.toFixed(0)} s + start/stop · results stay local ({st.results_dir_name}/)</span>
      </div>
    </form>
  );
}

// ---------------------------------------------------------------------------------------------- E progress
function Progress({ st, onCancel }: { st: ExperimentsStatus; onCancel: () => void }) {
  const a = st.active;
  if (!a && !st.queue.length) return <p className="muted" data-testid="exp-idle">No experiment running.</p>;
  const total = a ? a.warmup_s + a.measure_s : 1;
  const done = !a ? 0 : a.phase === "warmup" ? Math.min(a.phase_elapsed_s, a.warmup_s)
    : a.phase === "measuring" ? a.warmup_s + a.measured_s : a.phase === "stopping" || a.phase === "restoring" || a.phase === "committed" ? total : 0;
  return (
    <div data-testid="exp-progress">
      {a && <>
        <div className="kv-grid compact">
          <div className="kv"><span className="k">experiment</span><span className="mono">{a.name} · {a.id}</span></div>
          <div className="kv"><span className="k">phase</span><span data-testid="exp-phase">{a.phase}{a.phase === "warmup" ? " (excluded from statistics)" : ""}</span></div>
          <div className="kv"><span className="k">measured</span><span className="mono">{a.measured_s.toFixed(1)} / {a.measure_s} s · {a.frames_measured} frames</span></div>
        </div>
        <div className="progress"><div style={{ width: `${Math.min(100, done / total * 100)}%` }} /></div>
      </>}
      {st.queue.length > 0 && <p className="muted small">Queued: {st.queue.map((q) => q.name).join(" → ")} (≤ {st.planned_remaining_s_upper} s planned)</p>}
      <button type="button" onClick={onCancel} data-testid="exp-cancel">Cancel {st.queue.length ? "run and queue" : "run"}</button>
    </div>
  );
}

// ---------------------------------------------------------------------------------------------- F history + H export
const STATUS_CLASS: Record<string, string> = { completed: "ok", incomplete: "warn", cancelled: "warn", failed: "err" };

function History({ rows, selected, toggle, onDelete, activeId }:
  { rows: ExperimentRow[]; selected: string[]; toggle: (id: string) => void; onDelete: (id: string) => void; activeId: string | null }) {
  if (!rows.length) return <p className="muted">No stored experiments yet.</p>;
  return (
    <div className="table-scroll">
      <table data-testid="exp-history">
        <thead><tr><th /><th>name</th><th>status</th><th>input</th><th>profile</th><th>width</th><th>strategy</th><th>comp.</th>
          <th>instr.</th><th>measured s</th><th>proc. fps</th><th>vision mean / p95 ms</th><th>apply Hz</th><th>CPU % (1 CPU)</th><th>peak RSS</th><th /></tr></thead>
        <tbody>
          {rows.map((r) => (
            <tr key={r.id} data-testid={`exp-row-${r.id}`} title={r.reason ?? r.id}>
              <td><input type="checkbox" checked={selected.includes(r.id)} onChange={() => toggle(r.id)} aria-label={`select ${r.name}`} /></td>
              <td>{r.name}</td>
              <td><span className={`flag ${STATUS_CLASS[r.status]}`} data-testid="exp-status">{r.status}</span></td>
              <td title={r.input_identity ?? ""}>{r.source_kind}</td><td>{r.profile}</td><td>{r.process_width}</td><td>{r.strategy}</td>
              <td>{r.compensation === "none" ? "off" : "on"}</td><td>{r.instrumentation}</td>
              <td>{f(r.elapsed_s, 1)}</td><td>{f(r.processing_fps, 1)}</td>
              <td>{f(r.processing_total_mean_ms, 2)} / {f(r.processing_total_p95_ms, 2)}</td>
              <td>{f(r.apply_hz, 1)}</td><td>{f(r.cpu_backend_pct_one_cpu, 0)}</td><td>{f(r.rss_peak_mb, 0)}</td>
              <td className="nowrap"><a href={exportUrls.json(r.id)} download>JSON</a>{" "}
                <button type="button" className="link" disabled={r.id === activeId} onClick={() => onDelete(r.id)}>delete</button></td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

// ---------------------------------------------------------------------------------------------- G comparison
function CompareView({ cmp }: { cmp: Comparison }) {
  const names = cmp.experiments.map((e) => e.name);
  const diff = cmp.conditions.filter((c) => !c.equal);
  return (
    <div data-testid="exp-compare">
      {cmp.warnings.length > 0 && <div className="banner warn" data-testid="exp-compare-warnings">{cmp.warnings.map((w) => <div key={w}>⚠ {w}</div>)}</div>}
      {diff.length > 0 && <p className="small">Differing conditions: {diff.map((c) => <span key={c.field} className="pill neutral">{c.field}: {c.values.map((v) => JSON.stringify(v)).join(" vs ")}</span>)}</p>}
      <div className="table-scroll">
        <table>
          <thead><tr><th>metric</th><th>unit</th>{names.map((n, i) => <th key={i}>{n}{i === 0 ? " (baseline)" : ""}</th>)}</tr></thead>
          <tbody>
            {cmp.metrics.map((m) => (
              <tr key={m.key} className={m.values.every((v) => v == null) ? "dim" : ""}>
                <td>{m.key}</td><td className="muted">{m.unit}</td>
                {m.values.map((v, i) => (
                  <td key={i}>{f(v, 3)}{i > 0 && m.diffs[i].abs != null && (
                    <span className="muted small"> ({m.diffs[i].abs! >= 0 ? "+" : ""}{m.diffs[i].abs!.toFixed(3)}{m.diffs[i].pct != null ? `, ${m.diffs[i].pct! >= 0 ? "+" : ""}${m.diffs[i].pct!.toFixed(1)}%` : ""})</span>)}</td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <p className="notice small">{cmp.note}</p>
    </div>
  );
}

// ---------------------------------------------------------------------------------------------- workspace
export function PerformanceWorkspace({ videos = [] }: { videos?: string[] }) {
  const liveFn = useCallback(() => api.perfLive(), []);
  const expFn = useCallback(() => api.experiments(), []);
  const [live, liveErr] = usePoll(liveFn, 1000);
  const [st, stErr, refresh] = usePoll(expFn, 1000);
  const [selected, setSelected] = useState<string[]>([]);
  const [cmp, setCmp] = useState<Comparison | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);

  const act = async (fn: () => Promise<unknown>) => {
    setError(null);
    try { await fn(); refresh(); } catch (e) { setError(e instanceof ApiError ? `${e.code}: ${e.message}` : String(e)); }
  };
  const run = (runs: Partial<ExperimentSpec>[]) => { setSubmitting(true); void act(() => api.runExperiments(runs)).finally(() => setSubmitting(false)); };
  const toggle = (id: string) => setSelected((s) => (s.includes(id) ? s.filter((x) => x !== id) : [...s, id]));
  const history = useMemo(() => st?.history ?? [], [st]);
  useEffect(() => { setSelected((s) => s.filter((id) => history.some((h) => h.id === id))); }, [history]);
  // 5A.1: chronological order from the backend's history (newest first), never by id; the baseline is the oldest
  // selected run (the backend's comparison orders by the same key)
  const ordered = useMemo(() => {
    const pos = new Map(history.map((h, i) => [h.id, i]));
    return [...selected].sort((a, b) => (pos.get(b) ?? -1) - (pos.get(a) ?? -1));
  }, [selected, history]);

  return (
    <div className="perf-ws">
      {(liveErr || stErr) && <div className="banner error" role="alert">Performance endpoints unavailable: {liveErr ?? stErr}</div>}
      {error && <div className="banner error" role="alert" data-testid="perf-error">{error}</div>}
      <section className="panel">
        <h2>Live performance
          <span className={`pill ${live?.live ? "fresh-live" : "fresh-historical"}`} data-testid="perf-live-state">{live ? (live.live ? "live" : "nothing running") : "…"}</span>
          <span className="tag tag-measured">desktop measured · not CM4</span>
          {live?.current.experiment_id && <span className="pill neutral mono">experiment {live.current.experiment_id}</span>}
          {live?.current.integrated_session && <span className="pill neutral mono" title="integrated session">{live.current.integrated_session.slice(0, 12)}</span>}
        </h2>
        {live ? <LiveCards live={live} /> : <p className="muted">Waiting for /api/perf/live…</p>}
        {live && <p className="muted small">Rolling = last {live.rolling_window_s} s. CPU: {live.resources_note}</p>}
      </section>

      <div className="side-by-side">
        <section className="panel"><h2>Stage timing <span className="muted small">rolling {live?.rolling_window_s ?? 10} s, wall clock</span></h2>
          {live && <StageTable live={live} />}
          {live && <p className="muted small" data-testid="perf-virtual">Virtual (comms clock, not wall): transport {fu(live.virtual.virtual_transport.mean, "µs")} ·
            receiver window {fu(live.virtual.virtual_receiver.mean, "µs")} (native legacy only) · enqueue→applied {fu(live.virtual.virtual_enqueue_to_applied.mean, "µs")}</p>}
        </section>
        <section className="panel"><h2>Time series</h2>{live && <TimeSeries live={live} />}</section>
      </div>

      <div className="side-by-side">
        <section className="panel"><h2>Experiment configuration</h2>
          {st ? <ConfigForm st={st} videos={videos} onRun={run} busy={submitting} /> : <p className="muted">Loading…</p>}
        </section>
        <section className="panel"><h2>Controls and progress</h2>
          {st && <Progress st={st} onCancel={() => void act(() => api.cancelExperiments())} />}
          <p className="notice small">One experiment at a time. While it runs it owns the integrated session: manual
            vision, communications and integrated controls are refused. Warm-up is excluded; rates use the actual
            measured time; cancelled or failed runs are never reported as completed.</p>
        </section>
      </div>

      <section className="panel"><h2>Experiment history <span className="muted small">{history.length} stored · select two or more to compare or export</span></h2>
        <History rows={history} selected={selected} toggle={toggle} activeId={st?.active?.id ?? null}
          onDelete={(id) => void act(() => api.deleteExperiment(id))} />
        <div className="actions">
          <button type="button" disabled={ordered.length < 2} data-testid="exp-compare-btn"
            onClick={() => void act(async () => setCmp(await api.compareExperiments(ordered)))}>Compare {ordered.length || ""}</button>
          <span className="small" data-testid="exp-export">Export CSV:{" "}
            {(["summary", "stages", "samples", "timeline"] as const).map((t) => (
              ordered.length ? <a key={t} href={exportUrls.csv(ordered, t)} download>{t}</a> : <span key={t} className="muted">{t}</span>
            )).reduce<React.ReactNode[]>((acc, el, i) => (i ? [...acc, " · ", el] : [el]), [])}</span>
        </div>
      </section>

      {cmp && <section className="panel"><h2>Comparison <span className="muted small">baseline: {cmp.experiments[0]?.name}</span>
        <button type="button" className="link" onClick={() => setCmp(null)}>close</button></h2><CompareView cmp={cmp} /></section>}

      <ConstrainedRuns />
    </div>
  );
}
