/** Phase 5A Performance Laboratory contracts (mirrors backend/medt_sim/perf). Null always means UNAVAILABLE. */
import type { PerformanceSnapshot, StatSummary } from "./generated";

export interface Summary {
  unit: string; count: number; min: number | null; max: number | null; mean: number | null;
  p50: number | null; p95: number | null; p99: number | null; std: number | null;
  offered?: number; approximate?: boolean;
  /** Phase 5A.1 (experiment results): measured | disabled | not_applicable | not_observed */
  status?: "measured" | "disabled" | "not_applicable" | "not_observed"; population?: string;
}

export interface SeriesPoint {
  t_wall: number; vision_session: string | null; integrated_session: string | null; live: boolean;
  capture_fps: number | null; processing_fps: number | null; processing_total_ms: number | null;
  classification_hz: number | null; send_hz: number | null; apply_hz: number | null;
  cpu_pct_one_cpu: number | null; rss_mb: number | null; native_rss_mb: number | null; fifo_bytes: number | null;
  virtual_enqueue_to_applied_us: number | null;
}

export interface ResourceSample {
  available: boolean; cpu_pct_one_cpu?: number; cpu_equivalents?: number; cpu_pct_host?: number; rss_mb?: number;
  threads?: number; native_processes?: number; native_cpu_pct_one_cpu?: number | null; native_rss_mb?: number | null;
}

export interface PerfLive {
  enabled: boolean; period_s: number; rolling_window_s: number; live: boolean;
  current: { vision_session: string | null; vision_state: string | null; integrated_session: string | null;
    integrated_state: string | null; comms_session: string | null; comms_state: string | null;
    experiment_id: string | null };
  vision: PerformanceSnapshot;
  classification: Record<"classify" | "export" | "classification_total", StatSummary>;
  virtual: Record<"virtual_transport" | "virtual_receiver" | "virtual_enqueue_to_applied", StatSummary>;
  motors: Record<"motor_apply" | "motor_advance", StatSummary>;
  /** Phase 5A.1: classification, virtual and motor rolling statistics belong to ONE integrated session */
  rolling_session?: { integrated_session: string | null; current: boolean; note: string | null };
  integrated: { state: string; counts: Record<string, number>; trajectory_complete: boolean } | null;
  comms: { state: string; counts: Record<string, number>; fifo_bytes: number | null; fifo_capacity: number | null;
    in_flight: number | null; packet_encode: Summary } | null;
  resources: ResourceSample | null;
  resources_note: string;
  series: SeriesPoint[];
  definitions: { metrics: Record<string, { what: string; clock: string; unit: string; per: string }>;
    rates: Record<string, string> };
}

export interface ExperimentSpec {
  name: string; source_kind: "synthetic" | "video" | "webcam"; video_file?: string | null;
  playback: "realtime" | "every_frame"; process_width: number; canny_low: number; canny_high: number;
  dis_preset: string; compensation: "none" | "homography_orb"; profile: "experimental24" | "legacy16";
  strategy: string; send_hz: number; delivery_delay_us: number; drop_probability: number;
  corrupt_probability: number; truncate_probability: number; warmup_s: number; measure_s: number;
  measure_frames?: number | null; instrumentation: "full" | "reduced"; [k: string]: unknown;
}

export interface ActiveExperiment {
  id: string; name: string; phase: "preparing" | "warmup" | "measuring" | "stopping" | "restoring" | "committed"; phase_elapsed_s: number;
  warmup_s: number; measure_s: number; measured_s: number; frames_measured: number; batch: string;
}

export interface ExperimentRow {
  id: string; name: string; status: "completed" | "incomplete" | "cancelled" | "failed"; complete: boolean;
  reason: string | null; started_utc: string; batch: string; source_kind: string; input_identity: string | null;
  profile: string; process_width: number; strategy: string; compensation: string; send_hz: number;
  instrumentation: string; elapsed_s: number | null; processing_fps: number | null; apply_hz: number | null;
  processing_total_mean_ms: number | null; processing_total_p95_ms: number | null;
  cpu_backend_pct_one_cpu: number | null; rss_peak_mb: number | null;
  /** Phase 5A.1: chronological key (backend order); history arrives newest first */
  order_key?: number[];
}

export interface ExperimentsStatus {
  active: ActiveExperiment | null; queue: { id: string; name: string; warmup_s: number; measure_s: number }[];
  owner?: string | null; planned_remaining_s_upper: number; max_queue: number; results_dir_name: string; defaults: ExperimentSpec;
  options: { strategies: string[]; profiles: string[]; truncate_limit: number }; history: ExperimentRow[];
}

export interface Comparison {
  baseline: string; experiments: ExperimentRow[];
  metrics: { key: string; unit: string; values: (number | null)[]; diffs: { abs: number | null; pct: number | null }[] }[];
  conditions: { field: string; values: unknown[]; equal: boolean }[];
  warnings: string[]; note: string;
}

/** Phase 5B: one constrained run (container or local embedded workload), as summarized by the backend. */
export interface ConstrainedRow {
  id: string; name: string; status: string; reason: string | null; imported: boolean; created_wall: number | null;
  workload: "embedded_workload" | "complete_simulator" | "limit_check"; workload_label: string;
  execution?: "container" | "local_desktop";
  profile: string | null; profile_label: string | null; cpuset: string | null;
  /** Phase 5B.1: requested, Docker-configured and kernel-observed limits are kept apart. `null` with `*_known` true
   * means "no limit"; with `*_known` false it means unknown. Kernel values are effective only when verified. */
  requested_cpus: number | null; requested_memory_mib: number | null;
  docker_limits_known: boolean; docker_cpus: number | null; docker_memory_mib: number | null;
  kernel_limits_known: boolean; kernel_cpus: number | null; kernel_memory_mib: number | null;
  /** 5B.2: false when the deciding evidence did not observe that kernel value (sampled CPU quota) */
  kernel_cpus_observed?: boolean; kernel_memory_observed?: boolean;
  verification_state: "verified" | "mismatch" | "unavailable" | "not_applicable";
  verification_source?: string | null;
  limits_verified: boolean | null; valid_constrained_trial: boolean; workload_status?: string | null;
  architecture: string | null; emulated: boolean; platform: string | null;
  software_commit: string | null; image_id: string | null; flags: string[];
  cpu_equivalents: number | null; cpu_fraction_of_quota: number | null; throttled_fraction: number | null;
  throttled_time_s: number | null; memory_current_max_mib: number | null; anon_max_mib: number | null;
  memory_peak_mib_kernel: number | null; window_alignment: string | null; window_samples: number | null;
  benchmark_mode: string | null; instrumentation: string | null; receiver_profile: string | null;
  process_width: number | null; compensation: string | null; cv_threads?: number | null; opencv_threads?: number | null;
  input: string | null; fps: number | null; processing_only_fps?: number | null; input_fps?: number | null;
  superseded_fraction?: number | null; latency_p50_ms: number | null; latency_p95_ms: number | null;
  latency_label?: string; frames?: number | null; packets?: number | null; packets_valid?: number | null;
  process_cpu_equivalents?: number | null; process_rss_peak_mb?: number | null;
  check?: string; check_result?: Record<string, unknown>;
}

export interface ConstrainedList { directory_configured: boolean; runs: ConstrainedRow[] }

export interface ConstrainedComparison {
  rows: ConstrainedRow[];
  differences: { field: string; label: string; values: Record<string, unknown> }[];
  warnings: string[];
  /** ids of runs that are not valid constrained trials (incomplete, failed, or limits mismatched / unverified) */
  diagnostic_only?: string[];
}
