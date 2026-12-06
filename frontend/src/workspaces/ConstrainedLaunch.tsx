/**
 * ADR-0017: start a constrained run of the embedded workload from the dashboard. The server runs the host launcher
 * (scripts/medt_container.py) with fixed choices; this panel only sends a validated spec, follows the progress and
 * can cancel. Off unless the server was started with --allow-container-launch. Results are desktop/container
 * measurements, never CM4/CM5 performance.
 */
import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError, api } from "../api/client";
import type { LaunchHardware, LaunchPreflight, LaunchSpec, LaunchStatus, LaunchUsage } from "../contracts/perf";

const ACTIVE = ["starting", "running", "cancelling"];
/** Resource profiles (container limits without a board): [label, cpus, memory MiB] (scripts/medt_container.py). */
const PROFILES: Record<string, [string, number | null, number | null]> = {
  cm4_ceiling: ["CM4 ceiling", 4, 1024], cm4_budget: ["CM4 budget", 4, 768], reduced: ["Reduced", 2, 512],
  severe: ["Severe", 1, 256], desktop: ["Desktop (no limit)", null, null], custom: ["Custom", null, null],
};
const SCENES = ["global_translation", "translating_object", "static_shapes", "uniform"];
// every board lands in exactly one group: anything the server sends that matches none (an unknown module, or an
// older server that does not say where a board came from) goes to "Other boards", never out of the list
const GROUPS = ["Compute Module 4", "Compute Module 5", "Raspberry Pi Zero", "Your saved configurations", "Other boards"];
const groupOf = (h: LaunchHardware) => h.source === "saved" ? "Your saved configurations"
  : h.source !== "example" ? "Other boards"
  : h.module === "cm4" ? "Compute Module 4" : h.module === "cm5" ? "Compute Module 5"
  : h.module === "pi_zero" || h.module === "pi_zero_2_w" ? "Raspberry Pi Zero" : "Other boards";
const sourceOf = (h: LaunchHardware): LaunchHardware => (h.source ? h
  : { ...h, source: h.id.startsWith("saved:") ? "saved" : h.id.startsWith("example:") ? "example" : h.source });
const hasLimits = (h: LaunchHardware) => typeof h.cpus === "number" && typeof h.memory_mib === "number";
const RECEIVER: Record<string, string> = { experimental24: "24-patch (6×4) receiver", legacy16: "16-patch (4×4) legacy receiver" };
const mib = (m: number) => (m >= 1024 && m % 1024 === 0 ? `${m / 1024} GiB` : `${m} MiB`);
const slug = (s: string) => s.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "").slice(0, 40) || "run";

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
    name: "ui-run", target: "hardware", profile: "cm4_budget", receiver_profile: "experimental24", mode: "realtime",
    source: "synthetic", scene: "global_translation", fps: 30, warmup_s: 2, measure_s: 30, warmup_frames: 30,
    measure_frames: 600, hardware: null,
  });
  const [nameEdited, setNameEdited] = useState(false);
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
  // preselect the first board once the options arrive
  const boards = (st?.options?.hardware ?? []).map(sourceOf);
  useEffect(() => { if (spec.hardware == null && boards.length) set({ hardware: boards[0].id }); }, [boards.length, spec.hardware]); // eslint-disable-line react-hooks/exhaustive-deps
  const board = boards.find((h) => h.id === spec.hardware) ?? null;
  // the run's name follows the choice until the user types one
  const autoName = spec.target === "hardware"
    ? slug(board ? `${board.label.split(" · ")[0]}${board.source === "saved" ? " saved" : ""}` : "board")
    : spec.target === "profile" ? slug(PROFILES[spec.profile ?? ""]?.[0] ?? spec.profile ?? "profile") : "this-computer";
  useEffect(() => { if (!nameEdited) set({ name: autoName }); }, [autoName, nameEdited]); // eslint-disable-line react-hooks/exhaustive-deps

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
  const blocked = active || (needsDocker && (!pre || !pre.ok)) || (spec.target === "hardware" && !board)
    || (spec.source === "video" && !spec.video);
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

  // one plain sentence describing exactly what will run
  const prof = PROFILES[spec.profile ?? ""];
  const limits = spec.target === "hardware" ? (board && hasLimits(board) ? `a Docker container limited to ${board.cpus} CPU${board.cpus === 1 ? "" : "s"} and ${mib(board.memory_mib)}` : "a Docker container")
    : spec.target === "local" ? "directly on this computer, with no limits"
    : spec.profile === "custom" ? `a Docker container limited to ${spec.cpus ?? "unlimited"} CPU${spec.cpus === 1 ? "" : "s"} and ${spec.memory_mib ? mib(spec.memory_mib) : "unlimited memory"}`
    : prof?.[1] != null ? `a Docker container limited to ${prof[1]} CPU${prof[1] === 1 ? "" : "s"} and ${mib(prof[2]!)}` : "a Docker container without extra limits";
  const what = spec.target === "hardware" && board && hasLimits(board) && board.board && board.ram_mib
    ? `${board.board} ${board.ram_mib >= 1024 ? `${board.ram_mib / 1024} GB` : `${board.ram_mib} MB`} (budget: ${Math.round((board.memory_mib / board.ram_mib) * 100)} % of its RAM${board.cv_threads ? `, ${board.cv_threads} OpenCV thread${board.cv_threads === 1 ? "" : "s"}` : ""})`
    : null;
  const receiver = spec.target === "hardware" ? (board?.receiver_profile ? RECEIVER[board.receiver_profile] ?? board.receiver_profile : "") : RECEIVER[spec.receiver_profile ?? "experimental24"];
  const input = spec.source === "synthetic" ? `a synthetic ${(spec.scene ?? "").replace(/_/g, " ")} scene at ${spec.fps} fps`
    : spec.video ? `the video ${spec.video}` : "a video (choose one)";
  const duration = spec.mode === "realtime" ? `${spec.warmup_s} s warm-up, then ${spec.measure_s} s measured in real time`
    : `${spec.warmup_frames} warm-up frames, then ${spec.measure_frames} frames as fast as possible`;

  return (
    <div className="launch" data-testid="launch-panel">
      <h3 className="small">Start a run <span className="muted">· the embedded workload (the computation intended for the board)</span></h3>
      <div className="launch-steps">
        <div className="launch-step">
          <div className="launch-step-title">1 · Where</div>
          <div className="launch-form">
            <label>Run on<select value={spec.target} data-testid="launch-target"
              onChange={(e) => set({ target: e.target.value as LaunchSpec["target"] })}>
              <option value="hardware">A board (container)</option>
              <option value="profile">A resource profile (container)</option>
              <option value="local">This computer (no limits)</option>
            </select></label>
            {spec.target === "hardware" && <label className="wide">Board<select value={spec.hardware ?? ""} data-testid="launch-hardware"
              onChange={(e) => set({ hardware: e.target.value || null })}>
              {!boards.length && <option value="">no board configurations found</option>}
              {GROUPS.map((g) => {
                const hs = boards.filter((h) => groupOf(h) === g);
                return hs.length ? <optgroup key={g} label={g}>
                  {hs.map((h) => <option key={h.id} value={h.id} title={h.name || h.label}>
                    {h.label.length > 44 ? `${h.label.slice(0, 43).trimEnd()}…` : h.label}
                    {hasLimits(h) ? ` · ${h.cpus} CPU, ${mib(h.memory_mib)}` : ""}</option>)}
                </optgroup> : null;
              })}
            </select></label>}
            {spec.target === "hardware" && boards.some((h) => !hasLimits(h)) && <p className="notice small wide" data-testid="launch-old-server">
              The server is older than this page, so the boards' limits are not shown. Restart the server to see them.</p>}
            {spec.target === "profile" && <label>Profile<select value={spec.profile} data-testid="launch-profile"
              onChange={(e) => set({ profile: e.target.value })}>
              {o.profiles.map((p) => { const v = PROFILES[p]; return <option key={p} value={p}>
                {v ? (v[1] != null ? `${v[0]} · ${v[1]} CPU, ${mib(v[2]!)}` : v[0]) : p}</option>; })}
            </select></label>}
            {spec.target === "profile" && spec.profile === "custom" && <>
              <label>CPUs<input type="number" min={0.1} step={0.1} value={spec.cpus ?? ""} data-testid="launch-cpus"
                onChange={(e) => set({ cpus: e.target.value === "" ? null : Number(e.target.value) })} /></label>
              <label>Memory (MiB)<input type="number" min={64} step={64} value={spec.memory_mib ?? ""}
                data-testid="launch-memory" onChange={(e) => set({ memory_mib: e.target.value === "" ? null : Number(e.target.value) })} /></label>
            </>}
            {spec.target !== "hardware" && <label>Receiver<select value={spec.receiver_profile} data-testid="launch-receiver"
              onChange={(e) => set({ receiver_profile: e.target.value as LaunchSpec["receiver_profile"] })}>
              <option value="experimental24">24 patches (6×4)</option>
              <option value="legacy16">16 patches (4×4, legacy)</option>
            </select></label>}
          </div>
        </div>
        <div className="launch-step">
          <div className="launch-step-title">2 · Input</div>
          <div className="launch-form">
            <label>Source<select value={spec.source} data-testid="launch-source"
              onChange={(e) => set({ source: e.target.value as LaunchSpec["source"] })}>
              <option value="synthetic">Synthetic scene</option>
              <option value="video" disabled={!o.media.length}>{o.media.length ? "Recorded video" : "Recorded video (none in media/)"}</option>
            </select></label>
            {spec.source === "synthetic" ? <>
              <label>Scene<select value={spec.scene} data-testid="launch-scene" onChange={(e) => set({ scene: e.target.value })}>
                {SCENES.map((s) => <option key={s} value={s}>{s.replace(/_/g, " ")}</option>)}</select></label>
              <label>Frames per second<input type="number" min={1} max={120} value={spec.fps} data-testid="launch-fps"
                onChange={(e) => set({ fps: Number(e.target.value) })} /></label>
            </> : <label className="wide">Video<select value={spec.video ?? ""} data-testid="launch-video" onChange={(e) => set({ video: e.target.value || null })}>
              <option value="">choose a video…</option>{o.media.map((m) => <option key={m} value={m}>{m}</option>)}</select></label>}
          </div>
        </div>
        <div className="launch-step">
          <div className="launch-step-title">3 · Duration</div>
          <div className="launch-form">
            <label>Pacing<select value={spec.mode} data-testid="launch-mode"
              onChange={(e) => set({ mode: e.target.value as LaunchSpec["mode"] })}>
              <option value="realtime">Real time</option>
              <option value="throughput">As fast as possible</option>
            </select></label>
            {spec.mode === "realtime" ? <>
              <label>Warm-up (s)<input type="number" min={0} max={o.limits.warmup_s} value={spec.warmup_s}
                onChange={(e) => set({ warmup_s: Number(e.target.value) })} /></label>
              <label>Measure (s)<input type="number" min={1} max={o.limits.measure_s} value={spec.measure_s} data-testid="launch-measure-s"
                onChange={(e) => set({ measure_s: Number(e.target.value) })} /></label>
            </> : <>
              <label>Warm-up frames<input type="number" min={0} max={1000} value={spec.warmup_frames}
                onChange={(e) => set({ warmup_frames: Number(e.target.value) })} /></label>
              <label>Measured frames<input type="number" min={2} max={o.limits.measure_frames} value={spec.measure_frames}
                data-testid="launch-measure-frames" onChange={(e) => set({ measure_frames: Number(e.target.value) })} /></label>
            </>}
            <label>Run name<input value={spec.name} maxLength={48} data-testid="launch-name"
              onChange={(e) => { setNameEdited(true); set({ name: e.target.value }); }} /></label>
          </div>
        </div>
      </div>
      <p className="launch-summary small" data-testid="launch-summary">
        <b>This run:</b> the embedded workload {what ? <>for <b>{what}</b> </> : null}{spec.target === "local" ? limits : <>in {limits}</>}{receiver ? <>, with the {receiver}</> : null}, processing {input}; {duration}.
        {spec.target !== "local" && <span className="muted"> The limits copy the board's cores and memory, not its processor speed.</span>}
      </p>
      {needsDocker && (
        <p className="small" data-testid="launch-preflight">
          {preBusy ? <span className="muted">Checking Docker…</span> : pre?.ok
            ? <span className="res-accepted">Docker {pre.docker?.server_version} ready · image {pre.image?.tag}
              {pre.image?.revision ? ` (${pre.image.revision})` : ""} · VM {pre.docker?.vm_cpus} CPU, {pre.docker?.vm_memory_mib} MiB</span>
            : <span className="res-rejected">{pre?.problems.join("; ") ?? "not checked"}</span>}
          {" "}<button type="button" className="link" onClick={checkDocker} disabled={preBusy}>check again</button>
          {pre?.ok && board && pre.docker?.vm_memory_mib != null && board.memory_mib > pre.docker.vm_memory_mib && spec.target === "hardware" && (
            <span className="res-rejected" data-testid="launch-vm-too-small"> · this board's {mib(board.memory_mib)} budget is larger than the Docker VM: the run would be refused</span>)}
        </p>
      )}
      <p className="muted small">Every frame is recorded (timings, CPU, memory, patch values, packet) for the first {o.frame_log_max_s / 60} min;
        container CPU and memory are also sampled from outside every {o.sampling_interval_s} s. Your other sessions are locked while
        the run is active. Desktop/container measurement, never CM4 or CM5 performance.</p>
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
