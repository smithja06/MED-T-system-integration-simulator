/**
 * Phase 5B: constrained runs in the Performance Laboratory. Records come from the host-side controller
 * (scripts/medt_container.py), started in a terminal or, ADR-0017, from this card (the server runs the same launcher;
 * it never talks to Docker itself), or are imported. Every figure keeps its
 * workload boundary, resource profile, platform and mode beside it. Desktop/container measurements, never CM4.
 */
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { ApiError, api, exportUrls } from "../api/client";
import type { ConstrainedComparison, ConstrainedRow } from "../contracts/perf";
import { ConstrainedLaunch } from "./ConstrainedLaunch";
import { FrameViewer } from "./FrameViewer";

const NA = "unavailable";
const n = (x: number | null | undefined, d = 1) => (x == null ? NA : x.toFixed(d));
const pct = (x: number | null | undefined) => (x == null ? NA : `${(x * 100).toFixed(1)} %`);
const BOUNDARY: Record<string, string> = {
  embedded_workload: "embedded workload", complete_simulator: "complete simulator", limit_check: "limit check",
};

const lim = (cpus: number | null, mib: number | null) =>
  cpus == null && mib == null ? "no limit" : `${cpus ?? "no"} CPU · ${mib ?? "no"} MiB limit`;

function profileText(r: ConstrainedRow) {
  if (r.execution === "local_desktop") return "local desktop (no container)";
  return `${r.profile ?? "?"} (requested ${lim(r.requested_cpus, r.requested_memory_mib)})`;
}

function Verified({ r }: { r: ConstrainedRow }) {
  switch (r.verification_state) {
    case "not_applicable": return <span className="muted">n/a</span>;
    case "verified":
      return <span className="res-accepted" title="requested = docker configured = kernel observed">verified</span>;
    case "mismatch":
      return <span className="res-rejected" data-testid="cr-mismatch"
        title="kernel or Docker limits differ from the request: not a run under the requested profile">MISMATCH</span>;
    default:
      return <span className="res-rejected" title="no kernel reading: limits not verified">NOT verified</span>;
  }
}

/** Requested vs Docker-configured vs kernel-observed. Kernel values are called effective only when verified. */
function Limits({ r }: { r: ConstrainedRow }) {
  if (r.verification_state === "not_applicable") return null;
  const kernelLabel = r.verification_state === "verified" ? "Effective (kernel, verified)"
    : r.verification_state === "mismatch" ? "Kernel observed (MISMATCH)" : "Kernel observed";
  return (
    <div className="x-scroll"><table data-testid="cr-limits"><tbody>
      <tr><th>Requested</th><td>{lim(r.requested_cpus, r.requested_memory_mib)}</td></tr>
      <tr><th>Docker configured</th><td>{r.docker_limits_known ? lim(r.docker_cpus, r.docker_memory_mib) : NA}</td></tr>
      <tr><th>{kernelLabel}</th><td>{!r.kernel_limits_known ? "unavailable (no kernel reading)"
        : r.kernel_cpus_observed === false
          ? `CPU not observed · ${r.kernel_memory_observed === false ? "memory not observed" : (r.kernel_memory_mib == null ? "no memory limit" : `${r.kernel_memory_mib} MiB limit`)}`
          : lim(r.kernel_cpus, r.kernel_memory_mib)}</td></tr>
      <tr><th>Verification</th><td><Verified r={r} />{r.verification_source ? <span className="muted small"> · {r.verification_source === "sampled_during_run" ? "limits sampled during the run" : r.verification_source}</span> : null}</td></tr>
    </tbody></table></div>
  );
}

function Details({ r }: { r: ConstrainedRow }) {
  return (
    <div className="side-by-side" data-testid="cr-details">
      <div>
        <h3 className="small">Hardware execution context</h3>
        <div className="x-scroll"><table><tbody>
          <tr><th>Execution</th><td>{r.execution === "local_desktop" ? "Local desktop (native process)" : "Linux container"}</td></tr>
          <tr><th>Workload boundary</th><td>{r.workload_label}</td></tr>
          <tr><th>Architecture</th><td>{r.architecture ?? NA}{r.emulated ? " (emulated)" : ""}</td></tr>
          <tr><th>Resource profile</th><td>{profileText(r)} · <Verified r={r} /></td></tr>
          <tr><th>Outcome</th><td>{r.status}{r.workload_status && r.workload_status !== r.status ? ` (workload reported ${r.workload_status})` : ""}
            {!r.valid_constrained_trial ? <span className="pill neutral" data-testid="cr-diagnostic">diagnostic only</span> : null}</td></tr>
          <tr><th>Benchmark mode</th><td>{r.benchmark_mode ?? NA}</td></tr>
          <tr><th>Input</th><td className="mono small">{r.input ?? NA}</td></tr>
          <tr><th>Instrumentation</th><td>{r.instrumentation ?? NA} · OpenCV threads {r.opencv_threads ?? NA}{r.cv_threads != null ? " (set explicitly)" : " (default)"}</td></tr>
          <tr><th>Software / image</th><td className="mono small">{r.software_commit ?? NA} · {r.image_id ?? NA}</td></tr>
        </tbody></table></div>
        <h3 className="small">Resource limits</h3>
        <Limits r={r} />
      </div>
      <div>
        <h3 className="small">Resource utilization <span className="muted">(container cgroup, measurement window)</span></h3>
        <div className="x-scroll"><table><tbody>
          <tr><th>CPU used</th><td>{n(r.cpu_equivalents, 2)} CPU equivalents</td></tr>
          <tr><th>Share of requested CPU quota</th><td>{r.requested_cpus != null ? `${pct(r.cpu_fraction_of_quota)} of ${r.requested_cpus} CPU` : "no quota requested"}</td></tr>
          <tr><th>CPU throttling</th><td>{pct(r.throttled_fraction)} of periods · {n(r.throttled_time_s, 2)} s throttled</td></tr>
          <tr><th>Memory (cgroup current, max)</th><td>{n(r.memory_current_max_mib)} MiB · anon {n(r.anon_max_mib)} MiB</td></tr>
          <tr><th>Memory peak (kernel)</th><td>{n(r.memory_peak_mib_kernel)} MiB</td></tr>
          <tr><th>Requested memory ceiling</th><td>{r.requested_memory_mib != null ? `${r.requested_memory_mib} MiB (swap disabled)` : "none"}</td></tr>
          <tr><th>Resource events</th><td>{r.flags.length ? r.flags.join(", ") : "none"}</td></tr>
          <tr><th>Process (workload only)</th><td>{n(r.process_cpu_equivalents, 2)} CPU eq · RSS peak {n(r.process_rss_peak_mb)} MB</td></tr>
          <tr><th>Window</th><td className="small">{r.window_alignment ?? NA} · {r.window_samples ?? 0} samples</td></tr>
        </tbody></table></div>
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
  const [viewer, setViewer] = useState<string | null>(null);
  // the frame viewer opens directly under "Start a run", above the list of runs, and is scrolled into view
  const viewerRef = useRef<HTMLDivElement>(null);
  useEffect(() => { if (viewer) viewerRef.current?.scrollIntoView?.({ behavior: "smooth", block: "start" }); }, [viewer]);
  const load = useCallback(() => {
    api.constrained().then((d) => { setRows(d.runs); setErr(null); })
      .catch((e) => setErr(e instanceof ApiError ? e.message : String(e)));
  }, []);
  useEffect(() => { load(); }, [load]);
  const toggle = (id: string) => setSel((s) => (s.includes(id) ? s.filter((x) => x !== id) : [...s, id]));
  // delete the selected runs (confirmed inline, never with a browser dialog)
  const [confirmDel, setConfirmDel] = useState(false);
  const [deleting, setDeleting] = useState(false);
  useEffect(() => { setConfirmDel(false); }, [sel]);
  const deleteSelected = async () => {
    setDeleting(true);
    const done: string[] = [], failed: string[] = [];
    for (const id of sel) {
      try { await api.deleteConstrained(id); done.push(id); }
      catch (e) { failed.push(`${rows?.find((r) => r.id === id)?.name ?? id}: ${e instanceof ApiError ? e.message : String(e)}`); }
    }
    setDeleting(false);
    setConfirmDel(false);
    setSel((s) => s.filter((x) => !done.includes(x)));
    if (viewer && done.includes(viewer)) setViewer(null);
    if (cmp && cmp.rows.some((r) => done.includes(r.id))) setCmp(null);
    setMsg([done.length ? `Deleted ${done.length} run${done.length === 1 ? "" : "s"}.` : "", ...failed].filter(Boolean).join(" "));
    load();
  };
  // the comparison renders under the list: bring it into view when it opens
  const cmpRef = useRef<HTMLDivElement>(null);
  useEffect(() => { if (cmp) cmpRef.current?.scrollIntoView?.({ behavior: "smooth", block: "start" }); }, [cmp]);
  // footer: shown once the top toolbar has scrolled off the top of the screen while the list is still on screen
  const toolbarRef = useRef<HTMLDivElement>(null);
  const listRef = useRef<HTMLDivElement>(null);
  const [footer, setFooter] = useState(false);
  useEffect(() => {
    const check = () => {
      const t = toolbarRef.current?.getBoundingClientRect(), l = listRef.current?.getBoundingClientRect();
      setFooter(!!t && !!l && t.bottom < 0 && l.bottom > 0);
    };
    check();
    window.addEventListener("scroll", check, { capture: true, passive: true });
    window.addEventListener("resize", check);
    return () => { window.removeEventListener("scroll", check, { capture: true }); window.removeEventListener("resize", check); };
  }, [rows]);
  const count = sel.length;
  const actions = (where: "top" | "footer") => {
    const id = (t: string) => (where === "top" ? `cr-${t}` : `cr-footer-${t}`);
    if (confirmDel) {
      return <span className="cr-confirm" data-testid={id("confirm")}>
        <span>Delete {count} run{count === 1 ? "" : "s"}? Their records and saved frames are removed from this computer.</span>
        <button type="button" className="danger" disabled={deleting} data-testid={id("delete-yes")} onClick={() => void deleteSelected()}>
          {deleting ? "Deleting…" : `Delete ${count}`}</button>
        <button type="button" disabled={deleting} data-testid={id("delete-no")} onClick={() => setConfirmDel(false)}>Keep</button>
      </span>;
    }
    return <>
      <button type="button" disabled={count < 2} data-testid={id("compare")} title={count < 2 ? "select two or more runs" : ""}
        onClick={() => api.compareConstrained(sel).then(setCmp).catch((e) => setMsg(String(e)))}>Compare {count || ""}</button>
      {count ? <a href={exportUrls.constrainedCsv(sel)} download data-testid={id("csv")}>Export CSV</a> : <span className="muted">Export CSV</span>}
      {count === 1 && <a href={exportUrls.constrainedJson(sel[0])} download={`${sel[0]}.json`}>record JSON</a>}
      <button type="button" className="danger" disabled={!count} data-testid={id("delete")} onClick={() => setConfirmDel(true)}>
        Delete {count || ""}</button>
      {where === "footer" && <>
        <span className="small muted" data-testid="cr-footer-count">{count} selected</span>
        {count > 0 && <button type="button" className="link" data-testid="cr-footer-clear" onClick={() => setSel([])}>clear</button>}
      </>}
    </>;
  };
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
  return (<>
    <section className="panel contained" data-testid="constrained-runs">
      <h2>Constrained runs <span className="tag tag-measured">desktop / container measured · never CM4 performance</span>
        <button type="button" className="link" onClick={load}>refresh</button></h2>
      <p className="muted small">Launched on the host with <span className="mono">scripts/medt_container.py</span> (fixed resource
        profiles, verified limits, external cgroup monitoring) or imported. A complete-simulator container and the isolated
        embedded workload are different work: compare stage timings, not total CPU or FPS.</p>
      <ConstrainedLaunch onFinished={load} onViewFrames={(id) => { setViewer(id); load(); }} />
      {viewer && <div ref={viewerRef} className="cr-viewer" data-testid="cr-viewer">
        <FrameViewer key={viewer} runId={viewer} onClose={() => setViewer(null)} /></div>}
      <h3 className="small cr-list-title">Previous runs</h3>
      <div className="actions cr-actions" ref={toolbarRef} data-testid="cr-toolbar">
        {actions("top")}
        <label className="small">Import record <input type="file" accept="application/json,.json" data-testid="cr-import"
          onChange={(e) => void onImport(e.target.files?.[0])} /></label>
        {msg && <span className="small" data-testid="cr-msg">{msg}</span>}
      </div>
      {err && <p className="muted" data-testid="cr-unavailable">Constrained results unavailable: {err}</p>}
      {rows && rows.length === 0 && <p className="muted" data-testid="cr-empty">No constrained runs yet.</p>}
      {rows && rows.length > 0 && (
        <div className="x-scroll" ref={listRef} data-testid="cr-table-scroll"><table data-testid="cr-table">
          <thead><tr><th></th><th>Name</th><th>Status</th><th>Boundary</th><th>Mode</th><th>Profile</th><th>Limits</th><th>Arch</th>
            <th>FPS</th><th>p50 / p95 ms</th><th>CPU eq (% quota)</th><th>Throttled</th><th>Mem max / peak MiB</th><th>Events</th></tr></thead>
          <tbody>{rows.map((r) => (
            <tr key={r.id} data-testid={`cr-row-${r.id}`}>
              <td><input type="checkbox" checked={sel.includes(r.id)} onChange={() => toggle(r.id)} aria-label={`select ${r.name}`} /></td>
              <td>{r.name}{r.imported ? <span className="pill neutral">imported</span> : null}
                {r.frame_log ? <button type="button" className="link" data-testid={`cr-frames-${r.id}`}
                  onClick={() => setViewer(r.id)}> view frames</button> : null}</td>
              <td className={`res-${r.status}`} title={r.reason ?? ""}>{r.status}
                {!r.valid_constrained_trial ? <span className="pill neutral">diagnostic</span> : null}</td>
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
        </table></div>
      )}
      {footer && rows && rows.length > 0 && <div className="cr-footer" data-testid="cr-footer">{actions("footer")}</div>}
      {first && <Details r={first} />}
      {cmp && (
        <div data-testid="cr-comparison" ref={cmpRef} className="cr-comparison">
          <h3 className="small">Comparison <button type="button" className="link" onClick={() => setCmp(null)}>close</button></h3>
          <ul className="small">{cmp.warnings.map((w) => <li key={w}>{w}</li>)}</ul>
          {cmp.differences.length > 0 && (
            <div className="x-scroll"><table><thead><tr><th>Differs</th>{cmp.rows.map((r) => <th key={r.id}>{r.name}</th>)}</tr></thead>
              <tbody>{cmp.differences.map((d) => (
                <tr key={d.field}><th>{d.label}</th>{cmp.rows.map((r) => <td key={r.id}>{String(d.values[r.id] ?? NA)}</td>)}</tr>))}</tbody></table></div>
          )}
          <div className="x-scroll"><table><thead><tr><th>Metric</th>{cmp.rows.map((r) => <th key={r.id}>{r.name}
            {cmp.diagnostic_only?.includes(r.id) ? <span className="pill neutral" data-testid={`cr-cmp-diag-${r.id}`}>diagnostic only</span> : null}</th>)}</tr></thead>
            <tbody>
              {([["FPS", "fps", 1], ["processing-only FPS", "processing_only_fps", 1], ["latency p50 ms", "latency_p50_ms", 2],
                ["latency p95 ms", "latency_p95_ms", 2], ["CPU equivalents", "cpu_equivalents", 2],
                ["memory max MiB", "memory_current_max_mib", 1], ["memory peak MiB (kernel)", "memory_peak_mib_kernel", 1]] as const)
                .map(([label, key, d]) => (
                  <tr key={key}><th>{label}</th>{cmp.rows.map((r) => <td key={r.id}>{n(r[key] as number | null, d)}</td>)}</tr>))}
              <tr><th>throttled</th>{cmp.rows.map((r) => <td key={r.id}>{pct(r.throttled_fraction)}</td>)}</tr>
            </tbody></table></div>
        </div>
      )}
    </section>
  </>);
}
