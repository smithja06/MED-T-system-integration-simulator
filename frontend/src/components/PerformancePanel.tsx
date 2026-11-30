import type { PerformanceSnapshot, StatSummary } from "../contracts/generated";

const n = (v: number | null | undefined, d = 1) => (v == null ? "—" : v.toFixed(d));

const STAGE_LABELS: Record<string, string> = {
  preprocess: "Preprocess",
  edge_density: "Edge density",
  dis_flow: "DIS flow",
  flow_aggregation: "Flow aggregation",
  motion_compensation: "Motion compensation",
  combined_strategy: "Combined strategy",
  total: "Total processing",
};

function StatRow({ label, s }: { label: string; s: StatSummary }) {
  return (
    <tr className={s.count === 0 ? "dim" : ""}>
      <td>{label}</td>
      <td>{n(s.last, 2)}</td>
      <td>{n(s.p50, 2)}</td>
      <td>{n(s.p95, 2)}</td>
      <td>{n(s.p99, 2)}</td>
      <td>{s.count}</td>
    </tr>
  );
}

/**
 * PERF-01: three clearly separated measurement groups
 *  1. Throughput: capture / processing / publication counts and rates over ONE common window.
 *  2. Session totals: cumulative, disjoint accounting (captured = completed + superseded + discarded + failed
 *     + queued + in_flight).
 *  3. Latency: stage-time percentiles over their own look-back window (host pipeline time, not end-to-end).
 */
export function PerformancePanel({ perf }: { perf: PerformanceSnapshot | null }) {
  if (!perf) return <section className="panel"><h2>Performance</h2><p className="muted">No telemetry yet.</p></section>;
  const prov = perf.provenance;
  const tp = perf.throughput;
  const a = perf.accounting;
  const windowLabel = tp
    ? `${tp.duration_s.toFixed(2)} s window${tp.partial ? " (partial: session younger than " + tp.nominal_window_s + " s)" : ""}${tp.frozen ? " · frozen at session end" : ""}`
    : "no session";
  return (
    <section className="panel" data-testid="performance">
      <h2>Performance <span className="tag tag-measured">measured · {prov.measurement_class}</span>
        {perf.session_id && <span className="muted small mono">session {perf.session_id.slice(0, 8)}</span>}</h2>

      <h3 className="subhead">Throughput <span className="muted small" data-testid="throughput-window">{windowLabel}</span></h3>
      <div className="metrics">
        <div className="metric"><span className="mv" data-testid="capture-fps">{n(tp?.capture_fps)}</span><span className="ml">capture FPS ({tp?.captured ?? 0})</span></div>
        <div className="metric"><span className="mv" data-testid="processing-fps">{n(tp?.processing_fps)}</span><span className="ml">processed FPS ({tp?.completed ?? 0})</span></div>
        <div className="metric"><span className="mv">{n(tp?.publish_fps)}</span><span className="ml">unique publish FPS ({tp?.published_unique ?? 0})</span></div>
      </div>

      <h3 className="subhead">Session totals <span className="muted small">cumulative since session start</span></h3>
      {a ? (
        <div className="metrics" data-testid="session-totals">
          <div className="metric"><span className="mv">{a.captured}</span><span className="ml">captured</span></div>
          <div className="metric"><span className="mv" data-testid="completed-total">{a.completed}</span><span className="ml">completed</span></div>
          <div className="metric"><span className="mv" data-testid="superseded-total">{a.superseded}</span><span className="ml">superseded</span></div>
          <div className="metric"><span className="mv">{a.discarded}</span><span className="ml">discarded</span></div>
          <div className="metric"><span className="mv">{a.failed}</span><span className="ml">failed</span></div>
          <div className="metric"><span className="mv">{a.queued}+{a.in_flight}</span><span className="ml">queued+in flight</span></div>
        </div>
      ) : <p className="muted">No session.</p>}

      <h3 className="subhead">Latency <span className="muted small">{perf.latency_window_s}s look-back · {perf.latency_note}</span></h3>
      <table className="stat-table">
        <thead><tr><th>Stage (ms)</th><th>last</th><th>p50</th><th>p95</th><th>p99</th><th>n</th></tr></thead>
        <tbody>
          {Object.entries(STAGE_LABELS).map(([k, label]) =>
            perf.stage_ms[k] ? <StatRow key={k} label={label} s={perf.stage_ms[k]} /> : null)}
          <StatRow label="Frame age @ processing start" s={perf.frame_age_ms_at_processing} />
          <StatRow label="Frame age @ publish" s={perf.frame_age_ms_at_publish} />
        </tbody>
      </table>
      <div className="kv-grid compact">
        <div className="kv"><span className="k">Discarded by reason</span><span className="v mono">{a && Object.keys(a.discarded_by_reason).length ? Object.entries(a.discarded_by_reason).map(([k, v]) => `${k}: ${v}`).join(", ") : "none"}</span></div>
        <div className="kv"><span className="k">Publications</span><span className="v mono">{a ? `${a.publications_unique} unique frames · ${a.publications_repeat} repeats/status-only` : "—"}</span></div>
        <div className="kv"><span className="k">Queue occupancy</span><span className="v mono">{Object.entries(perf.queue_occupancy).map(([k, v]) => `${k} ${v}/${perf.queue_capacity[k]}`).join(", ")}</span></div>
        <div className="kv"><span className="k">Process CPU / RSS</span><span className="v mono">{perf.process_cpu_percent == null ? "unavailable" : `${perf.process_cpu_percent}% (sum over cores)`} · {perf.process_rss_mb == null ? "unavailable" : `${perf.process_rss_mb} MB`}</span></div>
        <div className="kv"><span className="k">Host</span><span className="v mono">{prov.host_cpu} · {prov.logical_cpus} threads · {prov.host_platform}</span></div>
        <div className="kv"><span className="k">Software</span><span className="v mono">Python {prov.python} · OpenCV {prov.opencv} ({prov.opencv_threads} threads)</span></div>
      </div>
      <p className={perf.hardware_profile === "cm4_1gb" ? "notice warn" : "notice"} data-testid="profile-note">{perf.hardware_profile_note}</p>
    </section>
  );
}
