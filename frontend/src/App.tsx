import { useCallback, useEffect, useState } from "react";
import { ApiError, api, type SourcesInfo } from "./api/client";
import { ConfigPanel } from "./components/ConfigPanel";
import type { SimulatorConfig } from "./contracts/generated";
import { useLiveStream, type LiveStream } from "./hooks/useLiveStream";
import type { ImageDecoder } from "./hooks/usePresentation";
import { LiveWorkspace } from "./workspaces/LiveWorkspace";
import { CommsWorkspace } from "./workspaces/CommsWorkspace";
import { useCommsStream, type CommsStream } from "./hooks/useCommsStream";
import { IntegratedWorkspace } from "./workspaces/IntegratedWorkspace";
import { useIntegratedStream, type IntegratedStream } from "./hooks/useIntegratedStream";
import { PerformanceWorkspace } from "./workspaces/PerformanceWorkspace";
import { HardwareWorkspace } from "./workspaces/HardwareWorkspace";

const WORKSPACES = [
  { id: "live", label: "Live simulation", phase: null },
  { id: "comms", label: "Communications", phase: null },
  { id: "integrated", label: "Integrated pipeline", phase: null },
  { id: "performance", label: "Performance lab", phase: null },
  { id: "hardware", label: "Hardware", phase: null },
  { id: "experiments", label: "Experiments", phase: "Phase 6" },
];

type Action = "start" | "stop" | "pause" | "resume" | "restart";

export function App() {
  return <Shell live={useLiveStream()} comms={useCommsStream()} integrated={useIntegratedStream()} />;
}

const NO_COMMS: CommsStream = { connection: "closed", synced: false, message: null };
const NO_INTEGRATED: IntegratedStream = { connection: "closed", synced: false, message: null };
type WorkspaceId = "live" | "comms" | "integrated" | "performance" | "hardware";

export function Shell({ live, decoder, comms = NO_COMMS, integrated = NO_INTEGRATED }:
  { live: LiveStream; decoder?: ImageDecoder; comms?: CommsStream; integrated?: IntegratedStream }) {
  const [workspace, setWorkspace] = useState<WorkspaceId>("live");
  const [config, setConfig] = useState<SimulatorConfig | null>(null);
  const [sources, setSources] = useState<SourcesInfo | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      const [c, s] = await Promise.all([api.config(), api.sources()]);
      setConfig(c);
      setSources(s);
      setLoadError(null);
    } catch (e) {
      setLoadError(e instanceof Error ? e.message : String(e));
    }
  }, []);
  useEffect(() => { void load(); }, [load]);
  // keep config in sync when another client (or a restart) changed it
  const rev = live.message?.status.requested_config_revision;
  // Only a NEWER live revision triggers a reload; a stale WebSocket status (older revision) must not, or the
  // reload loop would keep resetting the configuration panel while the user edits it.
  useEffect(() => { if (rev != null && config && rev > config.revision) void load(); }, [rev, config, load]);

  const status = live.message?.status ?? null;
  const state = status?.state ?? "unknown";

  const act = async (a: Action) => {
    setActionError(null);
    try {
      await api.control(a);
    } catch (e) {
      setActionError(e instanceof ApiError ? `${a}: ${e.message}` : String(e));
    }
  };

  const setGrid = async (mode: "6x4" | "4x4") => {
    try {
      setConfig(await api.patchConfig({ grid: { mode } }));
    } catch (e) {
      setActionError(e instanceof Error ? e.message : String(e));
    }
  };

  const running = state === "running" || state === "paused";
  const perf = live.message?.performance;

  return (
    <div className="app">
      <header className="topbar">
        <div className="brand">
          <span className="logo" aria-hidden>◧</span>
          <div>
            <div className="brand-name">MED-T System Integration Simulator</div>
            <div className="brand-sub">Sensory Substitution · engineering workstation</div>
          </div>
        </div>
        <div className="status-strip">
          <span className={`pill conn-${live.connection}`} data-testid="connection">
            {live.connection === "open" ? "Live link" : live.connection === "connecting" ? "Connecting…" : `Disconnected${live.retryInMs ? ` · retry ${Math.round(live.retryInMs / 100) / 10}s` : ""}`}
          </span>
          <span className={`pill state-${state}`} data-testid="engine-state">Engine: {state}</span>
          <span className="pill neutral" title="Selected input source">{status?.source?.description ?? config?.source.kind ?? "—"}</span>
          <span className="pill neutral mono" title="Requested (latest accepted) / applied by the running session" data-testid="revisions">
            rev {status?.requested_config_revision ?? "—"}{status?.applied_config_revision != null && status.applied_config_revision !== status.requested_config_revision ? ` (applied ${status.applied_config_revision})` : ""}
          </span>
          <span className={`pill ${perf?.hardware_profile === "cm4_1gb" ? "warn" : "neutral"}`} title={perf?.hardware_profile_note}>
            {perf?.hardware_profile === "cm4_1gb" ? "Profile: CM4 1 GB (no model)" : "Profile: desktop host"} · measured on host
          </span>
        </div>
        <div className="controls" role="group" aria-label="Engine controls">
          <button type="button" className="primary" disabled={running || live.connection !== "open"} onClick={() => act("start")}>Start</button>
          {state === "paused"
            ? <button type="button" onClick={() => act("resume")}>Resume</button>
            : <button type="button" disabled={state !== "running"} onClick={() => act("pause")}>Pause</button>}
          <button type="button" disabled={!(running || state === "ended") || status?.source?.kind === "webcam"} onClick={() => act("restart")}>Restart</button>
          <button type="button" disabled={!(running || state === "ended" || state === "error")} onClick={() => act("stop")}>Stop</button>
        </div>
      </header>

      <div className="body">
        <nav className="nav" aria-label="Workspaces">
          {WORKSPACES.map((w) => (
            <button key={w.id} type="button" className={w.phase ? "nav-item deferred" : workspace === w.id ? "nav-item active" : "nav-item"} disabled={!!w.phase}
              title={w.phase ? `Deferred to ${w.phase}` : undefined} aria-current={workspace === w.id ? "page" : undefined}
              onClick={() => !w.phase && setWorkspace(w.id as WorkspaceId)} data-testid={`nav-${w.id}`}>
              <span>{w.label}</span>
              {w.phase && <span className="tag">{w.phase}</span>}
            </button>
          ))}
          <div className="nav-foot muted small">
            Classifiers, mappings and motor parameters are examples, not clinical settings.
            Features are raw measurements; motion is not depth.
          </div>
        </nav>

        <main className="main">
          {loadError && <div className="banner error" role="alert" data-testid="load-error">Backend unavailable: {loadError} <button type="button" onClick={load}>Retry</button></div>}
          {live.connection !== "open" && !loadError && <div className="banner warn" data-testid="ws-banner">Live telemetry link is {live.connection}. Values shown may be stale.</div>}
          {live.publisherError && <div className="banner error" role="alert" data-testid="publisher-error">Telemetry publisher error: {live.publisherError.error}. Displayed data may be stale.</div>}
          {status?.error && <div className="banner error" role="alert" data-testid="engine-error">Engine error: {status.error}</div>}
          {actionError && <div className="banner error" role="alert">{actionError}</div>}
          {workspace === "live"
            ? <LiveWorkspace message={live.message} onGridMode={setGrid} decoder={decoder} mirror={config?.visualization.mirror_display ?? false} synced={live.synced} publisherError={!!live.publisherError} />
            : workspace === "comms"
              ? <CommsWorkspace stream={comms} />
              : workspace === "performance"
                ? <PerformanceWorkspace videos={sources?.video_files ?? []} />
                : workspace === "hardware"
                  ? <HardwareWorkspace integrated={integrated} />
                : <IntegratedWorkspace stream={integrated} live={live.message} liveSynced={live.synced} decoder={decoder} mirror={config?.visualization.mirror_display ?? false} />}
        </main>

        <aside className="aside">
          <ConfigPanel config={config} sources={sources} onApplied={setConfig} />
        </aside>
      </div>
    </div>
  );
}
