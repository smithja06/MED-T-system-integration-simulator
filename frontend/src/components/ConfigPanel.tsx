import { useEffect, useMemo, useState } from "react";
import { ApiError, api, type ProbedCamera, type SourcesInfo } from "../api/client";
import type { SimulatorConfig } from "../contracts/generated";

type Path = (string | number)[];

function setIn<T>(obj: T, path: Path, value: unknown): T {
  const copy: any = structuredClone(obj);
  let cur = copy;
  for (const k of path.slice(0, -1)) cur = cur[k];
  cur[path[path.length - 1]] = value;
  return copy;
}

interface Props {
  config: SimulatorConfig | null;
  sources: SourcesInfo | null;
  onApplied: (c: SimulatorConfig) => void;
}

/** Edits a local draft; nothing changes in the engine until Apply succeeds (validated by the backend). */
export function ConfigPanel({ config, sources, onApplied }: Props) {
  const [draft, setDraft] = useState<SimulatorConfig | null>(config);
  const [error, setError] = useState<ApiError | null>(null);
  const [busy, setBusy] = useState(false);
  const [cameras, setCameras] = useState<ProbedCamera[] | null>(null);
  const [probeMsg, setProbeMsg] = useState<string | null>(null);

  // Reset the draft only when the server configuration actually changes revision (not on identical reloads).
  const rev = config?.revision;
  useEffect(() => setDraft(config), [rev]); // eslint-disable-line react-hooks/exhaustive-deps
  const dirty = useMemo(() => JSON.stringify(draft) !== JSON.stringify(config), [draft, config]);
  if (!draft) return <section className="panel"><h2>Configuration</h2><p className="muted">Loading…</p></section>;

  const set = (path: Path) => (value: unknown) => setDraft((d) => (d ? setIn(d, path, value) : d));
  const fieldErr = (prefix: string) =>
    error?.fieldErrors.filter((e) => e.loc.join(".").includes(prefix)).map((e) => e.msg).join("; ");

  const apply = async () => {
    setBusy(true);
    setError(null);
    try {
      const { revision: _r, ...patch } = draft;
      onApplied(await api.patchConfig(patch));
    } catch (e) {
      setError(e instanceof ApiError ? e : new ApiError(0, "error", String(e)));
    } finally {
      setBusy(false);
    }
  };

  const probe = async () => {
    setProbeMsg("Probing cameras 0–3…");
    try {
      const r = await api.probeWebcams();
      setCameras(r.cameras);
      setProbeMsg(r.cameras.length ? null : "No accessible cameras found.");
    } catch (e) {
      setProbeMsg(e instanceof Error ? e.message : String(e));
    }
  };

  const s = draft.source;
  const num = (path: Path, step = 1) => (e: React.ChangeEvent<HTMLInputElement>) =>
    set(path)(e.target.value === "" ? null : step === 1 ? parseInt(e.target.value, 10) : parseFloat(e.target.value));

  return (
    <section className="panel config" data-testid="config-panel">
      <h2>Configuration <span className="muted small">rev {config?.revision}</span></h2>

      <fieldset>
        <legend>Source</legend>
        <label>Kind
          <select aria-label="Source kind" value={s.kind} onChange={(e) => set(["source", "kind"])(e.target.value)}>
            <option value="synthetic">Synthetic (deterministic)</option>
            <option value="video">Prerecorded video</option>
            <option value="webcam">Live webcam</option>
          </select>
        </label>
        {s.kind !== "webcam" && (
          <label>Playback
            <select aria-label="Playback mode" value={s.playback} onChange={(e) => set(["source", "playback"])(e.target.value)}>
              <option value="realtime">Realtime (paced, newest frame wins)</option>
              <option value="every_frame">Every frame (deterministic, no drops)</option>
            </select>
          </label>
        )}
        {s.kind === "synthetic" && (
          <>
            <label>Scene
              <select aria-label="Synthetic scene" value={s.synthetic.scene} onChange={(e) => set(["source", "synthetic", "scene"])(e.target.value)}>
                {(sources?.synthetic_scenes ?? [s.synthetic.scene]).map((sc) => <option key={sc} value={sc}>{sc}</option>)}
              </select>
            </label>
            <div className="row3">
              <label>FPS<input type="number" value={s.synthetic.fps} step="1" onChange={num(["source", "synthetic", "fps"], 0.1)} /></label>
              <label>Speed px/f<input type="number" value={s.synthetic.speed_px_per_frame} step="0.5" onChange={num(["source", "synthetic", "speed_px_per_frame"], 0.1)} /></label>
              <label>Size<span className="mono small">{s.synthetic.width}×{s.synthetic.height}</span></label>
            </div>
          </>
        )}
        {s.kind === "video" && (
          <>
            <label>File (media directory)
              <select aria-label="Video file" value={s.video.file ?? ""} onChange={(e) => set(["source", "video", "file"])(e.target.value || null)}>
                <option value="">— select —</option>
                {(sources?.video_files ?? []).map((f) => <option key={f} value={f}>{f}</option>)}
              </select>
            </label>
            {sources && !sources.video_files.length && <p className="notice warn small">No videos in the media directory. See docs/setup.md.</p>}
            <label className="check"><input type="checkbox" checked={s.video.loop} onChange={(e) => set(["source", "video", "loop"])(e.target.checked)} /> Loop at end</label>
          </>
        )}
        {s.kind === "webcam" && (
          <>
            <div className="row3">
              <label>Device<input type="number" min={0} value={s.webcam.device_index} onChange={num(["source", "webcam", "device_index"])} /></label>
              <label>Width<input type="number" value={s.webcam.width} onChange={num(["source", "webcam", "width"])} /></label>
              <label>Height<input type="number" value={s.webcam.height} onChange={num(["source", "webcam", "height"])} /></label>
            </div>
            <div className="row3">
              <label>Target FPS<input type="number" value={s.webcam.fps} onChange={num(["source", "webcam", "fps"], 0.1)} /></label>
              <label>Backend
                <select value={s.webcam.backend} onChange={(e) => set(["source", "webcam", "backend"])(e.target.value)}>
                  <option value="auto">auto</option><option value="dshow">DirectShow</option><option value="msmf">Media Foundation</option><option value="v4l2">V4L2</option>
                </select>
              </label>
              <label>&nbsp;<button type="button" onClick={probe}>Probe</button></label>
            </div>
            {probeMsg && <p className="muted small">{probeMsg}</p>}
            {cameras && cameras.length > 0 && (
              <p className="small mono">{cameras.map((c) => `#${c.device_index} ${c.readable ? `${c.width}×${c.height}` : "not readable"}`).join(" · ")}</p>
            )}
          </>
        )}
      </fieldset>

      <fieldset>
        <legend>Preprocessing</legend>
        <div className="row3">
          <label>Width px<input aria-label="Processing width" type="number" value={draft.preprocessing.process_width} onChange={num(["preprocessing", "process_width"])} /></label>
          <label>Resize
            <select value={draft.preprocessing.resize_mode} onChange={(e) => set(["preprocessing", "resize_mode"])(e.target.value)}>
              <option value="preserve_aspect">Preserve aspect</option>
              <option value="reference_stretch">Reference stretch (DIS.py compat)</option>
            </select>
          </label>
          <label>Rotation
            <select value={draft.preprocessing.rotation_deg} onChange={(e) => set(["preprocessing", "rotation_deg"])(parseInt(e.target.value, 10))}>
              {[0, 90, 180, 270].map((r) => <option key={r} value={r}>{r}°</option>)}
            </select>
          </label>
        </div>
        {draft.preprocessing.resize_mode === "reference_stretch" && (
          <label>Height px (stretch)<input type="number" value={draft.preprocessing.process_height} onChange={num(["preprocessing", "process_height"])} /></label>
        )}
        {fieldErr("preprocessing") && <p className="field-error">{fieldErr("preprocessing")}</p>}
      </fieldset>

      <fieldset>
        <legend>Features</legend>
        <div className="row3">
          <label>Canny low<input aria-label="Canny low" type="number" value={draft.edge.canny_low} onChange={num(["edge", "canny_low"])} /></label>
          <label>Canny high<input aria-label="Canny high" type="number" value={draft.edge.canny_high} onChange={num(["edge", "canny_high"])} /></label>
          <label>DIS preset
            <select aria-label="DIS preset" value={draft.flow.preset} onChange={(e) => set(["flow", "preset"])(e.target.value)}>
              <option value="ultrafast">ultrafast (reference)</option><option value="fast">fast</option><option value="medium">medium</option>
            </select>
          </label>
        </div>
        {fieldErr("edge") && <p className="field-error" data-testid="edge-error">{fieldErr("edge")}</p>}
        <label>Motion compensation
          <select aria-label="Motion compensation" value={draft.compensation.mode} onChange={(e) => set(["compensation", "mode"])(e.target.value)}>
            <option value="none">None (uncompensated DIS)</option>
            <option value="homography_orb">ORB + RANSAC homography (experimental)</option>
          </select>
        </label>
        <div className="row3">
          <label>Max FPS (0=∞)<input type="number" value={draft.processing.max_fps} onChange={num(["processing", "max_fps"], 0.1)} /></label>
          <label>Preview FPS<input type="number" value={draft.visualization.preview_fps} onChange={num(["visualization", "preview_fps"], 0.1)} /></label>
          <label>Vector px<input type="number" value={draft.visualization.flow_vector_spacing_px} onChange={num(["visualization", "flow_vector_spacing_px"])} /></label>
        </div>
        <label className="check"><input type="checkbox" aria-label="Mirror display" checked={draft.visualization.mirror_display} onChange={(e) => set(["visualization", "mirror_display"])(e.target.checked)} /> Mirror display (presentation only; patch ids unchanged)</label>
        <label>Hardware profile (labelling)
          <select value={draft.hardware_profile} onChange={(e) => set(["hardware_profile"])(e.target.value)}>
            <option value="desktop_host">Desktop host (measured)</option>
            <option value="cm4_1gb">Raspberry Pi CM4 1 GB (no model yet)</option>
          </select>
        </label>
      </fieldset>

      {error && <p className="field-error" role="alert" data-testid="config-error">{error.message}</p>}
      <div className="actions">
        <button type="button" className="primary" disabled={!dirty || busy} onClick={apply}>Apply</button>
        <button type="button" disabled={!dirty || busy} onClick={() => { setDraft(config); setError(null); }}>Revert</button>
        {dirty && <span className="muted small">unsaved changes</span>}
      </div>
    </section>
  );
}
