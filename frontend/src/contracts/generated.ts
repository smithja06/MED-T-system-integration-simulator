/* AUTO-GENERATED from backend Pydantic contracts by scripts/export_schemas.py + json-schema-to-typescript. Do not edit. */

export type ManualStates = number[] | null;
export type Patch = number;
export type Pattern = "manual" | "fill" | "sequential" | "checkerboard" | "single" | "moving" | "random";
export type Profile = "legacy16" | "experimental24";
export type Revision = number;
export type Seed = number;
/**
 * Reference sender: 20 Hz (SEND_INTERVAL 0.05 s)
 */
export type SendHz = number;
/**
 * State used by fill/checkerboard/single/moving
 */
export type State = number;
export type Baud = number;
export type CorruptProbability = number;
export type DataBits = number;
/**
 * Extra latency before the first bit
 */
export type DeliveryDelayUs = number;
export type DropProbability = number;
export type FifoBytes = number;
export type Parity = boolean;
export type Seed1 = number;
export type StopBits = number;
export type TruncateProbability = number;
/**
 * Revision the current session's processing has applied
 */
export type AppliedConfigRevision = number | null;
export type EpochWallTime = number;
export type Error = string | null;
/**
 * Latest accepted configuration
 */
export type RequestedConfigRevision = number;
export type SessionId = string | null;
export type Description = string;
export type Fps = number | null;
export type FrameCount = number | null;
export type Height = number | null;
export type Kind = string;
export type Position = number | null;
export type Width = number | null;
export type State1 = "idle" | "running" | "paused" | "ended" | "stopping" | "retiring" | "error";
/**
 * Live capture/processing threads owned by the engine (any session)
 */
export type WorkersAlive = number;
export type Error1 = string;
export type CaptureNs = number;
export type Label = string;
export type Notes = string[];
export type Strategy = string;
export type Version = string;
/**
 * Strategy failure or invalid output; features remain valid
 */
export type CombinedError = string | null;
export type GoodMatches = number | null;
export type InlierRatio = number | null;
export type Inliers = number | null;
export type Label1 = string;
export type MaxGlobalShiftPx = number | null;
export type Mode = "none" | "homography_orb";
export type Status =
  | "disabled"
  | "ok"
  | "no_history"
  | "insufficient_features"
  | "estimation_failed"
  | "implausible"
  | "invalid_transform";
/**
 * Fraction of predicted global-flow pixels that are finite
 */
export type ValidFraction = number | null;
/**
 * Revision of the configuration actually applied to this frame
 */
export type ConfigRevision = number;
/**
 * Flow is only computed between frames of the same generation
 */
export type ContinuityGeneration = number;
/**
 * Difference of engine frame ids (captures). >1: captured frames were superseded between the processed pair
 */
export type CaptureFrameGap = number;
/**
 * Interval between the two frames on the source time basis (see time_basis)
 */
export type DtS = number;
/**
 * Interval between the two host capture timestamps (monotonic)
 */
export type HostDtS = number;
export type PrevFrameId = number;
/**
 * Source frame-index difference; None when the source has no frame index (webcam)
 */
export type SourceFrameGap = number | null;
/**
 * Why this frame has no flow history, if so
 */
export type FlowResetReason = string | null;
export type FrameId = number;
export type GridCols = number;
export type GridMode = "6x4" | "4x4";
export type GridRows = number;
/**
 * @minItems 2
 * @maxItems 2
 */
export type EdgeRange = [unknown, unknown];
export type EdgeUnit = string;
/**
 * Reference MAX_RELATIVE_MOTION_PX (display only)
 */
export type MotionDisplayFullScalePx = number;
export type MotionUnit = string;
export type X0 = number;
export type X1 = number;
export type Y0 = number;
export type Y1 = number;
export type Col = number;
/**
 * Edge pixels / valid pixels, 0..1
 */
export type EdgeDensity = number | null;
export type EdgeValid = boolean;
export type MeanDxPx = number | null;
export type MeanDyPx = number | null;
/**
 * Mean |residual flow| after compensation
 */
export type MotionCompPx = number | null;
export type MotionCompValid = boolean;
/**
 * Mean |flow|, px per processed-frame pair
 */
export type MotionRawPx = number | null;
/**
 * motion_raw_px / flow interval dt_s
 */
export type MotionRawPxPerS = number | null;
export type MotionValid = boolean;
export type PatchId = number;
export type Row = number;
export type ValidPixels = number;
export type Patches = PatchFeature[];
export type Height1 = number;
export type Width1 = number;
export type ProcessingEndNs = number;
export type ProcessingStartNs = number;
export type SessionId1 = string;
export type SourceFrameIndex = number | null;
export type SourceKind = string;
export type SourceTimeS = number;
export type TimeBasis = "video_pts" | "video_nominal_index" | "synthetic_nominal_index" | "host_monotonic_capture";
export type Data = number[];
export type SpacingPx = number;
/**
 * live: running session; paused: frozen while paused; historical: session ended (video/synthetic only); none: no frame data
 */
export type Freshness = "live" | "paused" | "historical" | "none";
export type Captured = number;
export type Completed = number;
/**
 * Removed from the slot by stop/shutdown
 */
export type Discarded = number;
/**
 * Processing raised an exception for this frame
 */
export type Failed = number;
export type InFlight = number;
/**
 * Publication attempts whose encoding/serialisation failed
 */
export type PublicationFailures = number;
/**
 * Encoded publications discarded at commit because the session or publication generation became obsolete
 */
export type PublicationsDiscarded = number;
/**
 * Committed publications that re-sent an already published frame, or carried status only
 */
export type PublicationsRepeat = number;
/**
 * Distinct (session, frame) results published to clients
 */
export type PublicationsUnique = number;
export type Queued = number;
/**
 * Overwritten in the capture slot by a newer frame (realtime mode)
 */
export type Superseded = number;
export type Count = number;
export type Last = number | null;
export type Max = number | null;
export type Mean = number | null;
export type P50 = number | null;
export type P95 = number | null;
export type P99 = number | null;
export type HardwareProfile = "desktop_host" | "cm4_1gb";
export type HardwareProfileNote = string;
export type LatencyNote = string;
/**
 * Look-back window for stage_ms and frame-age percentiles
 */
export type LatencyWindowS = number;
export type ProcessCpuPercent = number | null;
export type ProcessRssMb = number | null;
export type HostCpu = string;
export type HostPlatform = string;
export type LogicalCpus = number;
export type MeasurementClass = "desktop_measured";
export type Note = string;
export type Opencv = string;
export type OpencvThreads = number;
export type Python = string;
export type SessionId2 = string | null;
export type SnapshotNs = number;
export type CaptureFps = number | null;
export type Captured1 = number;
export type Completed1 = number;
export type DurationS = number;
export type EndNs = number;
/**
 * True if the session has stopped/ended; end_ns is the session end
 */
export type Frozen = boolean;
export type NominalWindowS = number;
/**
 * True if the session is younger than the nominal window
 */
export type Partial = boolean;
export type ProcessingFps = number | null;
export type PublishFps = number | null;
export type PublishedUnique = number;
export type StartNs = number;
/**
 * Invalidation generation the content was built under
 */
export type PublicationGeneration = number;
/**
 * Commit time (engine-epoch monotonic ns)
 */
export type PublishedNs = number;
/**
 * Cache commit sequence number (monotonic per engine process)
 */
export type Seq = number;
export type Type = "live";
export type Error2 = string;
/**
 * Generation of the failed attempt
 */
export type PublicationGeneration1 = number;
export type PublishedNs1 = number;
/**
 * Cache commit sequence number
 */
export type Seq1 = number;
/**
 * Session of the failed publication attempt
 */
export type SessionId3 = string | null;
export type Type1 = "error";
/**
 * Name of a registered CombinedStrategy, or 'none'.
 */
export type CombinedStrategy = string;
/**
 * Simulator plausibility check on the predicted global flow
 */
export type MaxGlobalShiftPx1 = number;
/**
 * Reference 8
 */
export type MinGoodMatches = number;
/**
 * Simulator plausibility check
 */
export type MinInlierRatio = number;
export type Mode1 = "none" | "homography_orb";
/**
 * Reference 1000
 */
export type OrbFeatures = number;
/**
 * Reference 3.0
 */
export type RansacThresholdPx = number;
/**
 * Reference default 150
 */
export type CannyHigh = number;
/**
 * Reference default 60
 */
export type CannyLow = number;
/**
 * If source time between frames exceeds this, flow history is reset.
 */
export type MaxFrameGapS = number;
/**
 * Reference: ULTRAFAST
 */
export type Preset = "ultrafast" | "fast" | "medium";
export type Mode2 = "6x4" | "4x4";
export type HardwareProfile1 = "desktop_host" | "cm4_1gb";
/**
 * Used only by reference_stretch.
 */
export type ProcessHeight = number;
export type ProcessWidth = number;
/**
 * preserve_aspect: scale to process_width, height from aspect (no padding, no crop). reference_stretch: compatibility mode, stretch to process_width x process_height like DIS.py.
 */
export type ResizeMode = "preserve_aspect" | "reference_stretch";
export type RotationDeg = 0 | 90 | 180 | 270;
/**
 * 0 = unlimited
 */
export type MaxFps = number;
/**
 * Server-assigned; increments on every accepted change.
 */
export type Revision1 = number;
export type Kind1 = "synthetic" | "video" | "webcam";
/**
 * Applies to synthetic and video sources.
 */
export type Playback = "realtime" | "every_frame";
export type Fps1 = number;
/**
 * None = endless
 */
export type FrameCount1 = number | null;
export type Height2 = number;
export type Scene = "uniform" | "static_shapes" | "translating_object" | "global_translation";
export type Seed2 = number;
export type SpeedPxPerFrame = number;
export type Width2 = number;
/**
 * File name inside the media directory (no paths).
 */
export type File = string | null;
export type Loop = boolean;
export type Backend = "auto" | "dshow" | "msmf" | "v4l2";
export type DeviceIndex = number;
export type Fps2 = number;
export type Height3 = number;
export type Width3 = number;
/**
 * Reference FLOW_VECTOR_SPACING 12
 */
export type FlowVectorSpacingPx = number;
export type JpegQuality = number;
/**
 * Presentation only: the UI mirrors images, bounds and vectors. Patch ids and feature values are unaffected (canonical unmirrored coordinates).
 */
export type MirrorDisplay = boolean;
export type PreviewFps = number;
export type SendImages = boolean;

export interface MedtSimContracts {
  CommsConfig?: CommsConfig;
  EngineStatus?: EngineStatus;
  ErrorResponse?: ErrorResponse;
  FeatureFrame?: FeatureFrame;
  LiveMessage?: LiveMessage;
  PerformanceSnapshot?: PerformanceSnapshot;
  PublisherError?: PublisherError;
  SimulatorConfig?: SimulatorConfig;
}
/**
 * This interface was referenced by `MedtSimContracts`'s JSON-Schema
 * via the `definition` "CommsConfig".
 */
export interface CommsConfig {
  manual_states?: ManualStates;
  patch?: Patch;
  pattern?: Pattern;
  profile?: Profile;
  revision?: Revision;
  seed?: Seed;
  send_hz?: SendHz;
  state?: State;
  uart?: UartConfig;
}
export interface UartConfig {
  baud?: Baud;
  corrupt_probability?: CorruptProbability;
  data_bits?: DataBits;
  delivery_delay_us?: DeliveryDelayUs;
  drop_probability?: DropProbability;
  fifo_bytes?: FifoBytes;
  parity?: Parity;
  seed?: Seed1;
  stop_bits?: StopBits;
  truncate_probability?: TruncateProbability;
}
/**
 * This interface was referenced by `MedtSimContracts`'s JSON-Schema
 * via the `definition` "EngineStatus".
 */
export interface EngineStatus {
  applied_config_revision: AppliedConfigRevision;
  epoch_wall_time: EpochWallTime;
  error: Error;
  requested_config_revision: RequestedConfigRevision;
  session_id: SessionId;
  source: SourceInfo | null;
  state: State1;
  workers_alive: WorkersAlive;
}
/**
 * This interface was referenced by `MedtSimContracts`'s JSON-Schema
 * via the `definition` "SourceInfo".
 */
export interface SourceInfo {
  description: Description;
  fps: Fps;
  frame_count: FrameCount;
  height: Height;
  kind: Kind;
  position: Position;
  width: Width;
}
/**
 * This interface was referenced by `MedtSimContracts`'s JSON-Schema
 * via the `definition` "ErrorResponse".
 */
export interface ErrorResponse {
  detail: Detail;
  error: Error1;
}
export interface Detail {
  [k: string]: unknown;
}
/**
 * Identity of a frame is (session_id, frame_id, config_revision). frame_id restarts at 0 in every session.
 *
 * This interface was referenced by `MedtSimContracts`'s JSON-Schema
 * via the `definition` "FeatureFrame".
 */
export interface FeatureFrame {
  capture_ns: CaptureNs;
  combined: CombinedOutput | null;
  combined_error: CombinedError;
  compensation: CompensationInfo;
  config_revision: ConfigRevision;
  continuity_generation: ContinuityGeneration;
  flow_interval: FlowInterval | null;
  flow_reset_reason: FlowResetReason;
  frame_id: FrameId;
  grid_cols: GridCols;
  grid_mode: GridMode;
  grid_rows: GridRows;
  normalization: FeatureNormalization;
  patches: Patches;
  processed_size: Size;
  processing_end_ns: ProcessingEndNs;
  processing_start_ns: ProcessingStartNs;
  session_id: SessionId1;
  source_frame_index: SourceFrameIndex;
  source_kind: SourceKind;
  source_size: Size;
  source_time_s: SourceTimeS;
  stage_ms: StageMs;
  time_basis: TimeBasis;
  valid_region: Bounds;
}
/**
 * This interface was referenced by `MedtSimContracts`'s JSON-Schema
 * via the `definition` "CombinedOutput".
 */
export interface CombinedOutput {
  label: Label;
  notes: Notes;
  per_patch: PerPatch;
  strategy: Strategy;
  version: Version;
}
export interface PerPatch {
  [k: string]: (number | null)[];
}
/**
 * This interface was referenced by `MedtSimContracts`'s JSON-Schema
 * via the `definition` "CompensationInfo".
 */
export interface CompensationInfo {
  good_matches: GoodMatches;
  inlier_ratio: InlierRatio;
  inliers: Inliers;
  label: Label1;
  max_global_shift_px: MaxGlobalShiftPx;
  mode: Mode;
  status: Status;
  valid_fraction: ValidFraction;
}
/**
 * This interface was referenced by `MedtSimContracts`'s JSON-Schema
 * via the `definition` "FlowInterval".
 */
export interface FlowInterval {
  capture_frame_gap: CaptureFrameGap;
  dt_s: DtS;
  host_dt_s: HostDtS;
  prev_frame_id: PrevFrameId;
  source_frame_gap: SourceFrameGap;
}
export interface FeatureNormalization {
  edge_range: EdgeRange;
  edge_unit: EdgeUnit;
  motion_display_full_scale_px: MotionDisplayFullScalePx;
  motion_unit: MotionUnit;
}
/**
 * This interface was referenced by `MedtSimContracts`'s JSON-Schema
 * via the `definition` "PatchFeature".
 */
export interface PatchFeature {
  bounds: Bounds;
  col: Col;
  edge_density: EdgeDensity;
  edge_valid: EdgeValid;
  mean_dx_px: MeanDxPx;
  mean_dy_px: MeanDyPx;
  motion_comp_px: MotionCompPx;
  motion_comp_valid: MotionCompValid;
  motion_raw_px: MotionRawPx;
  motion_raw_px_per_s: MotionRawPxPerS;
  motion_valid: MotionValid;
  patch_id: PatchId;
  row: Row;
  valid_pixels: ValidPixels;
}
/**
 * Half-open pixel bounds [x0, x1) x [y0, y1) in processed-image coordinates.
 *
 * This interface was referenced by `MedtSimContracts`'s JSON-Schema
 * via the `definition` "Bounds".
 */
export interface Bounds {
  x0: X0;
  x1: X1;
  y0: Y0;
  y1: Y1;
}
/**
 * This interface was referenced by `MedtSimContracts`'s JSON-Schema
 * via the `definition` "Size".
 */
export interface Size {
  height: Height1;
  width: Width1;
}
export interface StageMs {
  [k: string]: number;
}
/**
 * features, images and flow vectors in one message always come from the SAME (session, frame, revision).
 *
 * This interface was referenced by `MedtSimContracts`'s JSON-Schema
 * via the `definition` "LiveMessage".
 */
export interface LiveMessage {
  features: FeatureFrame | null;
  flow_comp: FlowVectors | null;
  flow_raw: FlowVectors | null;
  freshness: Freshness;
  images: Images;
  performance: PerformanceSnapshot;
  publication_generation: PublicationGeneration;
  published_ns: PublishedNs;
  seq: Seq;
  status: EngineStatus;
  type: Type;
}
/**
 * Subsampled flow for canvas drawing: flat [x, y, dx, dy, ...] in processed px.
 *
 * This interface was referenced by `MedtSimContracts`'s JSON-Schema
 * via the `definition` "FlowVectors".
 */
export interface FlowVectors {
  data: Data;
  spacing_px: SpacingPx;
}
/**
 * view name -> base64 JPEG
 */
export interface Images {
  [k: string]: string;
}
/**
 * This interface was referenced by `MedtSimContracts`'s JSON-Schema
 * via the `definition` "PerformanceSnapshot".
 */
export interface PerformanceSnapshot {
  accounting: SessionAccounting | null;
  frame_age_ms_at_processing: StatSummary;
  frame_age_ms_at_publish: StatSummary;
  hardware_profile: HardwareProfile;
  hardware_profile_note: HardwareProfileNote;
  latency_note: LatencyNote;
  latency_window_s: LatencyWindowS;
  process_cpu_percent: ProcessCpuPercent;
  process_rss_mb: ProcessRssMb;
  provenance: MeasurementProvenance;
  queue_capacity: QueueCapacity;
  queue_occupancy: QueueOccupancy;
  session_id: SessionId2;
  snapshot_ns: SnapshotNs;
  stage_ms: StageMs1;
  throughput: ThroughputWindow | null;
}
/**
 * Cumulative, disjoint frame accounting for one session.
 *
 * captured == completed + superseded + discarded + failed + queued + in_flight  (always; one lock)
 *
 * This interface was referenced by `MedtSimContracts`'s JSON-Schema
 * via the `definition` "SessionAccounting".
 */
export interface SessionAccounting {
  captured: Captured;
  completed: Completed;
  discarded: Discarded;
  discarded_by_reason: DiscardedByReason;
  failed: Failed;
  in_flight: InFlight;
  publication_failures: PublicationFailures;
  publications_discarded: PublicationsDiscarded;
  publications_repeat: PublicationsRepeat;
  publications_unique: PublicationsUnique;
  queued: Queued;
  superseded: Superseded;
}
export interface DiscardedByReason {
  [k: string]: number;
}
/**
 * This interface was referenced by `MedtSimContracts`'s JSON-Schema
 * via the `definition` "StatSummary".
 */
export interface StatSummary {
  count: Count;
  last: Last;
  max: Max;
  mean: Mean;
  p50: P50;
  p95: P95;
  p99: P99;
}
/**
 * This interface was referenced by `MedtSimContracts`'s JSON-Schema
 * via the `definition` "MeasurementProvenance".
 */
export interface MeasurementProvenance {
  host_cpu: HostCpu;
  host_platform: HostPlatform;
  logical_cpus: LogicalCpus;
  measurement_class: MeasurementClass;
  note: Note;
  opencv: Opencv;
  opencv_threads: OpencvThreads;
  python: Python;
}
export interface QueueCapacity {
  [k: string]: number;
}
export interface QueueOccupancy {
  [k: string]: number;
}
export interface StageMs1 {
  [k: string]: StatSummary;
}
/**
 * Event counts and rates over ONE common window [start_ns, end_ns] (engine-epoch monotonic ns).
 *
 * This interface was referenced by `MedtSimContracts`'s JSON-Schema
 * via the `definition` "ThroughputWindow".
 */
export interface ThroughputWindow {
  capture_fps: CaptureFps;
  captured: Captured1;
  completed: Completed1;
  duration_s: DurationS;
  end_ns: EndNs;
  frozen: Frozen;
  nominal_window_s: NominalWindowS;
  partial: Partial;
  processing_fps: ProcessingFps;
  publish_fps: PublishFps;
  published_unique: PublishedUnique;
  start_ns: StartNs;
}
/**
 * Committed only if the failed attempt's session/generation is still current (Phase 2.3).
 *
 * This interface was referenced by `MedtSimContracts`'s JSON-Schema
 * via the `definition` "PublisherError".
 */
export interface PublisherError {
  error: Error2;
  publication_generation: PublicationGeneration1;
  published_ns: PublishedNs1;
  seq: Seq1;
  session_id: SessionId3;
  type: Type1;
}
/**
 * This interface was referenced by `MedtSimContracts`'s JSON-Schema
 * via the `definition` "SimulatorConfig".
 */
export interface SimulatorConfig {
  combined_strategy: CombinedStrategy;
  compensation: CompensationConfig;
  edge: EdgeConfig;
  flow: FlowConfig;
  grid: GridConfig;
  hardware_profile: HardwareProfile1;
  preprocessing: PreprocessingConfig;
  processing: ProcessingConfig;
  revision: Revision1;
  source: SourceConfig;
  visualization: VisualizationConfig;
}
export interface CompensationConfig {
  max_global_shift_px: MaxGlobalShiftPx1;
  min_good_matches: MinGoodMatches;
  min_inlier_ratio: MinInlierRatio;
  mode: Mode1;
  orb_features: OrbFeatures;
  ransac_threshold_px: RansacThresholdPx;
}
export interface EdgeConfig {
  canny_high: CannyHigh;
  canny_low: CannyLow;
}
export interface FlowConfig {
  max_frame_gap_s: MaxFrameGapS;
  preset: Preset;
}
export interface GridConfig {
  mode: Mode2;
}
export interface PreprocessingConfig {
  process_height: ProcessHeight;
  process_width: ProcessWidth;
  resize_mode: ResizeMode;
  rotation_deg: RotationDeg;
}
export interface ProcessingConfig {
  max_fps: MaxFps;
}
export interface SourceConfig {
  kind: Kind1;
  playback: Playback;
  synthetic: SyntheticSourceConfig;
  video: VideoSourceConfig;
  webcam: WebcamSourceConfig;
}
export interface SyntheticSourceConfig {
  fps: Fps1;
  frame_count: FrameCount1;
  height: Height2;
  scene: Scene;
  seed: Seed2;
  speed_px_per_frame: SpeedPxPerFrame;
  width: Width2;
}
export interface VideoSourceConfig {
  file: File;
  loop: Loop;
}
export interface WebcamSourceConfig {
  backend: Backend;
  device_index: DeviceIndex;
  fps: Fps2;
  height: Height3;
  width: Width3;
}
export interface VisualizationConfig {
  flow_vector_spacing_px: FlowVectorSpacingPx;
  jpeg_quality: JpegQuality;
  mirror_display: MirrorDisplay;
  preview_fps: PreviewFps;
  send_images: SendImages;
}
/**
 * This interface was referenced by `MedtSimContracts`'s JSON-Schema
 * via the `definition` "CompensationConfig".
 */
export interface CompensationConfig1 {
  max_global_shift_px: MaxGlobalShiftPx1;
  min_good_matches: MinGoodMatches;
  min_inlier_ratio: MinInlierRatio;
  mode: Mode1;
  orb_features: OrbFeatures;
  ransac_threshold_px: RansacThresholdPx;
}
/**
 * This interface was referenced by `MedtSimContracts`'s JSON-Schema
 * via the `definition` "EdgeConfig".
 */
export interface EdgeConfig1 {
  canny_high: CannyHigh;
  canny_low: CannyLow;
}
/**
 * This interface was referenced by `MedtSimContracts`'s JSON-Schema
 * via the `definition` "FeatureNormalization".
 */
export interface FeatureNormalization1 {
  edge_range: EdgeRange;
  edge_unit: EdgeUnit;
  motion_display_full_scale_px: MotionDisplayFullScalePx;
  motion_unit: MotionUnit;
}
/**
 * This interface was referenced by `MedtSimContracts`'s JSON-Schema
 * via the `definition` "FlowConfig".
 */
export interface FlowConfig1 {
  max_frame_gap_s: MaxFrameGapS;
  preset: Preset;
}
/**
 * This interface was referenced by `MedtSimContracts`'s JSON-Schema
 * via the `definition` "GridConfig".
 */
export interface GridConfig1 {
  mode: Mode2;
}
/**
 * This interface was referenced by `MedtSimContracts`'s JSON-Schema
 * via the `definition` "PreprocessingConfig".
 */
export interface PreprocessingConfig1 {
  process_height: ProcessHeight;
  process_width: ProcessWidth;
  resize_mode: ResizeMode;
  rotation_deg: RotationDeg;
}
/**
 * This interface was referenced by `MedtSimContracts`'s JSON-Schema
 * via the `definition` "ProcessingConfig".
 */
export interface ProcessingConfig1 {
  max_fps: MaxFps;
}
/**
 * This interface was referenced by `MedtSimContracts`'s JSON-Schema
 * via the `definition` "SourceConfig".
 */
export interface SourceConfig1 {
  kind: Kind1;
  playback: Playback;
  synthetic: SyntheticSourceConfig;
  video: VideoSourceConfig;
  webcam: WebcamSourceConfig;
}
/**
 * This interface was referenced by `MedtSimContracts`'s JSON-Schema
 * via the `definition` "SyntheticSourceConfig".
 */
export interface SyntheticSourceConfig1 {
  fps: Fps1;
  frame_count: FrameCount1;
  height: Height2;
  scene: Scene;
  seed: Seed2;
  speed_px_per_frame: SpeedPxPerFrame;
  width: Width2;
}
/**
 * This interface was referenced by `MedtSimContracts`'s JSON-Schema
 * via the `definition` "UartConfig".
 */
export interface UartConfig1 {
  baud?: Baud;
  corrupt_probability?: CorruptProbability;
  data_bits?: DataBits;
  delivery_delay_us?: DeliveryDelayUs;
  drop_probability?: DropProbability;
  fifo_bytes?: FifoBytes;
  parity?: Parity;
  seed?: Seed1;
  stop_bits?: StopBits;
  truncate_probability?: TruncateProbability;
}
/**
 * This interface was referenced by `MedtSimContracts`'s JSON-Schema
 * via the `definition` "VideoSourceConfig".
 */
export interface VideoSourceConfig1 {
  file: File;
  loop: Loop;
}
/**
 * This interface was referenced by `MedtSimContracts`'s JSON-Schema
 * via the `definition` "VisualizationConfig".
 */
export interface VisualizationConfig1 {
  flow_vector_spacing_px: FlowVectorSpacingPx;
  jpeg_quality: JpegQuality;
  mirror_display: MirrorDisplay;
  preview_fps: PreviewFps;
  send_images: SendImages;
}
/**
 * This interface was referenced by `MedtSimContracts`'s JSON-Schema
 * via the `definition` "WebcamSourceConfig".
 */
export interface WebcamSourceConfig1 {
  backend: Backend;
  device_index: DeviceIndex;
  fps: Fps2;
  height: Height3;
  width: Width3;
}
