/** Phase 6A hardware configuration contracts (mirror backend/medt_sim/hardware/profiles.py and manager.py). */
export type ModuleId = "pi_zero" | "pi_zero_2_w" | "cm4" | "cm5" | "custom";
export type ComputeMode = "virtual_desktop" | "docker" | "physical_pi";
export type ReceiverMode = "virtual" | "physical_esp32";
export type OutputProfile = "legacy_led" | "direct_erm" | "dual_pca9685";
export type ReceiverFirmware = "legacy_led_sketch" | "user_test_firmware_24";

export interface Pca9685Settings {
  address_a: number; address_b: number; carrier_hz: number; oscillator_hz: number; i2c_hz: number;
  failure_policy: "hold" | "disable_outputs";
}

export interface HardwareConfig {
  schema_version: 1;
  name: string;
  module: ModuleId;
  ram_mib: number;
  custom: { name: string; cores: number; architecture: string; isa: string; notes: string } | null;
  resources: { app_memory_mib: number | null; cpu_quota: number | null; cpuset: string | null; cv_threads: number | null;
    swap: "disabled" | "host_default" };
  compute_mode: ComputeMode;
  receiver_mode: ReceiverMode;
  receiver_firmware: ReceiverFirmware;
  output: OutputProfile;
  pca9685: Pca9685Settings;
  serial: { port: string | null; baud: number; write_timeout_s: number };
}

export interface ModuleSpec {
  id: ModuleId; name: string; soc: string | null; cpu: string | null; cores: number; clock_ghz: number | null; isa: string;
  ram_options_mib: number[]; default_ram_mib: number; docker_platform: string | null; source: string; notes: string[];
}

export interface Firmware { label: string; patches: number; outputs: OutputProfile[]; in_repository: boolean; note: string }

export interface Registry {
  modules: ModuleSpec[]; compute_modes: ComputeMode[]; receiver_modes: ReceiverMode[]; outputs: OutputProfile[];
  firmware: Record<ReceiverFirmware, Firmware>; tactile_profile: Record<OutputProfile, string>;
  supported_bauds: number[]; approved_baud: number; default_app_memory_fraction: number;
  presets: Record<string, HardwareConfig>; verified_utc: string;
}

export interface Describe {
  config_id: string;
  nominal: { module: ModuleId; name: string; soc: string | null; cpu: string | null; cores: number; clock_ghz: number | null;
    isa: string; architecture: string | null; ram_mib: number; ram_options_mib: number[]; source: string; notes: string[] };
  requested: { app_memory_mib: number; app_memory_basis: string; reserved_mib: number; cpu_quota: number;
    cpuset: string | null; cv_threads: number | null; cv_threads_mode: string; swap: string };
  tactile_profile: string;
  enforcement: string;
  pca9685: { prescale: number; requested_carrier_hz: number; effective_carrier_hz: number } | null;
  receiver_firmware: Firmware | null;
}

export type CapabilityStatus = "available" | "requires_configuration" | "requires_hardware" | "unsupported"
  | "unverified_on_physical_hardware" | "connected" | "connection_failed";

export interface Combination {
  id: string; compute: ComputeMode; receiver: ReceiverMode; status: CapabilityStatus; path: string; notes: string[];
  selected: boolean;
}

export interface Capabilities {
  combinations: Combination[]; docker_cli: boolean; raspberry_pi: string | null; serial_ports: string[];
  native_receiver: { available: boolean; reason?: string | null } & Record<string, unknown>;
}

export interface TransportStatus {
  state: "disconnected" | "connected" | "armed" | "failed" | "closing";
  error: string | null; last_error_utc: string | null;
  sink: { kind: string; physical: boolean; endpoint: string; port?: string; baud?: number };
  expected_patches: number | null; connected_utc: string | null; armed_utc: string | null; last_write_utc: string | null;
  queue_depth: number; queue_max: number; write_ms_max: number; counts: Record<string, number>; evidence: string;
}

export interface TransportView {
  status: TransportStatus | null; error: string | null;
  arm: {
    utc: string; output: OutputProfile; output_class: "led" | "motor_capable" | "unknown"; basis: string;
    physical_endpoint: boolean; acknowledgement_required: boolean; output_shutdown_acknowledged_by_user: boolean;
    note: string;
  } | null;
  warnings: string[];
  final?: TransportStatus | null;
}

export interface SavedConfig { file: string; name?: string; module?: ModuleId; ram_mib?: number; config_id?: string;
  valid: boolean; error?: string }

export interface HardwareStatus {
  active: HardwareConfig; describe: Describe; activated_utc: string | null;
  applied: { cv_threads_requested: number | null; cv_threads_applied: number; applied_utc: string | null; basis: string;
    auto_default: number };
  busy: string | null; enforcement: string; capabilities: Capabilities; transport: TransportView;
  saved: SavedConfig[]; launcher: Record<string, string>;
}

export interface Validation {
  valid: true; config: HardwareConfig; describe: Describe; capabilities: Capabilities; launcher: Record<string, string>;
  enforcement: string;
}

export interface PcaChannel {
  patch: number; controller: "A" | "B"; address: string; channel: number; requested_duty: number; applied: boolean;
  effective_duty: number | null; on: number; off: number; full_on: boolean; full_off: boolean; speed_norm: number;
  omega_rpm: number;
}

export interface PcaController {
  name: "A" | "B"; address: string; present: boolean; status: string; initialised: boolean; error: string | null;
  output_enabled: boolean; sleeping: boolean; prescale: number; effective_carrier_hz: number; spare_channels: number[];
}

export interface PcaSnapshot {
  controllers: PcaController[]; requested_carrier_hz: number; prescale: number; effective_carrier_hz: number;
  i2c: { hz: number; transactions: number; ok: number; nack: number; data_bytes: number; busy_us: number;
    failed_writes: number; last: { seq: number; address: number; register: number; n_data: number; start_us: number;
      end_us: number; ok: boolean; error: string | null }[] };
  failure_policy: string; note: string; channels: PcaChannel[]; writes: number; undefined_outputs: number;
  t_us: number; assumptions: string[];
}
