/**
 * ADR-0017: start a constrained run of the embedded workload from the dashboard. The server runs the host launcher
 * (scripts/medt_container.py) with fixed choices; this panel only sends a validated spec, follows the progress and
 * can cancel. Off unless the server was started with --allow-container-launch. Results are desktop/container
 * measurements, never CM4/CM5 performance.
 */
import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError, api } from "../api/client";
import type { LaunchPreflight, LaunchSpec, LaunchStatus, LaunchUsage } from "../contracts/perf";

const ACTIVE = ["starting", "running", "cancelling"];
const PROFILE_LABEL: Record<string, string> = {
  cm4_ceiling: "CM4 ceiling (4 CPU, 1024 MiB)", cm4_budget: "CM4 application budget (4 CPU, 768 MiB)",
  reduced: "Reduced (2 CPU, 512 MiB)", severe: "Severe (1 CPU, 256 MiB)", desktop: "Desktop (no extra limit)",
  custom: "Custom…",
};
const SCENES = ["global_translation", "translating_object", "static_shapes", "uniform"];

function Spark({ label, unit, values, testid }: { label: string; unit: string; values: (number | null)[];
  testid: string }) {
  const pts = values.map((v, i) => [i, v] as const).filter((p): p is readonly [number, number] => p[1] != null);
  const last = pts.length ? pts[pts.length - 1][1] : null;
  const max = Math.max(1e-9, ...pts.map((p) => p[1]));
  const w = Math.max(1, values.length - 1);
  const d = pts.map(([i, v], k) => `${k ? "L" : "M"}${(i / w) * 100},${60 - (v / max) * 56}`).join(" ");
  return (
    <div className="spark" data-testid={testid}>
      <div className="spark-head"><span>{label}</span><span className="mono">{last == null ? "—" : `${last.toFixed(2)} ${unit}`}</span></div>
      <svg viewBox="0 0 100 64" preserveAspectRatio="none" role="img" aria-label={`${label}: latest ${last ?? "none"} ${unit}`}>
        <line className="axis" x1="0" y1="62" x2="100" y2="62" />
        {d && <path className="line" d={d} />}
      </svg>
    </div>
  );
}

export function ConstrainedLaunch({ onFinished, onViewFrames }: {
  onFinished: () => void; onViewFrames: (id: string) => void;
}) {
  const [st, setSt] = useState<LaunchStatus | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [pre, setPre] = useState<LaunchPreflight | null>(null);
  const [preBusy, setPreBusy] = useState(false);
  const [spec, setSpec] = useState<LaunchSpec>({
    name: "ui-run", target: "profile", profile: "cm4_budget", receiver_profile: "experimental24", mode: "realtime",
    source: "synthetic", scene: "global_translation", fps: 30, warmup_s: 2, measure_s: 30, warmup_frames: 30,
    measure_frames: 600,
  });
  const wasActive = useRef(false);
  const set = (p: Partial<LaunchSpec>) => setSpec((s) => ({ ...s, ...p }));

  const poll = useCallback(() => {
    api.launchStatus().then((s) => {
      setSt(s); setErr(null);
      const active = ACTIVE.includes(s.run.state);
      if (wasActive.current && !active) onFinished();
      wasActive.current = active;
    }).catch((e) => setErr(e instanceof ApiError ? e.message : String(e)));
  }, [onFinished]);
  useEffect(() => { poll(); }, [poll]);
  const active = !!st && ACTIVE.includes(st.run.state);
  useEffect(() => {
    if (!active) return;
    const t = window.setInterval(poll, 1000);
    return () => window.clearInterval(t);
  }, [active, poll]);

  const checkDocker = useCallback(() => {
    setPreBusy(true);
    api.launchPreflight().then(setPre).catch((e) => setPre({
      ok: false, problems: [e instanceof ApiError ? e.message : String(e)], docker: null, image: null,
    })).finally(() => setPreBusy(false));
  }, []);
  const needsDocker = spec.target !== "local";
  useEffect(() => { if (st?.enabled && needsDocker && !pre && !preBusy) checkDocker(); },
    [st?.enabled, needsDocker, pre, preBusy, checkDocker]);

  if (!st) return err ? <p className="muted small" data-testid="launch-error">Launch status unavailable: {err}</p> : null;
  if (!st.enabled) {
    return (
      <div className="notice small" data-testid="launch-disabled">
        Starting runs from the dashboard is off. {st.disabled_reason}
      </div>
    );
  }
  const o = st.options;
  const run = st.run;
  const blocked = active || (needsDocker && (!pre || !pre.ok));
  const start = () => {
    setErr(null);
    const body: LaunchSpec = { ...spec };
    if (body.target !== "profile" || body.profile !== "custom") { delete body.cpus; delete body.memory_mib; }
    if (body.target !== "hardware") delete body.hardware;
    if (body.source !== "video") delete body.video;
    api.launch(body).then((s) => { setSt((old) => ({ ...s, options: s.options ?? old?.options ?? o })); wasActive.current = true; })
      .catch((e) => setErr(e instanceof ApiError ? `${e.message}` : String(e)));
  };
  const usage: LaunchUsage[] = st.usage;
  const w = run.workload;
  return (
    <div className="launch" data-testid="launch-panel">
      <h3 className="small">Start a run <span className="muted">(embedded workload: the CM4/CM5-intended computation)</span></h3>
      <div className="launch-form">
        <label>Name<input value={spec.name} maxLength={48} data-testid="launch-name"
          onChange={(e) => set({ name: e.target.value })} /></label>
        <label>Board / limits<select value={spec.target} data-testid="launch-target"
          onChange={(e) => set({ target: e.target.value as LaunchSpec["target"] })}>
          <option value="profile">Resource profile (container)</option>
          <option value="hardware">Hardware configuration (container)</option>
          <option value="local">Local process (no container, no limits)</option>
        </select></label>
        {spec.target === "profile" && <label>Profile<select value={spec.profile} data-testid="launch-profile"
          onChange={(e) => set({ profile: e.target.value })}>
          {o.profiles.map((p) => <option key={p} value={p}>{PROFILE_LABEL[p] ?? p}</option>)}
        </select></label>}
        {spec.target === "profile" && spec.profile === "custom" && <>
          <label>CPUs<input type="number" min={0.1} step={0.1} value={spec.cpus ?? ""} data-testid="launch-cpus"
            onChange={(e) => set({ cpus: e.target.value === "" ? null : Number(e.target.value) })} /></label>
          <label>Memory MiB<input type="number" min={64} step={64} value={spec.memory_mib ?? ""}
            data-testid="launch-memory" onChange={(e) => set({ memory_mib: e.target.value === "" ? null : Number(e.target.value) })} /></label>
        </>}
        {spec.target === "hardware" && <label>Configuration<select value={spec.hardware ?? ""} data-testid="launch-hardware"
          onChange={(e) => set({ hardware: e.target.value || null })}>
          <option value="">choose…</option>
          {o.hardware.map((h) => <option key={h.id} value={h.id}>{h.label}</option>)}
        </select></label>}
        {spec.target !== "hardware" && <label>Receiver<select value={spec.receiver_profile}
          onChange={(e) => set({ receiver_profile: e.target.value as LaunchSpec["receiver_profile"] })}>
          <option value="experimental24">experimental 6×4 (24 patches)</option>
          <option value="legacy16">legacy 4×4 (16 patches)</option>
        </select></label>}
        <label>Input<select value={spec.source} data-testid="launch-source"
          onChange={(e) => set({ source: e.target.value as LaunchSpec["source"] })}>
          <option value="synthetic">Synthetic scene</option>
          <option value="video" disabled={!o.media.length}>Recorded video{o.media.length ? "" : " (media folder empty)"}</option>
        </select></label>
        {spec.source === "synthetic" ? <>
          <label>Scene<select value={spec.scene} onChange={(e) => set({ scene: e.target.value })}>
            {SCENES.map((s) => <option key={s} value={s}>{s.replace(/_/g, " ")}</option>)}</select></label>
          <label>FPS<input type="number" min={1} max={120} value={spec.fps} onChange={(e) => set({ fps: Number(e.target.value) })} /></label>
        </> : <label>Video<select value={spec.video ?? ""} data-testid="launch-video" onChange={(e) => set({ video: e.target.value || null })}>
          <option value="">choose…</option>{o.media.map((m) => <option key={m} value={m}>{m}</option>)}</select></label>}
        <label>Pacing<select value={spec.mode} data-testid="launch-mode"
          onChange={(e) => set({ mode: e.target.value as LaunchSpec["mode"] })}>
          <option value="realtime">Real time (source-paced)</option>
          <option value="throughput">Throughput (every frame, unpaced)</option>
        </select></label>
        {spec.mode === "realtime" ? <>
          <label>Warm-up s<input type="number" min={0} max={o.limits.warmup_s} value={spec.warmup_s}
            onChange={(e) => set({ warmup_s: Number(e.target.value) })} /></label>
          <label>Measure s<input type="number" min={1} max={o.limits.measure_s} value={spec.measure_s} data-testid="launch-measure-s"
            onChange={(e) => set({ measure_s: Number(e.target.value) })} /></label>
        </> : <>
          <label>Warm-up frames<input type="number" min={0} max={1000} value={spec.warmup_frames}
            onChange={(e) => set({ warmup_frames: Number(e.target.value) })} /></label>
          <label>Frames<input type="number" min={2} max={o.limits.measure_frames} value={spec.measure_frames}
            data-testid="launch-measure-frames" onChange={(e) => set({ measure_frames: Number(e.target.value) })} /></label>
        </>}
      </div>
      {needsDocker && (
        <p className="small" data-testid="launch-preflight">
          {preBusy ? <span className="muted">Checking Docker…</span> : pre?.ok
            ? <span className="res-accepted">Docker {pre.docker?.server_version} ready · image {pre.image?.tag}
              {pre.image?.revision ? ` (${pre.image.revision})` : ""} · VM {pre.docker?.vm_cpus} CPU, {pre.docker?.vm_memory_mib} MiB</span>
            : <span className="res-rejected">{pre?.problems.join("; ") ?? "not checked"}</span>}
          {" "}<button type="button" className="link" onClick={checkDocker} disabled={preBusy}>check again</button>
        </p>
      )}
      <p className="muted small">Every frame is recorded (timings, usage, patch values, packet) for the first {o.frame_log_max_s / 60} min;
        container CPU and memory are also sampled from outside every {o.sampling_interval_s} s. Desktop/container
        measurement, never CM4 or CM5 performance. Host sessions are locked while the run is active.</p>
      <div className="launch-actions">
        <button type="button" className="primary" disabled={blocked} onClick={start} data-testid="launch-run">Run</button>
        {active && <button type="button" onClick={() => api.cancelLaunch().then((s) => setSt((old) => ({ ...s, options: s.options ?? old?.options ?? o })))
          .catch((e) => setErr(String(e)))}
          disabled={run.state === "cancelling"} data-testid="launch-cancel">{run.state === "cancelling" ? "Cancelling…" : "Cancel"}</button>}
        {err && <span className="res-rejected small" data-testid="launch-error">{err}</span>}
      </div>
      {run.state !== "idle" && (
        <div className="launch-progress" data-testid="launch-progress">
          <div className="small">
            <b>{run.name}</b> · <span data-testid="launch-state">{run.state}</span>
            {run.phase && run.phase !== run.state ? <> · phase <span className="mono">{run.phase}</span></> : null}
            {run.elapsed_s != null ? <> · {run.elapsed_s.toFixed(0)} s</> : null}
            {w ? <> · <span data-testid="launch-frames">{w.phase} · {w.frames} frames ({w.measured_frames} measured)</span></> : null}
            {run.limits ? <> · limits <span className={run.limits.valid ? "res-accepted" : run.limits.deferred ? "" : "res-rejected"}>
              {run.limits.valid ? "verified" : run.limits.deferred ? "checking" : "NOT applied"}</span></> : null}
          </div>
          {usage.some((u) => u.cpu_equivalents != null || u.memory_mib != null) && (
            <div className="spark-grid">
              <Spark label="Container CPU (external)" unit="CPU" values={usage.map((u) => u.cpu_equivalents ?? null)} testid="launch-cpu" />
              <Spark label="Container memory (external)" unit="MiB" values={usage.map((u) => u.memory_mib ?? null)} testid="launch-mem" />
            </div>
          )}
          {run.result && (
            <p className="small" data-testid="launch-result">
              Result: <span className={`res-${run.result.status}`}>{run.result.status}</span>
              {run.result.reason ? <span className="muted"> · {run.result.reason}</span> : null}
              {run.result.id && run.result.status !== "launcher_failed" && (
                <> · <button type="button" className="link" data-testid="launch-view-frames"
                  onClick={() => onViewFrames(run.result!.id!)}>view frames</button></>)}
            </p>
          )}
          {st.log_tail.length > 0 && run.result?.status === "launcher_failed" && (
            <pre className="mono small trace wrap">{st.log_tail.join("\n")}</pre>)}
        </div>
      )}
    </div>
  );
}
