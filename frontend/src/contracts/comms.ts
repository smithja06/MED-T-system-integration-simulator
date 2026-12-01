/**
 * Communications message types (Phase 3).
 *
 * CommsConfig is GENERATED from the backend Pydantic model (generated.ts). The snapshot/packet shapes below mirror
 * backend/medt_sim/comms/runtime.py (CommsEngine.snapshot, CommsEngine._tick). They are checked against REAL backend
 * output captured in src/test/fixtures/comms-*.json by src/comms.test.tsx (key-set test), so drift fails a test.
 */
import type { CommsConfig } from "./generated";

export type CommsProfile = "legacy16" | "experimental24";

export interface PacketSummary {
  session_id: string;
  packet_seq: number;
  wire_frame_id: number;
  command_id: number;
  vt_enqueue_us: number;
  wire_bytes: number;
  receiver_profile: CommsProfile;
  result: string;
  fault: string | null;
  reason: string | null;
  reason_basis: string | null;
}

export interface PacketRecord extends PacketSummary {
  config_revision: number;
  source_type: string;
  source_frame: unknown | null;
  patch_count: number;
  states: number[];
  raw_hex: string;
  packed_hex: string;
  crc: number;
  wire_hex: string;
  transmitted_hex: string;
  serialization_us: number;
  vt_tx_start_us: number | null;
  vt_rx_complete_us: number | null;
  host_enqueue_ns: number;
  fault_detail: string | null;
  decoded_frame_id: number | null;
  decoded_states: number[] | null;
  output_vt_us: number | null;
  ipc_ms: number | null;
}

export interface NativeOutput {
  packet_seq: number;
  depth: number[];
  blink: number[];
  led_on: number[];
  now_us: number;
  window_us: number;
  loops: number;
  events: { gpio: number; pca: number; freq: number };
  tail: [number, string, number, number][];
  rx_pending: number;
  input_index: number;
  discarding: boolean;
  mapping_note: string;
}

export interface ExperimentalOutput {
  packet_seq: number;
  states: number[];
  rows: number;
  cols: number;
  applied_frames: number;
  intensity_percent: number[];
  blink_level: number[];
  output_note: string;
}

export interface CommsMessage {
  type: "comms";
  seq: number;
  generation: number;
  epoch_wall_time: number;
  state: "idle" | "running" | "stopping" | "retiring" | "stopped" | "error";
  error: string | null;
  requested_config: CommsConfig;
  native: { available: boolean; reason: string | null; label: string };
  labels: Record<CommsProfile, string>;
  session: null | {
    id: string; config: CommsConfig; continuous: boolean; vt_us: number; packet_seq_next: number; wire_id_next: number;
    rows: number; cols: number; label: string;
  };
  counts?: Record<string, number>;
  uart_faults?: Record<string, number>;
  fifo_bytes?: number;
  fifo_capacity?: number;
  tx_rate_hz_host?: number | null;
  rate_window_s?: number;
  native_host?: null | { alive: boolean; failed: string | null; requests: number; exit: string | null; ipc_ms_p50: number | null; ipc_ms_p95: number | null };
  last_accepted_seq?: number | null;
  output?: NativeOutput | ExperimentalOutput | null;
  packets?: PacketSummary[];
}

export const LEGACY_STATES = [0, 1, 2, 4, 5, 6, 8, 9, 10] as const;
export const INTENSITY: Record<number, number> = { 0: 25, 1: 60, 2: 100 };
export const BLINK_HZ: Record<number, number> = { 0: 1, 1: 2, 2: 4 };

export function describeState(s: number): string {
  return `${INTENSITY[s & 3] ?? "?"}% · ${BLINK_HZ[s >> 2] ?? "?"} Hz`;
}
