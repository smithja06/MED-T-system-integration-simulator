import type { CommsConfig, EngineStatus, SimulatorConfig } from "../contracts/generated";
import type { PacketRecord } from "../contracts/comms";
import type { IntegratedMessage, IntegrationConfig } from "../contracts/integrated";
import type {
  Comparison, ConstrainedComparison, ConstrainedList, ExperimentSpec, ExperimentsStatus, FrameDetail, FrameSummary,
  LaunchPreflight, LaunchSpec, LaunchStatus, PerfLive,
} from "../contracts/perf";
import type { HardwareConfig, HardwareStatus, PcaSnapshot, Registry, SavedConfig, TransportView, Validation } from "../contracts/hardware";

export interface SourcesInfo {
  synthetic_scenes: string[];
  video_files: string[];
  media_dir_configured: boolean;
  combined_strategies: string[];
}

export interface ProbedCamera {
  device_index: number;
  readable: boolean;
  width: number | null;
  height: number | null;
}

export interface FieldError {
  loc: (string | number)[];
  msg: string;
}

export class ApiError extends Error {
  status: number;
  code: string;
  fieldErrors: FieldError[];

  constructor(status: number, code: string, detail: unknown) {
    const fieldErrors = Array.isArray(detail) ? (detail as FieldError[]) : [];
    const text = typeof detail === "string" ? detail : fieldErrors.map((e) => `${e.loc.join(".")}: ${e.msg}`).join("; ");
    super(text || code);
    this.status = status;
    this.code = code;
    this.fieldErrors = fieldErrors;
  }
}

/**
 * API-01: state-changing requests carry the per-process control token in `X-MEDT-Token`.
 * The token is fetched from the backend (only served to this app's own origin), kept in memory only,
 * and refreshed once if the backend restarted (403 missing_or_invalid_token).
 */
let tokenPromise: Promise<string> | null = null;

export function resetToken() {
  tokenPromise = null;
}

async function getToken(): Promise<string> {
  if (!tokenPromise) {
    tokenPromise = (async () => {
      const res = await fetch("/api/session-token", { credentials: "same-origin" });
      if (!res.ok) throw new ApiError(res.status, "token_unavailable", "could not obtain the control token");
      return ((await res.json()) as { token: string }).token;
    })().catch((e) => {
      tokenPromise = null;
      throw e;
    });
  }
  return tokenPromise;
}

async function request<T>(method: string, path: string, body?: unknown, retry = true): Promise<T> {
  const mutating = method !== "GET";
  let res: Response;
  try {
    const headers: Record<string, string> = {};
    if (body !== undefined) headers["Content-Type"] = "application/json";
    if (mutating) headers["X-MEDT-Token"] = await getToken();
    res = await fetch(path, { method, headers, body: body === undefined ? undefined : JSON.stringify(body) });
  } catch (e) {
    if (e instanceof ApiError) throw e;
    throw new ApiError(0, "backend_unreachable", "Backend is not reachable");
  }
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    if (mutating && retry && res.status === 403 && data.error === "missing_or_invalid_token") {
      resetToken();
      return request<T>(method, path, body, false);
    }
    throw new ApiError(res.status, data.error ?? "http_error", data.detail ?? res.statusText);
  }
  return data as T;
}

export type DeepPartial<T> = { [K in keyof T]?: T[K] extends object ? DeepPartial<T[K]> : T[K] };

export const api = {
  config: () => request<SimulatorConfig>("GET", "/api/config"),
  patchConfig: (patch: DeepPartial<SimulatorConfig>) => request<SimulatorConfig>("PATCH", "/api/config", patch),
  sources: () => request<SourcesInfo>("GET", "/api/sources"),
  probeWebcams: () => request<{ cameras: ProbedCamera[] }>("POST", "/api/sources/webcams/probe?max_index=3"),
  control: (action: "start" | "stop" | "pause" | "resume" | "restart") =>
    request<EngineStatus>("POST", `/api/control/${action}`),
  // Phase 3 communications
  commsConfig: () => request<CommsConfig>("GET", "/api/comms/config"),
  patchComms: (patch: DeepPartial<CommsConfig>) => request<CommsConfig>("PATCH", "/api/comms/config", patch),
  commsControl: (action: "start" | "stop") => request<unknown>("POST", `/api/comms/${action}`),
  commsContinuous: (on: boolean) => request<unknown>("POST", `/api/comms/continuous?on=${on}`),
  commsSend: () => request<PacketRecord>("POST", "/api/comms/send"),
  commsAdvance: () => request<{ session_id: string; vt_us: number }>("POST", "/api/comms/advance"),
  commsPacket: (sessionId: string, seq: number) => request<PacketRecord>("GET", `/api/comms/packets/${encodeURIComponent(sessionId)}/${seq}`),
  // Phase 4B integrated vision-to-tactile session
  integratedConfig: () => request<IntegrationConfig>("GET", "/api/integrated/config"),
  patchIntegrated: (patch: DeepPartial<IntegrationConfig>) => request<IntegrationConfig>("PATCH", "/api/integrated/config", patch),
  integratedControl: (action: "start" | "stop" | "restart" | "pause" | "resume") =>
    request<IntegratedMessage>("POST", `/api/integrated/${action}`),
  // Phase 5A performance laboratory
  perfLive: () => request<PerfLive>("GET", "/api/perf/live"),
  experiments: () => request<ExperimentsStatus>("GET", "/api/experiments"),
  runExperiments: (runs: Partial<ExperimentSpec>[]) => request<ExperimentsStatus & { queued: string[] }>("POST", "/api/experiments/run", { runs }),
  cancelExperiments: () => request<{ cancelled_active: string | null; removed_from_queue: string[]; not_cancelled?: { id: string; reason: string } }>("POST", "/api/experiments/cancel"),
  deleteExperiment: (id: string) => request<{ deleted: boolean }>("DELETE", `/api/experiments/${encodeURIComponent(id)}`),
  compareExperiments: (ids: string[]) => request<Comparison>("GET", `/api/experiments/compare?ids=${ids.map(encodeURIComponent).join(",")}`),
  // Phase 5B constrained runs (read / import only; containers are launched by the host-side script)
  constrained: () => request<ConstrainedList>("GET", "/api/constrained"),
  compareConstrained: (ids: string[]) =>
    request<ConstrainedComparison>("GET", `/api/constrained/compare?ids=${ids.map(encodeURIComponent).join(",")}`),
  importConstrained: (record: unknown) => request<{ imported: string }>("POST", "/api/constrained/import", record),
  deleteConstrained: (id: string) => request<{ deleted: string }>("DELETE", `/api/constrained/${encodeURIComponent(id)}`),
  // ADR-0017: dashboard-started runs of the embedded workload, and per-frame review
  launchStatus: () => request<LaunchStatus>("GET", "/api/constrained/launch"),
  launchPreflight: () => request<LaunchPreflight>("GET", "/api/constrained/launch/preflight"),
  launch: (spec: LaunchSpec) => request<LaunchStatus>("POST", "/api/constrained/launch", spec),
  cancelLaunch: () => request<LaunchStatus>("POST", "/api/constrained/launch/cancel"),
  frames: (id: string) => request<FrameSummary>("GET", `/api/constrained/${encodeURIComponent(id)}/frames`),
  frame: (id: string, i: number) =>
    request<FrameDetail>("GET", `/api/constrained/${encodeURIComponent(id)}/frames/${i}`),
  // Phase 6A hardware configuration
  hardware: () => request<HardwareStatus>("GET", "/api/hardware"),
  hardwareRegistry: () => request<Registry>("GET", "/api/hardware/registry"),
  validateHardware: (cfg: HardwareConfig) => request<Validation>("POST", "/api/hardware/validate", cfg),
  activateHardware: (cfg: HardwareConfig) => request<HardwareStatus>("PUT", "/api/hardware/active", cfg),
  savedHardware: () => request<{ saved: SavedConfig[] }>("GET", "/api/hardware/saved"),
  saveHardware: (cfg: HardwareConfig) => request<{ file: string; config_id: string }>("POST", "/api/hardware/saved", cfg),
  loadHardware: (file: string) => request<HardwareConfig>("GET", `/api/hardware/saved/${encodeURIComponent(file)}`),
  deleteHardware: (file: string) => request<{ deleted: boolean }>("DELETE", `/api/hardware/saved/${encodeURIComponent(file)}`),
  serialPorts: () => request<{ ports: { device: string; description: string; hwid: string }[]; note: string }>("GET", "/api/hardware/serial/ports"),
  transport: (action: "connect" | "arm" | "disarm" | "disconnect", body: Record<string, unknown> = {}) =>
    request<TransportView>("POST", `/api/hardware/transport/${action}`, body),
  pcaControl: (body: { action: "present" | "output_enable" | "fail_next" | "recover"; controller?: number; value?: boolean; count?: number }) =>
    request<PcaSnapshot>("POST", "/api/hardware/pca9685", body),
};

export const exportUrls = {
  json: (id: string) => `/api/experiments/${encodeURIComponent(id)}/export.json`,
  csv: (ids: string[], table: "summary" | "stages" | "samples" | "timeline") =>
    `/api/experiments/export.csv?ids=${ids.map(encodeURIComponent).join(",")}&table=${table}`,
  constrainedCsv: (ids: string[]) => `/api/constrained/export.csv?ids=${ids.map(encodeURIComponent).join(",")}`,
  constrainedJson: (id: string) => `/api/constrained/${encodeURIComponent(id)}`,
  frameImage: (id: string, i: number) => `/api/constrained/${encodeURIComponent(id)}/frames/${i}/image`,
};
