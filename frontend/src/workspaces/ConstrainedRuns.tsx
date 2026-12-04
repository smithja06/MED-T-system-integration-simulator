/**
 * Phase 5B: constrained runs in the Performance Laboratory. Records come from the host-side controller
 * (scripts/medt_container.py) or are imported; the simulator never launches containers. Every figure keeps its
 * workload boundary, resource profile, platform and mode beside it. Desktop/container measurements, never CM4.
 */
import { useCallback, useEffect, useMemo, useState } from "react";
import { ApiError, api, exportUrls } from "../api/client";
import type { ConstrainedComparison, ConstrainedRow } from "../contracts/perf";

const NA = "unavailable";
const n = (x: number | null | undefined, d = 1) => (x == null ? NA : x.toFixed(d));
const pct = (x: number | null | undefined) => (x == null ? NA : `${(x * 100).toFixed(1)} %`);
const BOUNDARY: Record<string, string> = {
  embedded_workload: "embedded workload", complete_simulator: "complete simulator", limit_check: "limit check",
};

function profileText(r: ConstrainedRow) {
  if (r.execution === "local_desktop") return "local desktop (no container)";
  const lim = r.cpus == null && r.memory_mib == null ? "no extra limit" : `${r.cpus ?? "∞"} CPU · ${r.memory_mib ?? "∞"} MiB`;
  return `${r.profile ?? "?"} (${lim})`;
}

function Verified({ r }: { r: ConstrainedRow }) {
  if (r.execution === "local_desktop") return <span className="muted">n/a</span>;
  return r.limits_verified
    ? <span className="res-accepted" title="requested = docker configured = kernel observed">verified</span>
    : <span className="res-rejected" title="limits not verified: not a run under the requested profile">NOT verified</span>;
}

function Details({ r }: { r: ConstrainedRow }) {
  return (
    <div className="side-by-side" data-testid="cr-details">
      <div>
        <h3 className="small">Hardware execution context</h3>
        <table><tbody>
          <tr><th>Execution</th><td>{r.execution === "local_desktop" ? "Local desktop (native process)" : "Linux container"}</td></tr>
          <tr><th>Workload boundary</th><td>{r.workload_label}</td></tr>
          <tr><th>Architecture</th><td>{r.architecture ?? NA}{r.emulated ? " (emulated)" : ""}</td></tr>
          <tr><th>Resource profile</th><td>{profileText(r)} · <Verified r={r} /></td></tr>
          <tr><th>Benchmark mode</th><td>{r.benchmark_mode ?? NA}</td></tr>
          <tr><th>Input</th><td className="mono small">{r.input ?? NA}</td></tr>
          <tr><th>Instrumentation</th><td>{r.instrumentation ?? NA} · OpenCV threads {r.opencv_threads ?? NA}{r.cv_threads != null ? " (set explicitly)" : " (default)"}</td></tr>
          <tr><th>Software / image</th><td className="mono small">{r.software_commit ?? NA} · {r.image_id ?? NA}</td></tr>
        </tbody></table>
      </div>
      <div>
        <h3 className="small">Resource utilization <span className="muted">(container cgroup, measurement window)</span></h3>
        <table><tbody>
          <tr><th>CPU used</th><td>{n(r.cpu_equivalents, 2)} CPU equivalents</td></tr>
          <tr><th>CPU quota</th><td>{r.cpus ?? "none"}{r.cpus != null ? ` · ${pct(r.cpu_fraction_of_quota)} of quota` : ""}</td></tr>
          <tr><th>CPU throttling</th><td>{pct(r.throttled_fraction)} of periods · {n(r.throttled_time_s, 2)} s throttled</td></tr>
          <tr><th>Memory (cgroup current, max)</th><td>{n(r.memory_current_max_mib)} MiB · anon {n(r.anon_max_mib)} MiB</td></tr>
          <tr><th>Memory peak (kernel)</th><td>{n(r.memory_peak_mib_kernel)} MiB</td></tr>
          <tr><th>Memory ceiling</th><td>{r.memory_mib != null ? `${r.memory_mib} MiB (swap disabled)` : "none"}</td></tr>
          <tr><th>Resource events</th><td>{r.flags.length ? r.flags.join(", ") : "none"}</td></tr>
          <tr><th>Process (workload only)</th><td>{n(r.process_cpu_equivalents, 2)} CPU eq · RSS peak {n(r.process_rss_peak_mb)} MB</td></tr>
          <tr><th>Window</th><td className="small">{r.window_alignment ?? NA} · {r.window_samples ?? 0} samples</td></tr>
        </tbody></table>
        {r.reason && <p className="small">Outcome: {r.reason}</p>}
        {r.latency_label && <p className="muted small">Latency: {r.latency_label}.</p>}
      </div>
    </div>
  );
}

export function ConstrainedRuns() {
  const [rows, setRows] = useState<ConstrainedRow[] | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [sel, setSel] = useState<string[]>([]);
  const [cmp, setCmp] = useState<ConstrainedComparison | null>(null);
  const [msg, setMsg] = useState<string | null>(null);
  const load = useCallback(() => {
    api.constrained().then((d) => { setRows(d.runs); setErr(null); })
      .catch((e) => setErr(e instanceof ApiError ? e.message : String(e)));
  }, []);
  useEffect(() => { load(); }, [load]);
  const toggle = (id: string) => setSel((s) => (s.includes(id) ? s.filter((x) => x !== id) : [...s, id]));
  const first = useMemo(() => rows?.find((r) => r.id === sel[0]) ?? null, [rows, sel]);
  const onImport = async (file: File | undefined) => {
    if (!file) return;
    try {
      const rec = JSON.parse(await file.text());
      const r = await api.importConstrained(rec);
      setMsg(`imported ${r.imported}`);
      load();
    } catch (e) {
      setMsg(`import failed: ${e instanceof Error ? e.message : String(e)}`);
    }
  };
  return (
    <section className="panel" data-testid="constrained-runs">
      <h2>Constrained runs <span className="tag tag-measured">desktop / container measured · never CM4 performance</span>
        <button type="button" className="link" onClick={load}>refresh</button></h2>
      <p className="muted small">Launched on the host with <span className="mono">scripts/medt_container.py</span> (fixed resource
        profiles, verified limits, external cgroup monitoring) or imported. A complete-simulator container and the isolated
        embedded workload are different work: compare stage timings, not total CPU or FPS.</p>
      {err && <p className="muted" data-testid="cr-unavailable">Constrained results unavailable: {err}</p>}
      {rows && rows.length === 0 && <p className="muted" data-testid="cr-empty">No constrained runs yet.</p>}
      {rows && rows.length > 0 && (
        <table data-testid="cr-table">
          <thead><tr><th></th><th>Name</th><th>Status</th><th>Boundary</th><th>Mode</th><th>Profile</th><th>Limits</th><th>Arch</th>
            <th>FPS</th><th>p50 / p95 ms</th><th>CPU eq (% quota)</th><th>Throttled</th><th>Mem max / peak MiB</th><th>Events</th></tr></thead>
          <tbody>{rows.map((r) => (
            <tr key={r.id} data-testid={`cr-row-${r.id}`}>
              <td><input type="checkbox" checked={sel.includes(r.id)} onChange={() => toggle(r.id)} aria-label={`select ${r.name}`} /></td>
              <td>{r.name}{r.imported ? <span className="pill neutral">imported</span> : null}</td>
              <td className={`res-${r.status}`} title={r.reason ?? ""}>{r.status}</td>
              <td>{BOUNDARY[r.workload] ?? r.workload}</td>
              <td>{r.benchmark_mode ?? (r.check ? `check: ${r.check}` : NA)}</td>
              <td>{profileText(r)}</td>
              <td><Verified r={r} /></td>
              <td>{r.architecture ?? NA}{r.emulated ? " (emu)" : ""}</td>
              <td title={r.processing_only_fps != null ? `processing-only ${n(r.processing_only_fps)}` : ""}>{n(r.fps)}</td>
              <td>{n(r.latency_p50_ms, 2)} / {n(r.latency_p95_ms, 2)}</td>
              <td>{n(r.cpu_equivalents, 2)}{r.cpu_fraction_of_quota != null ? ` (${pct(r.cpu_fraction_of_quota)})` : ""}</td>
              <td>{pct(r.throttled_fraction)}</td>
              <td>{n(r.memory_current_max_mib, 0)} / {n(r.memory_peak_mib_kernel, 0)}</td>
              <td>{r.flags.join(", ") || "—"}</td>
            </tr>))}</tbody>
        </table>
      )}
      <div className="actions">
        <button type="button" disabled={sel.length < 2} data-testid="cr-compare"
          onClick={() => api.compareConstrained(sel).then(setCmp).catch((e) => setMsg(String(e)))}>Compare {sel.length || ""}</button>
        {sel.length ? <a href={exportUrls.constrainedCsv(sel)} download data-testid="cr-csv">Export CSV</a> : <span className="muted">Export CSV</span>}
        {sel.length === 1 && <a href={exportUrls.constrainedJson(sel[0])} download={`${sel[0]}.json`}>record JSON</a>}
        <label className="small">Import record <input type="file" accept="application/json,.json" data-testid="cr-import"
          onChange={(e) => void onImport(e.target.files?.[0])} /></label>
        {msg && <span className="small" data-testid="cr-msg">{msg}</span>}
      </div>
      {first && <Details r={first} />}
      {cmp && (
        <div data-testid="cr-comparison">
          <h3 className="small">Comparison <button type="button" className="link" onClick={() => setCmp(null)}>close</button></h3>
          <ul className="small">{cmp.warnings.map((w) => <li key={w}>{w}</li>)}</ul>
          {cmp.differences.length > 0 && (
            <table><thead><tr><th>Differs</th>{cmp.rows.map((r) => <th key={r.id}>{r.name}</th>)}</tr></thead>
              <tbody>{cmp.differences.map((d) => (
                <tr key={d.field}><th>{d.label}</th>{cmp.rows.map((r) => <td key={r.id}>{String(d.values[r.id] ?? NA)}</td>)}</tr>))}</tbody></table>
          )}
          <table><thead><tr><th>Metric</th>{cmp.rows.map((r) => <th key={r.id}>{r.name}</th>)}</tr></thead>
            <tbody>
              {([["FPS", "fps", 1], ["processing-only FPS", "processing_only_fps", 1], ["latency p50 ms", "latency_p50_ms", 2],
                ["latency p95 ms", "latency_p95_ms", 2], ["CPU equivalents", "cpu_equivalents", 2],
                ["memory max MiB", "memory_current_max_mib", 1], ["memory peak MiB (kernel)", "memory_peak_mib_kernel", 1]] as const)
                .map(([label, key, d]) => (
                  <tr key={key}><th>{label}</th>{cmp.rows.map((r) => <td key={r.id}>{n(r[key] as number | null, d)}</td>)}</tr>))}
              <tr><th>throttled</th>{cmp.rows.map((r) => <td key={r.id}>{pct(r.throttled_fraction)}</td>)}</tr>
            </tbody></table>
        </div>
      )}
    </section>
  );
}
