/* AUTO-GENERATED from backend Pydantic contracts by scripts/export_schemas.py + json-schema-to-typescript. Do not edit. */

export type CapturedFrames = number;
export type ConfigRevision = number;
export type DroppedFrames = number;
export type EpochWallTime = number;
export type Error = string | null;
export type ProcessedFrames = number;
export type SessionId = string | null;
export type Description = string;
export type Fps = number | null;
export type FrameCount = number | null;
export type Height = number | null;
export type Kind = string;
export type Position = number | null;
export type Width = number | null;
export type State = "idle" | "running" | "paused" | "ended" | "error";
export type Error1 = string;
export type CaptureNs = number;
export type Label = string;
export type Notes = string[];
export type Strategy = string;
export type Version = string;
export type GoodMatches = number | null;
export type InlierRatio = number | null;
export type Inliers = number | null;
export type Label1 = string;
export type MaxGlobalShiftPx = number | null;
export type Mode = "none" | "homography_orb";
export type Status = "disabled" | "ok" | "no_history" | "insufficient_features" | "estimation_failed" | "implausible";
export type ConfigRevision1 = number;
/**
 * Source-time interval between the two frames
 */
export type DtS = number;
/**
 * Source frame index difference; >1 means frames were skipped
 */
export type FrameGap = number;
export type PrevFrameId = number;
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
export type Data = number[];
export type SpacingPx = number;
export type CaptureFps = number | null;
export type CapturedFrames1 = number;
export type DroppedFrames1 = number;
export type Count = number;
export type Last = number | null;
export type Max = number | null;
export type Mean = number | null;
export type P50 = number | null;
export type P95 = number | null;
export type P99 = number | null;
export type HardwareProfile = "desktop_host" | "cm4_1gb";
export type HardwareProfileNote = string;
export type ProcessCpuPercent = number | null;
export type ProcessRssMb = number | null;
export type ProcessedFrames1 = number;
export type ProcessingFps = number | null;
export type HostCpu = string;
export type HostPlatform = string;
export type LogicalCpus = number;
export type MeasurementClass = "desktop_measured";
export type Note = string;
export type Opencv = string;
export type OpencvThreads = number;
export type Python = string;
export type PublishFps = number | null;
export type WindowS = number;
export type Type = "live";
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
 * Compatibility only (main edge pipeline mirrors). Canonical coordinates are unmirrored.
 */
export type MirrorHorizontal = boolean;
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
export type Revision = number;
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
export type Seed = number;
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
export type PreviewFps = number;
export type SendImages = boolean;

export interface MedtSimContracts {
  EngineStatus?: EngineStatus;
  ErrorResponse?: ErrorResponse;
  FeatureFrame?: FeatureFrame;
  LiveMessage?: LiveMessage;
  PerformanceSnapshot?: PerformanceSnapshot;
  SimulatorConfig?: SimulatorConfig;
}
/**
 * This interface was referenced by `MedtSimContracts`'s JSON-Schema
 * via the `definition` "EngineStatus".
 */
export interface EngineStatus {
  captured_frames: CapturedFrames;
  config_revision: ConfigRevision;
  dropped_frames: DroppedFrames;
  epoch_wall_time: EpochWallTime;
  error: Error;
  processed_frames: ProcessedFrames;
  session_id: SessionId;
  source: SourceInfo | null;
  state: State;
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
 * This interface was referenced by `MedtSimContracts`'s JSON-Schema
 * via the `definition` "FeatureFrame".
 */
export interface FeatureFrame {
  capture_ns: CaptureNs;
  combined: CombinedOutput | null;
  compensation: CompensationInfo;
  config_revision: ConfigRevision1;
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
}
/**
 * This interface was referenced by `MedtSimContracts`'s JSON-Schema
 * via the `definition` "FlowInterval".
 */
export interface FlowInterval {
  dt_s: DtS;
  frame_gap: FrameGap;
  prev_frame_id: PrevFrameId;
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
 * This interface was referenced by `MedtSimContracts`'s JSON-Schema
 * via the `definition` "LiveMessage".
 */
export interface LiveMessage {
  features: FeatureFrame | null;
  flow_comp: FlowVectors | null;
  flow_raw: FlowVectors | null;
  images: Images;
  performance: PerformanceSnapshot;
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
  capture_fps: CaptureFps;
  captured_frames: CapturedFrames1;
  dropped_by_reason: DroppedByReason;
  dropped_frames: DroppedFrames1;
  frame_age_ms_at_processing: StatSummary;
  frame_age_ms_at_publish: StatSummary;
  hardware_profile: HardwareProfile;
  hardware_profile_note: HardwareProfileNote;
  process_cpu_percent: ProcessCpuPercent;
  process_rss_mb: ProcessRssMb;
  processed_frames: ProcessedFrames1;
  processing_fps: ProcessingFps;
  provenance: MeasurementProvenance;
  publish_fps: PublishFps;
  queue_capacity: QueueCapacity;
  queue_occupancy: QueueOccupancy;
  stage_ms: StageMs1;
  window_s: WindowS;
}
export interface DroppedByReason {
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
  revision: Revision;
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
  mirror_horizontal: MirrorHorizontal;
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
  seed: Seed;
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
  mirror_horizontal: MirrorHorizontal;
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
  seed: Seed;
  speed_px_per_frame: SpeedPxPerFrame;
  width: Width2;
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
