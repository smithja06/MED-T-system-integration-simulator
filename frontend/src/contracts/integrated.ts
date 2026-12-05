/**
 * Integrated vision-to-tactile message types (Phase 4B). They mirror backend/medt_sim/integration.py
 * (IntegrationCoordinator.snapshot). Checked against REAL backend output captured in
 * src/test/fixtures/integrated-*.json by src/integrated.test.tsx (key-set test), so drift fails a test.
 */
import type { NativeOutput } from "./comms";

export type IntegratedProfile = "experimental24" | "legacy16";
export type Strategy = "combined_table" | "combined_weighted" | "edge_only" | "motion_only";

export interface IntegrationConfig {
  revision: number;
  profile: IntegratedProfile;
  strategy: Strategy;
  experimental_mapping: string | null;
  legacy_mapping: string | null;
  normalization: {
    edge: { lo: number; hi: number; clip: boolean };
    motion_source: string;
    motion: { lo: number; hi: number; clip: boolean };
  };
  unavailable_policy: "no_command" | "mapping";
  motor: { omega_max_rpm: number; tau_up_s: number; tau_down_s: number; command_timeout_us: number | null };
  send_hz: number;
  uart: {
    baud: number; data_bits: number; parity: boolean; stop_bits: number; fifo_bytes: number; delivery_delay_us: number;
    drop_probability: number; corrupt_probability: number; truncate_probability: number; seed: number;
  };
  output?: "direct_erm" | "dual_pca9685";
  pca9685?: import("./hardware").Pca9685Settings;
}

export interface FrameProvenance {
  integrated_session_id: string;
  result_seq: number;
  vision_session_id: string;
  frame_id: number;
  config_revision: number;
  continuity_generation: number;
  source_kind?: string;
  source_frame_index?: number | null;
  source_time_s?: number;
  time_basis?: string;
  grid_mode: string;
  classifier_id?: string;
  classifier_strategy?: string;
  normalization_id?: string;
  mapping_id?: string | null;
  mapping_name?: string | null;
  legacy_mapping_id?: string | null;
  legacy_mapping_name?: string | null;
}

export interface PatchView {
  patch_id: number;
  row: number;
  col: number;
  edge_density: number | null;
  motion: number | null;
  motion_source: string;
  edge_norm: number | null;
  motion_norm: number | null;
  category: string | null;
  valid: boolean;
  reasons: string[];
  wire_state: number | null;
  command: { off: boolean; intensity_level: number | null; duty: number; pattern: string | null; pattern_kind: string | null } | null;
  legacy_state: number | null;
}

export interface Classification {
  result_seq: number;
  provenance: FrameProvenance;
  actionable: boolean;
  states: number[] | null;
  reason: string | null;
  patches: PatchView[] | null;
  grid_rows: number;
  grid_cols: number;
  classify_ms: number;
  classified_wall: number;
  capture_to_classified_ms: number | null;
}

export interface Application {
  index: number;
  packet_seq: number;
  wire_frame_id: number;
  vt_applied_us: number;
  vt_motor_us?: number;
  states: number[];
  result_seq: number | null;
  frame_id: number | null;
  vision_session_id: string | null;
  basis: string | null;
  frame_provenance: string | null;
  reason?: string;
}

export interface IntegratedPacket {
  packet_seq: number;
  wire_frame_id: number;
  states: number[];
  result_seq: number | null;
  frame_id: number | null;
  vt_enqueue_us: number;
  vt_delivered_us: number | null;
  vt_applied_us: number | null;
  stage: string;
  result: string | null;
  reason: string | null;
  reason_basis: string | null;
  fault: string | null;
  wire_bytes: number;
  decoded_states: number[] | null;
  frame_provenance: string | null;
}

export interface MotorChannel {
  off: boolean;
  duty: number;
  pattern: string;
  on_ms: number;
  off_ms: number;
  active: boolean;
  expired: boolean;
  gate_on: boolean;
  speed_norm: number;
  omega_rpm: number;
  command_t_us: number | null;
}

export interface IntegratedComms {
  session_id: string;
  state: string;
  error: string | null;
  vt_us: number;
  settled_us: number;
  counts: Record<string, number>;
  uart: IntegrationConfig["uart"];
  send_hz: number;
  valid_nibbles: number[];
  no_command_reason: string | null;
  fifo_bytes: number;
  in_flight: number;
  native_failed: string | null;
  packets: IntegratedPacket[];
  output: (NativeOutput & Record<string, unknown>) | Record<string, unknown> | null;
  output_authority: string;
}

export interface IntegratedSessionInfo {
  id: string;
  profile: IntegratedProfile;
  rows: number;
  cols: number;
  config: IntegrationConfig;
  normalization: IntegrationConfig["normalization"];
  classifier_id: string;
  classifier_strategy: Strategy;
  normalization_id: string;
  mapping_id: string | null;
  mapping_name: string | null;
  mapping_label: string | null;
  legacy_mapping_id: string | null;
  legacy_mapping_name: string | null;
  legacy_mapping_label: string | null;
  vision_session_id: string | null;
  vision_sessions: string[];
  vision_state: string | null;
  comms_session_id: string | null;
  started_wall: number;
}

export interface IntegratedMessage {
  type: "integrated";
  seq: number;
  epoch_wall_time: number;
  requested_config: IntegrationConfig;
  options: {
    strategies: Strategy[];
    experimental_mappings: string[];
    legacy_mappings: string[];
    defaults: Record<Strategy, [string, string]>;
    live_fields: string[];
    example_label: string;
  };
  native: { available: boolean; reason: string | null; label: string };
  current: boolean;
  state: string;
  error: string | null;
  session: IntegratedSessionInfo | null;
  classification?: Classification | null;
  last_actionable_seq?: number | null;
  decisions?: { result_seq: number; actionable: boolean; reason: string | null; classify_ms: number; frame_id: number; vision_session_id: string }[];
  applications?: Application[];
  skipped_applications?: Application[];
  counts?: Record<string, number>;
  /** Phase 4B.1 (TD-15): false once receiver-applied events were lost between coordinator polls. */
  trajectory?: { complete: boolean; lost_events: number; note: string | null };
  metrics?: { classification_hz: number | null; classify_ms_mean: number | null; motor_t_us: number };
  motors?: {
    t_us: number; channels: MotorChannel[]; params: IntegrationConfig["motor"]; trace: [number, number[]][]; note: string;
    /** Phase 6A: output hardware model (dual_pca9685 adds the modeled controller layer). */
    output?: "direct_erm" | "dual_pca9685"; pca9685?: import("./hardware").PcaSnapshot | null;
  } | null;
  comms?: IntegratedComms | null;
}
