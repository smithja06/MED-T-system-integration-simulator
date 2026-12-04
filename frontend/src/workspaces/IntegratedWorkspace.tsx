import { useEffect, useMemo, useState } from "react";
import { ApiError, api } from "../api/client";
import type { NativeOutput } from "../contracts/comms";
import type { LiveMessage } from "../contracts/generated";
import type {
  Application, IntegratedMessage, IntegratedPacket, IntegrationConfig, MotorChannel, PatchView, Strategy,
} from "../contracts/integrated";
import type { IntegratedStream } from "../hooks/useIntegratedStream";
import { ViewCanvas, type Overlay } from "../components/ViewCanvas";
import { defaultDecoder, usePresentation, type ImageDecoder } from "../hooks/usePresentation";

const STRATEGY_LABEL: Record<Strategy, string> = {
  combined_table: "Combined lookup table (3×3)",
  combined_weighted: "Combined weighted score",
  edge_only: "Edge density only",
  motion_only: "Motion only",
};
const fmt = (x: number | null | undefined, d = 3) => (x == null ? "—" : x.toFixed(d));
const ms = (us: number | null | undefined) => (us == null ? "—" : (us / 1000).toFixed(1));

/** Colour for a normalised [0, 1] value (classification / motor heat). */
function heat(v: number | null): string {
  if (v == null) return "var(--surface-2)";
  const x = Math.max(0, Math.min(1, v));
  return `hsl(${210 - 190 * x} 70% ${18 + 32 * x}%)`;
}

function categoryLevel(p: PatchView): number | null {
  if (p.command) return p.command.off ? 0 : p.command.duty;
  if (p.legacy_state != null) return ((p.legacy_state & 3) + 1) / 3;
  return null;
}

interface Props {
  stream: IntegratedStream;
  live: LiveMessage | null;
  liveSynced: boolean;
  decoder?: ImageDecoder;
  mirror?: boolean;
}

export function IntegratedWorkspace({ stream, live, liveSynced, decoder = defaultDecoder, mirror = false }: Props) {
  const m: IntegratedMessage | null = stream.message;
  const [draft, setDraft] = useState<IntegrationConfig | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [selected, setSelected] = useState<number | null>(0);
  const [pktSel, setPktSel] = useState<number | null>(null);
  const [overlay] = useState<Overlay>({ grid: true, ids: true, values: false, scale: "absolute" });
  const { presented } = usePresentation(live, decoder);

  const reqRev = m?.requested_config.revision;
  const epoch = m?.epoch_wall_time;
  useEffect(() => { if (m) setDraft(m.requested_config); }, [reqRev, epoch]); // eslint-disable-line react-hooks/exhaustive-deps

  const current = !!m && m.current && stream.synced;
  const s = current ? m.session : null;
  const running = current && (m.state === "running" || m.state === "error");
  const rows = s?.rows ?? (draft?.profile === "legacy16" ? 4 : 6);
  const cols = s?.cols ?? 4;
  useEffect(() => { if (selected != null && selected >= rows * cols) setSelected(0); }, [rows, cols, selected]);

  // vision frames are shown only when they belong to this integrated session (never another session's frames)
  const visionOk = !!presented && !!s && s.vision_sessions.includes(presented.message.features?.session_id ?? "");
  const presentation = visionOk && liveSynced ? presented : null;

  const act = async (fn: () => Promise<unknown>) => {
    setError(null);
    try { await fn(); } catch (e) { setError(e instanceof ApiError ? `${e.code}: ${e.message}` : String(e)); }
  };
  const apply = (patch: Partial<IntegrationConfig>) => act(async () => setDraft(await api.patchIntegrated(patch as never)));

  const cl = current ? m.classification ?? null : null;
  const comms = current ? m.comms ?? null : null;
  const motors = current ? m.motors ?? null : null;
  const apps = current ? m.applications ?? [] : [];
  const lastApp: Application | null = apps[0] ?? null;
  const packets = comms?.packets ?? [];
  const pkt: IntegratedPacket | null = (pktSel != null ? packets.find((p) => p.packet_seq === pktSel) : null) ?? packets[0] ?? null;
  const native = s?.profile === "legacy16" && comms?.output_authority === "current" ? (comms.output as unknown as NativeOutput) : null;
  const counts = current ? m.counts ?? {} : {};
  const cc = comms?.counts ?? {};

  const sel = selected ?? 0;
  const patch = cl?.patches?.[sel] ?? null;
  const ch: MotorChannel | null = motors?.channels[sel] ?? null;
  const trace = useMemo(() => (motors?.trace ?? []).map(([t, v]) => [t, v[sel] ?? 0] as [number, number]), [motors, sel]);

  if (!m || !draft) return <section className="panel"><h2>Integrated pipeline</h2><p className="muted">Waiting for the integrated link…</p></section>;
  const opts = m.options;
  const expMap = draft.experimental_mapping ?? opts.defaults[draft.strategy][0];
  const legMap = draft.legacy_mapping ?? opts.defaults[draft.strategy][1];
  const u = draft.uart;
  const locked = running || m.state === "start_failed" || m.state === "retiring" || m.state === "stopping";
  const lastPkt = lastApp ? packets.find((p) => p.packet_seq === lastApp.packet_seq) : undefined;

  return (
    <div className="integrated" data-testid="integrated-workspace">
      {error && <div className="banner error" role="alert" data-testid="int-error">{error}</div>}
      {!stream.synced && <div className="banner warn" data-testid="int-stale">Integrated link {stream.connection}: nothing shown is current.</div>}
      {m.error && <div className="banner error" data-testid="int-session-error">Integrated session: {m.error}</div>}
      {m.state === "retiring" || m.state === "start_failed"
        ? <div className="banner warn" data-testid="int-owned">The integrated session still owns resources ({m.state}). Stop again to retry; standalone control stays disabled until then.</div> : null}

      {/* ---------------------------------------------------------------- A. session controls */}
      <section className="panel" data-testid="int-controls">
        <h2>Integrated session <span className={`pill state-${m.state}`} data-testid="int-state">{m.state}</span>
          {s && <span className="mono small muted" data-testid="int-session" data-session={s.id}>session {s.id.slice(0, 8)} · vision {s.vision_session_id?.slice(0, 8) ?? "—"} ({s.vision_state ?? "—"}) · comms {s.comms_session_id?.slice(0, 8) ?? "—"}</span>}
          {!current && m.session && <span className="pill warn" data-testid="int-historical">last session {m.session.id.slice(0, 8)} · historical</span>}
        </h2>
        <div className="row4">
          <label>Receiver profile
            <select aria-label="Integrated profile" value={draft.profile} disabled={locked} onChange={(e) => apply({ profile: e.target.value as IntegrationConfig["profile"] })}>
              <option value="experimental24">Experimental ERM · 6×4 (24 patches)</option>
              <option value="legacy16" disabled={!m.native.available}>Native legacy LED firmware · 4×4{m.native.available ? "" : " — unavailable"}</option>
            </select>
          </label>
          <label>Classifier
            <select aria-label="Classifier strategy" value={draft.strategy} disabled={locked} onChange={(e) => apply({ strategy: e.target.value as Strategy, experimental_mapping: null, legacy_mapping: null })}>
              {opts.strategies.map((x) => <option key={x} value={x}>{STRATEGY_LABEL[x] ?? x}</option>)}
            </select>
          </label>
          {draft.profile === "experimental24"
            ? <label>Experimental mapping
                <select aria-label="Experimental mapping" value={expMap} disabled={locked} onChange={(e) => apply({ experimental_mapping: e.target.value })}>
                  {opts.experimental_mappings.map((x) => <option key={x} value={x}>{x}</option>)}
                </select></label>
            : <label>Legacy mapping
                <select aria-label="Legacy mapping" value={legMap} disabled={locked} onChange={(e) => apply({ legacy_mapping: e.target.value })}>
                  {opts.legacy_mappings.map((x) => <option key={x} value={x}>{x}</option>)}
                </select></label>}
          <label>Unavailable patches
            <select aria-label="Unavailable policy" value={draft.unavailable_policy} disabled={locked} onChange={(e) => apply({ unavailable_policy: e.target.value as IntegrationConfig["unavailable_policy"] })}>
              <option value="no_command">No command for the batch</option>
              <option value="mapping">Mapping's explicit entry</option>
            </select>
          </label>
        </div>
        <div className="row4">
          <label>Send Hz<input aria-label="Integrated send Hz" type="number" value={draft.send_hz} disabled={locked} onChange={(e) => setDraft({ ...draft, send_hz: Number(e.target.value) })} /></label>
          <label>Delay µs<input aria-label="Integrated delay" type="number" value={u.delivery_delay_us} disabled={locked} onChange={(e) => setDraft({ ...draft, uart: { ...u, delivery_delay_us: Number(e.target.value) } })} /></label>
          <label>Drop p<input aria-label="Integrated drop" type="number" step="0.05" value={u.drop_probability} disabled={locked} onChange={(e) => setDraft({ ...draft, uart: { ...u, drop_probability: Number(e.target.value) } })} /></label>
          <label>Corrupt p<input aria-label="Integrated corrupt" type="number" step="0.05" value={u.corrupt_probability} disabled={locked} onChange={(e) => setDraft({ ...draft, uart: { ...u, corrupt_probability: Number(e.target.value) } })} /></label>
          <label>Truncate p<input aria-label="Integrated truncate" type="number" step="0.05" value={u.truncate_probability} disabled={locked} onChange={(e) => setDraft({ ...draft, uart: { ...u, truncate_probability: Number(e.target.value) } })} /></label>
          <label>Seed<input aria-label="Integrated seed" type="number" value={u.seed} disabled={locked} onChange={(e) => setDraft({ ...draft, uart: { ...u, seed: Number(e.target.value) } })} /></label>
          <label>Motor timeout ms<input aria-label="Motor timeout" type="number" value={draft.motor.command_timeout_us == null ? "" : draft.motor.command_timeout_us / 1000} disabled={locked}
            onChange={(e) => setDraft({ ...draft, motor: { ...draft.motor, command_timeout_us: e.target.value === "" ? null : Math.round(Number(e.target.value) * 1000) } })} /></label>
        </div>
        <div className="actions">
          <button type="button" disabled={locked} onClick={() => apply({ send_hz: draft.send_hz, uart: draft.uart, motor: draft.motor })}>Apply transport &amp; motor</button>
          {!running && m.state !== "retiring" && m.state !== "start_failed"
            ? <button type="button" className="primary" data-testid="int-start" onClick={() => act(() => api.integratedControl("start"))}>Start integrated</button>
            : <button type="button" data-testid="int-stop" onClick={() => act(() => api.integratedControl("stop"))}>Stop</button>}
          <button type="button" disabled={!running} data-testid="int-restart" onClick={() => act(() => api.integratedControl("restart"))}>Restart</button>
          {s?.vision_state === "paused"
            ? <button type="button" disabled={!running} onClick={() => act(() => api.integratedControl("resume"))}>Resume source</button>
            : <button type="button" disabled={!running || s?.vision_state !== "running"} onClick={() => act(() => api.integratedControl("pause"))}>Pause source</button>}
        </div>
        <p className="notice warn small" data-testid="int-labels">
          {opts.example_label}. {draft.profile === "experimental24"
            ? "Experimental 24-patch receiver — not production ESP32-S3 firmware. Motor parameters are illustrative, not measured."
            : "Production 16-patch LED firmware (unchanged sketch, native build, mock HAL). Legacy state 0 is NOT off (25 %, 1 Hz)."}
          {" "}Source and vision settings: configuration panel (right). Profile, classifier, mapping, UART and motor settings are pinned per session (Restart to change); normalization is live-editable.
        </p>
        {s && <p className="mono small muted" data-testid="int-ids">classifier {s.classifier_strategy} {s.classifier_id} · normalization {s.normalization_id} · {s.mapping_id ? `mapping ${s.mapping_name} ${s.mapping_id}` : `legacy mapping ${s.legacy_mapping_name} ${s.legacy_mapping_id}`}</p>}
        {s?.profile === "experimental24" && comms && <p className="notice warn small" data-testid="int-nibbles">Experimental receiver policy: this session's receiver accepts only the pinned mapping's wire states ({comms.valid_nibbles.join(", ")}). Fixed for the session; not production firmware behaviour.</p>}
      </section>

      {/* ---------------------------------------------------------------- B. vision */}
      <section className="panel" data-testid="int-vision">
        <h2>Vision <span className="muted small">{presentation ? `frame #${presentation.message.features?.frame_id} · ${presentation.message.features?.grid_mode}` : "no frame of this integrated session"}</span></h2>
        <div className="views">
          <ViewCanvas kind="original" title="Source frame" presentation={presentation} overlay={overlay} mirror={mirror} selected={selected} onSelect={setSelected} />
          <ViewCanvas kind="gray" title="Preprocessed" presentation={presentation} overlay={overlay} mirror={mirror} selected={selected} onSelect={setSelected} />
          <ViewCanvas kind="edges" title="Canny edges" presentation={presentation} overlay={overlay} mirror={mirror} selected={selected} onSelect={setSelected} />
          <ViewCanvas kind="edge_heat" title="Edge density" presentation={presentation} overlay={overlay} mirror={mirror} selected={selected} onSelect={setSelected} />
          <ViewCanvas kind="flow_raw" title="DIS optical flow" presentation={presentation} overlay={overlay} mirror={mirror} selected={selected} onSelect={setSelected}
            unavailable={presentation && !presentation.message.features?.flow_interval ? "No flow history" : null} />
          <ViewCanvas kind="motion_heat" title="Motion magnitude" presentation={presentation} overlay={overlay} mirror={mirror} selected={selected} onSelect={setSelected}
            unavailable={presentation && !presentation.message.features?.flow_interval ? "No flow history" : null} />
        </div>
      </section>

      <div className="int-grid">
        {/* ---------------------------------------------------------------- C. classification */}
        <section className="panel" data-testid="int-classification" data-result={cl?.result_seq ?? ""}>
          <h2>Classification {cl && <span className="mono small muted">result #{cl.result_seq} · frame #{cl.provenance.frame_id} · {cl.provenance.classifier_strategy ?? ""}</span>}
            {cl && <span className={`pill ${cl.actionable ? "" : "warn"}`} data-testid="int-actionable">{cl.actionable ? "actionable batch" : "not actionable"}</span>}</h2>
          {!cl ? <p className="muted">No classification result{running ? " yet" : ""}.</p> : (
            <>
              <div className="state-grid" style={{ gridTemplateColumns: `repeat(${cl.grid_cols}, 1fr)` }} data-testid="int-class-grid" data-rows={cl.grid_rows} data-cols={cl.grid_cols}>
                {(cl.patches ?? []).map((p) => (
                  <button key={p.patch_id} type="button" className={`cell${sel === p.patch_id ? " sel" : ""}${p.valid ? "" : " na"}`} style={{ background: heat(categoryLevel(p)) }}
                    onClick={() => setSelected(p.patch_id)} data-patch={p.patch_id} data-category={p.category ?? ""} data-wire={p.wire_state ?? p.legacy_state ?? ""}
                    title={`${p.category ?? "unavailable"}${p.reasons.length ? ` — ${p.reasons.join("; ")}` : ""}`}>
                    <span className="pid">{p.patch_id}</span>
                    <span className="sv">{p.category ?? "—"}</span>
                    <span className="pid">{p.command ? (p.command.off ? "off" : `w${p.wire_state}`) : p.legacy_state != null ? `L${p.legacy_state}` : "no cmd"}</span>
                  </button>
                ))}
              </div>
              {!cl.actionable && <p className="notice warn small" data-testid="int-not-actionable">No new command: {cl.reason}</p>}
              <p className="mono small muted">classified in {fmt(cl.classify_ms, 2)} ms (wall) · capture → classified {fmt(cl.capture_to_classified_ms, 1)} ms (wall) · source t {fmt(cl.provenance.source_time_s, 3)} s ({cl.provenance.time_basis ?? "—"}) · rev {cl.provenance.config_revision} · gen {cl.provenance.continuity_generation}</p>
            </>
          )}
        </section>

        {/* ---------------------------------------------------------------- E. tactile output */}
        <section className="panel" data-testid="int-tactile">
          <h2>Tactile output <span className="muted small">{s?.profile === "legacy16" ? "native firmware LEDs (observed)" : "modeled ERM array (receiver-authorized)"}</span>
            <span className={`pill ${comms?.output_authority === "current" || motors ? "" : "warn"}`} data-testid="int-authority">{s?.profile === "legacy16" ? (comms?.output_authority ?? "no session") : comms ? (comms.state === "running" ? "receiver-authorized" : `receiver ${comms.state}`) : "no session"}</span></h2>
          {current && m.trajectory && !m.trajectory.complete &&
            <div className="banner warn" data-testid="int-trajectory-incomplete">Incomplete trajectory: {m.trajectory.lost_events} receiver-applied event(s) lost between polls. The output below is missing those commands; nothing was substituted for them.</div>}
          {motors ? (
            <>
              <div className="state-grid motor-grid" style={{ gridTemplateColumns: `repeat(${cols}, 1fr)` }} data-testid="int-motor-grid">
                {motors.channels.map((c, i) => (
                  <button key={i} type="button" className={`cell${sel === i ? " sel" : ""}`} onClick={() => setSelected(i)} data-patch={i}
                    data-off={c.off ? "1" : "0"} data-expired={c.expired ? "1" : "0"} data-speed={c.speed_norm} style={{ background: heat(c.speed_norm) }}
                    title={`commanded ${c.off ? "OFF" : `duty ${c.duty} ${c.pattern}`}${c.expired ? " (expired)" : ""} · modeled speed ${(c.speed_norm * 100).toFixed(0)} %`}>
                    <span className="pid">{i}</span>
                    <span className="sv">{c.off ? (c.command_t_us == null ? "·" : "OFF") : c.expired ? "exp" : `${Math.round(c.duty * 100)}%`}</span>
                    <span className="pid">{(c.speed_norm * 100).toFixed(0)}%{c.pattern === "pulse" ? (c.gate_on ? " ▮" : " ▯") : ""}</span>
                  </button>
                ))}
              </div>
              <p className="muted small">Cell: commanded drive (OFF = explicit off command, · = never commanded, exp = command expired) / modeled speed (% of nominal). {motors.note}</p>
              <MotorTrace trace={trace} patch={sel} />
              <p className="mono small muted" data-testid="int-motor-time">motor time {ms(motors.t_us)} ms (virtual, receiver timeline) · timeout {motors.params.command_timeout_us == null ? "none" : `${motors.params.command_timeout_us / 1000} ms`}</p>
            </>
          ) : native ? (
            <>
              <div className="led-grid" data-testid="int-led-grid">
                {Array.from({ length: 16 }, (_, p) => {
                  const led = (p % 4) * 4 + Math.floor(p / 4); // physical LED (r, c) shows wire patch p = r + 4c (sketch line 161)
                  const v = native.led_on[led] ?? 0;
                  return <div key={p} className={`led${sel === p ? " sel" : ""}`} style={{ opacity: 0.15 + 0.85 * Math.min(1, v / 0.25) }} onClick={() => setSelected(p)}
                    data-patch={p} data-drive={v.toFixed(4)} title={`patch ${p} → physical LED r${Math.floor(led / 4)} c${led % 4}: ${(v * 100).toFixed(1)}% drive · depth ${native.depth[p]}% · blink ${native.blink[p]}`}><span>{p}</span></div>;
                })}
              </div>
              <p className="muted small">Canonical patch layout (row-major). Brightness = firmware GPIO/PCA9685 drive over its last virtual window; the physical LED wiring is transposed (p = r + 4c). Firmware-observed output, not a motor model.</p>
            </>
          ) : <p className="muted" data-testid="int-no-output">{!s ? "No integrated session." : `No authoritative receiver output (${comms?.output_authority ?? "no comms session"}).`}</p>}
          {lastApp && <p className="mono small" data-testid="int-last-app">last applied: packet {lastApp.packet_seq} (wire id {lastApp.wire_frame_id}) · result #{lastApp.result_seq} · frame #{lastApp.frame_id} · receiver t {ms(lastApp.vt_applied_us)} ms (virtual)
            {cl && lastApp.result_seq !== cl.result_seq ? <span className="pill warn" data-testid="int-app-lag"> applied output is from result #{lastApp.result_seq}; newest result is #{cl.result_seq}</span> : null}</p>}
          {lastPkt && lastPkt.vt_applied_us != null && <p className="mono small muted">virtual latency enqueue → receiver application: {ms(lastPkt.vt_applied_us - lastPkt.vt_enqueue_us)} ms (virtual UART time; separate from wall-clock processing)</p>}
        </section>

        {/* ---------------------------------------------------------------- F. patch inspector */}
        <section className="panel" data-testid="int-patch-inspector" data-patch={sel}>
          <h2>Patch {sel} <span className="muted small">row {Math.floor(sel / cols)} · col {sel % cols} · canonical id {sel}</span></h2>
          <div className="kv-grid compact">
            <div className="kv"><span className="k">Edge density (raw → norm)</span><span className="v mono" data-testid="pi-edge">{fmt(patch?.edge_density)} → {fmt(patch?.edge_norm)}</span></div>
            <div className="kv"><span className="k">Motion {patch?.motion_source ?? ""} (raw → norm)</span><span className="v mono" data-testid="pi-motion">{fmt(patch?.motion)} → {fmt(patch?.motion_norm)}</span></div>
            <div className="kv"><span className="k">Availability</span><span className="v mono" data-testid="pi-avail">{patch ? (patch.valid ? "available" : `unavailable: ${patch.reasons.join("; ")}`) : "—"}</span></div>
            <div className="kv"><span className="k">Category (result #{cl?.result_seq ?? "—"})</span><span className="v mono" data-testid="pi-category">{patch?.category ?? "—"}</span></div>
            <div className="kv"><span className="k">Intended wire state</span><span className="v mono" data-testid="pi-intended">{patch ? (patch.wire_state ?? patch.legacy_state ?? "none") : "—"}{patch?.command ? ` (${patch.command.off ? "explicit off" : `level ${patch.command.intensity_level}, duty ${patch.command.duty}, ${patch.command.pattern}`})` : ""}{cl && !cl.actionable ? " · not sent (batch not actionable)" : ""}</span></div>
            <div className="kv"><span className="k">Last transmitted (packet {packets[0]?.packet_seq ?? "—"})</span><span className="v mono" data-testid="pi-sent">{packets[0] ? `${packets[0].states[sel]} · result #${packets[0].result_seq} · ${packets[0].result ?? packets[0].stage}` : "—"}</span></div>
            <div className="kv"><span className="k">Receiver-applied (packet {lastApp?.packet_seq ?? "—"})</span><span className="v mono" data-testid="pi-received">{lastApp ? `${lastApp.states[sel]} at ${ms(lastApp.vt_applied_us)} ms (virtual)` : native ? `firmware depth ${native.depth[sel]}% · blink ${native.blink[sel]}` : "none"}</span></div>
            {ch && <div className="kv"><span className="k">Motor command</span><span className="v mono" data-testid="pi-motor-cmd">{ch.off ? (ch.command_t_us == null ? "none yet (initial zero drive)" : "explicit off") : `duty ${ch.duty} · ${ch.pattern}${ch.pattern === "pulse" ? ` ${ch.on_ms}/${ch.off_ms} ms` : ""}${ch.expired ? " · EXPIRED" : ""}`}</span></div>}
            {ch && <div className="kv"><span className="k">Modeled response</span><span className="v mono" data-testid="pi-motor-resp">{(ch.speed_norm * 100).toFixed(1)} % of nominal ({ch.omega_rpm} rpm, modeled, not measured){ch.pattern === "pulse" ? ` · gate ${ch.gate_on ? "on" : "off"}` : ""}</span></div>}
          </div>
          {patch && lastApp && patch.wire_state != null && lastApp.states[sel] !== patch.wire_state
            ? <p className="notice small" data-testid="pi-differs">Intended (newest result #{cl?.result_seq}) and receiver-applied (result #{lastApp.result_seq}) differ: the newest result has not been received and applied (pipeline latency or transport fault).</p> : null}
        </section>

        {/* ---------------------------------------------------------------- D. communications */}
        <section className="panel" data-testid="int-comms">
          <h2>Packets <span className="muted small">{comms ? `${cc.generated ?? 0} generated · ${cc.accepted ?? 0} accepted · ${cc.rejected ?? 0} rejected · ${(cc.dropped ?? 0) + (cc.overflow ?? 0)} dropped · ${cc.incomplete ?? 0} incomplete · ${cc.unresolved ?? 0} unresolved · ${cc.no_command ?? 0} ticks without command` : ""}</span></h2>
          {comms && <p className="mono small muted" data-testid="int-comms-info">comms {comms.state} · virtual t {ms(comms.vt_us)} ms · {comms.send_hz} Hz · baud {comms.uart.baud} · delay {comms.uart.delivery_delay_us} µs · drop {comms.uart.drop_probability} · corrupt {comms.uart.corrupt_probability} · truncate {comms.uart.truncate_probability} · seed {comms.uart.seed} · FIFO {comms.fifo_bytes} B · in flight {comms.in_flight}</p>}
          {comms?.no_command_reason && <p className="muted small" data-testid="int-no-command">Last tick without a packet: {comms.no_command_reason}</p>}
          <table className="patch-table" data-testid="int-packets">
            <thead><tr><th>seq</th><th>wire id</th><th>result #</th><th>frame</th><th>enq (ms)</th><th>applied (ms)</th><th>fault</th><th>receiver outcome</th></tr></thead>
            <tbody>
              {packets.map((p) => (
                <tr key={p.packet_seq} className={pkt?.packet_seq === p.packet_seq ? "sel" : ""} onClick={() => setPktSel(p.packet_seq)} data-testid={`int-pkt-${p.packet_seq}`} data-result={p.result ?? ""}>
                  <td>{p.packet_seq}</td><td>{p.wire_frame_id}</td><td>{p.result_seq ?? "—"}</td><td>{p.frame_id ?? "—"}</td><td>{ms(p.vt_enqueue_us)}</td><td>{ms(p.vt_applied_us)}</td>
                  <td>{p.fault ?? ""}</td><td className={`res-${p.result ?? "pending"}`}>{p.result ?? p.stage}{p.frame_provenance === "mixed" ? " (mixed)" : ""}</td>
                </tr>
              ))}
            </tbody>
          </table>
          {pkt && (
            <div className="kv-grid compact" data-testid="int-pkt-detail" data-seq={pkt.packet_seq}>
              <div className="kv"><span className="k">Transmitted states</span><span className="v mono">{pkt.states.join(" ")}</span></div>
              <div className="kv"><span className="k">Receiver decoded</span><span className="v mono">{pkt.decoded_states ? pkt.decoded_states.join(" ") : "— (not accepted)"}</span></div>
              <div className="kv"><span className="k">Outcome</span><span className="v mono">{pkt.result ?? `pending (${pkt.stage})`}{pkt.reason ? ` — ${pkt.reason}` : ""}{pkt.reason_basis === "host_inferred" ? " (host-inferred)" : ""}</span></div>
              <div className="kv"><span className="k">Virtual timing</span><span className="v mono">enqueue {ms(pkt.vt_enqueue_us)} · delivered {ms(pkt.vt_delivered_us)} · applied {ms(pkt.vt_applied_us)} ms</span></div>
            </div>
          )}
          <p className="muted small">Full byte-level detail (COBS, CRC, transmitted bytes): Communications workspace packet inspector.</p>
        </section>

        {/* ---------------------------------------------------------------- metrics */}
        <section className="panel" data-testid="int-metrics">
          <h2>Pipeline metrics <span className="muted small">wall-clock and virtual values are labelled separately</span></h2>
          <div className="kv-grid compact">
            <div className="kv"><span className="k">Vision FPS (wall)</span><span className="v mono">capture {fmt(live?.performance.throughput?.capture_fps, 1)} · processing {fmt(live?.performance.throughput?.processing_fps, 1)}</span></div>
            <div className="kv"><span className="k">Classification (wall)</span><span className="v mono" data-testid="int-class-rate">{fmt(m.metrics?.classification_hz ?? null, 1)} Hz · {fmt(m.metrics?.classify_ms_mean ?? null, 2)} ms mean</span></div>
            <div className="kv"><span className="k">Results</span><span className="v mono" data-testid="int-counts">{counts.frames_classified ?? 0} classified · {counts.actionable ?? 0} actionable · {counts.not_actionable ?? 0} not actionable · {counts.superseded_unsent ?? 0} superseded before a send · {counts.frames_skipped ?? 0} vision frames skipped</span></div>
            <div className="kv"><span className="k">Transmission</span><span className="v mono">{counts.sent ?? 0} sent · {counts.no_new_command_ticks ?? 0} ticks without a new actionable result</span></div>
            <div className="kv"><span className="k">Receiver-authorized</span><span className="v mono" data-testid="int-apps">{counts.motor_applications ?? 0} applied · {counts.applications_skipped ?? 0} not applied (evidence) · {cc.delivered ?? 0} delivered</span></div>
            <div className="kv"><span className="k">Motor time (virtual)</span><span className="v mono">{ms(m.metrics?.motor_t_us)} ms</span></div>
          </div>
        </section>
      </div>
    </div>
  );
}

function MotorTrace({ trace, patch }: { trace: [number, number][]; patch: number }) {
  if (trace.length < 2) return <p className="muted small" data-testid="int-trace-empty">No modeled response trace yet.</p>;
  const t0 = trace[0][0], t1 = trace[trace.length - 1][0];
  const W = 360, H = 70, span = Math.max(1, t1 - t0);
  const pts = trace.map(([t, v]) => `${((t - t0) / span) * W},${H - v * (H - 4) - 2}`).join(" ");
  return (
    <figure className="trace" data-testid="int-trace" data-points={trace.length}>
      <svg width={W} height={H} viewBox={`0 0 ${W} ${H}`} role="img" aria-label={`Modeled speed of patch ${patch}`}>
        <rect x="0" y="0" width={W} height={H} fill="var(--surface-2)" />
        <polyline points={pts} fill="none" stroke="var(--accent)" strokeWidth="1.5" />
      </svg>
      <figcaption className="muted small">Patch {patch}: modeled speed (0–100 % of nominal) over the last {(span / 1000).toFixed(0)} ms of virtual time</figcaption>
    </figure>
  );
}
