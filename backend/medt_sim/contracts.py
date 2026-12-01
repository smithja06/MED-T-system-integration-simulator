"""Authoritative data contracts (simulator-specific).

Pydantic models here are the single source of truth. The frontend types in
``frontend/src/contracts/generated.ts`` are generated from the JSON Schema that
``scripts/export_schemas.py`` writes; ``test_contracts.py`` fails if they drift.

Conventions
-----------
* ``*_ns`` timestamps: monotonic nanoseconds (``time.perf_counter_ns``)
  relative to the engine epoch (``EngineStatus.epoch_wall_time``).
* ``None`` means "not computed / unavailable". It is never a stand-in for 0.
* Patch ids are row-major: ``patch_id = row * cols + col`` on the
  unmirrored, rotation-corrected processed image.
"""
from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, model_validator

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

GridMode = Literal["6x4", "4x4"]
GRID_SHAPES: dict[str, tuple[int, int]] = {"6x4": (6, 4), "4x4": (4, 4)}

SyntheticScene = Literal["uniform", "static_shapes", "translating_object", "global_translation"]
PlaybackMode = Literal["realtime", "every_frame"]
DisPreset = Literal["ultrafast", "fast", "medium"]
CompensationMode = Literal["none", "homography_orb"]
HardwareProfileId = Literal["desktop_host", "cm4_1gb"]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", json_schema_serialization_defaults_required=True)


class SyntheticSourceConfig(_Strict):
    scene: SyntheticScene = "global_translation"
    width: int = Field(640, ge=64, le=1920)
    height: int = Field(480, ge=64, le=1920)
    fps: float = Field(30.0, gt=0, le=240)
    speed_px_per_frame: float = Field(2.0, ge=-64, le=64)
    seed: int = Field(1234, ge=0)
    frame_count: Optional[int] = Field(None, ge=2, description="None = endless")


class VideoSourceConfig(_Strict):
    file: Optional[str] = Field(None, description="File name inside the media directory (no paths).")
    loop: bool = False

    @model_validator(mode="after")
    def _no_paths(self):
        if self.file is not None and (("/" in self.file) or ("\\" in self.file) or self.file.startswith(".")):
            raise ValueError("file must be a bare file name inside the media directory")
        return self


class WebcamSourceConfig(_Strict):
    device_index: int = Field(0, ge=0, le=16)
    width: int = Field(640, ge=160, le=3840)
    height: int = Field(480, ge=120, le=2160)
    fps: float = Field(30.0, gt=0, le=120)
    backend: Literal["auto", "dshow", "msmf", "v4l2"] = "auto"


class SourceConfig(_Strict):
    kind: Literal["synthetic", "video", "webcam"] = "synthetic"
    playback: PlaybackMode = Field("realtime", description="Applies to synthetic and video sources.")
    synthetic: SyntheticSourceConfig = SyntheticSourceConfig()
    video: VideoSourceConfig = VideoSourceConfig()
    webcam: WebcamSourceConfig = WebcamSourceConfig()


class PreprocessingConfig(_Strict):
    resize_mode: Literal["preserve_aspect", "reference_stretch"] = Field(
        "preserve_aspect",
        description="preserve_aspect: scale to process_width, height from aspect (no padding, no crop). "
        "reference_stretch: compatibility mode, stretch to process_width x process_height like DIS.py.",
    )
    process_width: int = Field(320, ge=64, le=1920)
    process_height: int = Field(426, ge=64, le=1920, description="Used only by reference_stretch.")
    rotation_deg: Literal[0, 90, 180, 270] = 0
    # Phase 2.1 (CV-01): mirroring is no longer a processing option. Features are always computed on the
    # canonical unmirrored image; see VisualizationConfig.mirror_display for presentation mirroring.


class GridConfig(_Strict):
    mode: GridMode = "6x4"


class EdgeConfig(_Strict):
    canny_low: int = Field(60, ge=0, le=1000, description="Reference default 60")
    canny_high: int = Field(150, ge=1, le=1000, description="Reference default 150")

    @model_validator(mode="after")
    def _order(self):
        if self.canny_low >= self.canny_high:
            raise ValueError("canny_low must be less than canny_high")
        return self


class FlowConfig(_Strict):
    preset: DisPreset = Field("ultrafast", description="Reference: ULTRAFAST")
    max_frame_gap_s: float = Field(
        0.5, gt=0, le=10, description="If source time between frames exceeds this, flow history is reset."
    )


class CompensationConfig(_Strict):
    mode: CompensationMode = "none"
    orb_features: int = Field(1000, ge=50, le=10000, description="Reference 1000")
    min_good_matches: int = Field(8, ge=4, le=1000, description="Reference 8")
    ransac_threshold_px: float = Field(3.0, gt=0, le=50, description="Reference 3.0")
    min_inlier_ratio: float = Field(0.3, ge=0, le=1, description="Simulator plausibility check")
    max_global_shift_px: float = Field(
        100.0, gt=0, description="Simulator plausibility check on the predicted global flow"
    )


class ProcessingConfig(_Strict):
    max_fps: float = Field(0.0, ge=0, le=240, description="0 = unlimited")


class VisualizationConfig(_Strict):
    preview_fps: float = Field(10.0, ge=1, le=30)
    jpeg_quality: int = Field(70, ge=20, le=95)
    flow_vector_spacing_px: int = Field(12, ge=4, le=64, description="Reference FLOW_VECTOR_SPACING 12")
    send_images: bool = True
    mirror_display: bool = Field(
        False, description="Presentation only: the UI mirrors images, bounds and vectors. Patch ids and "
        "feature values are unaffected (canonical unmirrored coordinates)."
    )


class SimulatorConfig(_Strict):
    revision: int = Field(0, description="Server-assigned; increments on every accepted change.")
    source: SourceConfig = SourceConfig()
    preprocessing: PreprocessingConfig = PreprocessingConfig()
    grid: GridConfig = GridConfig()
    edge: EdgeConfig = EdgeConfig()
    flow: FlowConfig = FlowConfig()
    compensation: CompensationConfig = CompensationConfig()
    processing: ProcessingConfig = ProcessingConfig()
    visualization: VisualizationConfig = VisualizationConfig()
    hardware_profile: HardwareProfileId = "desktop_host"
    combined_strategy: str = Field("none", description="Name of a registered CombinedStrategy, or 'none'.")


# ---------------------------------------------------------------------------
# Feature output
# ---------------------------------------------------------------------------


class Size(_Strict):
    width: int
    height: int


class Bounds(_Strict):
    """Half-open pixel bounds [x0, x1) x [y0, y1) in processed-image coordinates."""

    x0: int
    y0: int
    x1: int
    y1: int


class PatchFeature(_Strict):
    patch_id: int
    row: int
    col: int
    bounds: Bounds
    valid_pixels: int
    edge_density: Optional[float] = Field(None, description="Edge pixels / valid pixels, 0..1")
    motion_raw_px: Optional[float] = Field(None, description="Mean |flow|, px per processed-frame pair")
    motion_raw_px_per_s: Optional[float] = Field(None, description="motion_raw_px / flow interval dt_s")
    mean_dx_px: Optional[float] = None
    mean_dy_px: Optional[float] = None
    motion_comp_px: Optional[float] = Field(None, description="Mean |residual flow| after compensation")
    edge_valid: bool
    motion_valid: bool
    motion_comp_valid: bool


TimeBasis = Literal["video_pts", "video_nominal_index", "synthetic_nominal_index", "host_monotonic_capture"]


class FlowInterval(_Strict):
    prev_frame_id: int
    capture_frame_gap: int = Field(description="Difference of engine frame ids (captures). >1: captured frames were "
                                               "superseded between the processed pair")
    source_frame_gap: Optional[int] = Field(None, description="Source frame-index difference; None when the source "
                                                              "has no frame index (webcam)")
    dt_s: float = Field(description="Interval between the two frames on the source time basis (see time_basis)")
    host_dt_s: float = Field(description="Interval between the two host capture timestamps (monotonic)")


class CompensationInfo(_Strict):
    mode: CompensationMode
    status: Literal["disabled", "ok", "no_history", "insufficient_features", "estimation_failed", "implausible",
                    "invalid_transform"]
    good_matches: Optional[int] = None
    inliers: Optional[int] = None
    inlier_ratio: Optional[float] = None
    max_global_shift_px: Optional[float] = None
    valid_fraction: Optional[float] = Field(None, description="Fraction of predicted global-flow pixels that are finite")
    label: str = "Experimental (production-derived ORB+RANSAC homography from DIS_SubtractRotation.py)"


class FeatureNormalization(_Strict):
    edge_unit: str = "fraction (edge pixels / valid pixels)"
    edge_range: tuple[float, float] = (0.0, 1.0)
    motion_unit: str = "px per processed-frame pair"
    motion_display_full_scale_px: float = Field(20.0, description="Reference MAX_RELATIVE_MOTION_PX (display only)")


class CombinedOutput(_Strict):
    strategy: str
    version: str
    label: str
    per_patch: dict[str, list[Optional[float]]] = {}
    notes: list[str] = []


class FeatureFrame(_Strict):
    """Identity of a frame is (session_id, frame_id, config_revision). frame_id restarts at 0 in every session."""

    frame_id: int
    session_id: str
    config_revision: int = Field(description="Revision of the configuration actually applied to this frame")
    continuity_generation: int = Field(description="Flow is only computed between frames of the same generation")
    source_kind: str
    source_frame_index: Optional[int]
    source_time_s: float
    time_basis: TimeBasis
    capture_ns: int
    processing_start_ns: int
    processing_end_ns: int
    source_size: Size
    processed_size: Size
    valid_region: Bounds
    grid_mode: GridMode
    grid_rows: int
    grid_cols: int
    flow_interval: Optional[FlowInterval]
    flow_reset_reason: Optional[str] = Field(None, description="Why this frame has no flow history, if so")
    compensation: CompensationInfo
    normalization: FeatureNormalization = FeatureNormalization()
    stage_ms: dict[str, float]
    patches: list[PatchFeature]
    combined: Optional[CombinedOutput] = None
    combined_error: Optional[str] = Field(None, description="Strategy failure or invalid output; features remain valid")


# ---------------------------------------------------------------------------
# Telemetry / status
# ---------------------------------------------------------------------------


class StatSummary(_Strict):
    count: int
    last: Optional[float]
    mean: Optional[float]
    p50: Optional[float]
    p95: Optional[float]
    p99: Optional[float]
    max: Optional[float]


class MeasurementProvenance(_Strict):
    measurement_class: Literal["desktop_measured"] = "desktop_measured"
    host_platform: str
    host_cpu: str
    logical_cpus: int
    python: str
    opencv: str
    opencv_threads: int
    note: str


class ThroughputWindow(_Strict):
    """Event counts and rates over ONE common window [start_ns, end_ns] (engine-epoch monotonic ns)."""

    start_ns: int
    end_ns: int
    duration_s: float
    nominal_window_s: float
    partial: bool = Field(description="True if the session is younger than the nominal window")
    frozen: bool = Field(description="True if the session has stopped/ended; end_ns is the session end")
    captured: int
    completed: int
    published_unique: int
    capture_fps: Optional[float]
    processing_fps: Optional[float]
    publish_fps: Optional[float]


class SessionAccounting(_Strict):
    """Cumulative, disjoint frame accounting for one session.

    captured == completed + superseded + discarded + failed + queued + in_flight  (always; one lock)
    """

    captured: int
    completed: int
    superseded: int = Field(description="Overwritten in the capture slot by a newer frame (realtime mode)")
    discarded: int = Field(description="Removed from the slot by stop/shutdown")
    failed: int = Field(description="Processing raised an exception for this frame")
    queued: int
    in_flight: int
    discarded_by_reason: dict[str, int]
    publications_unique: int = Field(description="Distinct (session, frame) results published to clients")
    publications_repeat: int = Field(description="Committed publications that re-sent an already published "
                                                 "frame, or carried status only")
    publication_failures: int = Field(0, description="Publication attempts whose encoding/serialisation failed")
    publications_discarded: int = Field(0, description="Encoded publications discarded at commit because the "
                                                       "session or publication generation became obsolete")


class PerformanceSnapshot(_Strict):
    session_id: Optional[str]
    snapshot_ns: int
    throughput: Optional[ThroughputWindow]
    accounting: Optional[SessionAccounting]
    latency_window_s: float = Field(description="Look-back window for stage_ms and frame-age percentiles")
    stage_ms: dict[str, StatSummary]
    frame_age_ms_at_processing: StatSummary
    frame_age_ms_at_publish: StatSummary
    latency_note: str = "Pipeline processing time on the host. NOT camera-to-motor end-to-end latency."
    queue_occupancy: dict[str, int]
    queue_capacity: dict[str, int]
    process_cpu_percent: Optional[float]
    process_rss_mb: Optional[float]
    provenance: MeasurementProvenance
    hardware_profile: HardwareProfileId
    hardware_profile_note: str


EngineState = Literal["idle", "running", "paused", "ended", "stopping", "retiring", "error"]


class SourceInfo(_Strict):
    kind: str
    description: str
    width: Optional[int] = None
    height: Optional[int] = None
    fps: Optional[float] = None
    frame_count: Optional[int] = None
    position: Optional[int] = None


class EngineStatus(_Strict):
    state: EngineState
    session_id: Optional[str]
    error: Optional[str]
    source: Optional[SourceInfo]
    requested_config_revision: int = Field(description="Latest accepted configuration")
    applied_config_revision: Optional[int] = Field(description="Revision the current session's processing has applied")
    epoch_wall_time: float
    workers_alive: int = Field(description="Live capture/processing threads owned by the engine (any session)")


class FlowVectors(_Strict):
    """Subsampled flow for canvas drawing: flat [x, y, dx, dy, ...] in processed px."""

    spacing_px: int
    data: list[float]


Freshness = Literal["live", "paused", "historical", "none"]


class LiveMessage(_Strict):
    """features, images and flow vectors in one message always come from the SAME (session, frame, revision)."""

    type: Literal["live"] = "live"
    seq: int = Field(description="Cache commit sequence number (monotonic per engine process)")
    published_ns: int = Field(description="Commit time (engine-epoch monotonic ns)")
    publication_generation: int = Field(description="Invalidation generation the content was built under")
    status: EngineStatus
    freshness: Freshness = Field(description="live: running session; paused: frozen while paused; historical: "
                                             "session ended (video/synthetic only); none: no frame data")
    features: Optional[FeatureFrame]
    performance: PerformanceSnapshot
    images: dict[str, str] = Field(default_factory=dict, description="view name -> base64 JPEG")
    flow_raw: Optional[FlowVectors] = None
    flow_comp: Optional[FlowVectors] = None


class PublisherError(_Strict):
    """Committed only if the failed attempt's session/generation is still current (Phase 2.3)."""

    type: Literal["error"] = "error"
    seq: int = Field(description="Cache commit sequence number")
    session_id: Optional[str] = Field(None, description="Session of the failed publication attempt")
    publication_generation: int = Field(0, description="Generation of the failed attempt")
    published_ns: int
    error: str


class ErrorResponse(_Strict):
    error: str
    detail: object = None


from .comms.runtime import CommsConfig  # noqa: E402  (Phase 3: typed comms configuration for the frontend)

SCHEMA_MODELS = [SimulatorConfig, FeatureFrame, PerformanceSnapshot, EngineStatus, LiveMessage, PublisherError,
                 ErrorResponse, CommsConfig]
