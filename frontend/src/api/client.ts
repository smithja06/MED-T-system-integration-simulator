import type { EngineStatus, SimulatorConfig } from "../contracts/generated";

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

async function request<T>(method: string, path: string, body?: unknown): Promise<T> {
  let res: Response;
  try {
    res = await fetch(path, {
      method,
      headers: body === undefined ? undefined : { "Content-Type": "application/json" },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
  } catch {
    throw new ApiError(0, "backend_unreachable", "Backend is not reachable");
  }
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new ApiError(res.status, data.error ?? "http_error", data.detail ?? res.statusText);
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
};
