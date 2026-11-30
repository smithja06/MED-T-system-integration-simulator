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

export function PerformancePanel({ perf }: { perf: PerformanceSnapshot | null }) {
  if (!perf) return <section className="panel"><h2>Performance</h2><p className="muted">No telemetry yet.</p></section>;
  const prov = perf.provenance;
  return (
    <section className="panel" data-testid="performance">
      <h2>Performance <span className="tag tag-measured">measured · {prov.measurement_class}</span></h2>
      <div className="metrics">
        <div className="metric"><span className="mv" data-testid="capture-fps">{n(perf.capture_fps)}</span><span className="ml">capture FPS</span></div>
        <div className="metric"><span className="mv" data-testid="processing-fps">{n(perf.processing_fps)}</span><span className="ml">processing FPS</span></div>
        <div className="metric"><span className="mv">{n(perf.publish_fps)}</span><span className="ml">publish FPS</span></div>
        <div className="metric"><span className="mv">{n(perf.stage_ms.total?.p50, 2)}</span><span className="ml">total ms p50</span></div>
        <div className="metric"><span className="mv">{n(perf.frame_age_ms_at_publish.p50, 1)}</span><span className="ml">frame age ms @publish</span></div>
        <div className="metric"><span className="mv">{perf.dropped_frames}</span><span className="ml">dropped</span></div>
      </div>
      <table className="stat-table">
        <thead><tr><th>Stage (ms, {perf.window_s}s window)</th><th>last</th><th>p50</th><th>p95</th><th>p99</th><th>n</th></tr></thead>
        <tbody>
          {Object.entries(STAGE_LABELS).map(([k, label]) =>
            perf.stage_ms[k] ? <StatRow key={k} label={label} s={perf.stage_ms[k]} /> : null)}
          <StatRow label="Frame age @ processing start" s={perf.frame_age_ms_at_processing} />
          <StatRow label="Frame age @ publish" s={perf.frame_age_ms_at_publish} />
        </tbody>
      </table>
      <div className="kv-grid compact">
        <div className="kv"><span className="k">Frames captured / processed</span><span className="v mono">{perf.captured_frames} / {perf.processed_frames}</span></div>
        <div className="kv"><span className="k">Drops by reason</span><span className="v mono">{Object.keys(perf.dropped_by_reason).length ? Object.entries(perf.dropped_by_reason).map(([k, v]) => `${k}: ${v}`).join(", ") : "none"}</span></div>
        <div className="kv"><span className="k">Queue occupancy</span><span className="v mono">{Object.entries(perf.queue_occupancy).map(([k, v]) => `${k} ${v}/${perf.queue_capacity[k]}`).join(", ")}</span></div>
        <div className="kv"><span className="k">Process CPU / RSS</span><span className="v mono">{perf.process_cpu_percent == null ? "unavailable" : `${perf.process_cpu_percent}% (sum over cores)`} · {perf.process_rss_mb == null ? "unavailable" : `${perf.process_rss_mb} MB`}</span></div>
        <div className="kv"><span className="k">Host</span><span className="v mono">{prov.host_cpu} · {prov.logical_cpus} threads · {prov.host_platform}</span></div>
        <div className="kv"><span className="k">Software</span><span className="v mono">Python {prov.python} · OpenCV {prov.opencv} ({prov.opencv_threads} threads)</span></div>
      </div>
      <p className={perf.hardware_profile === "cm4_1gb" ? "notice warn" : "notice"} data-testid="profile-note">{perf.hardware_profile_note}</p>
    </section>
  );
}
