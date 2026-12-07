import { useEffect, useState } from "react";
import { ApiError, api } from "../api/client";
import {
  describeState, LEGACY_STATES, type CommsMessage, type ExperimentalOutput, type NativeOutput, type PacketRecord,
} from "../contracts/comms";
import type { CommsConfig } from "../contracts/generated";
import type { CommsStream } from "../hooks/useCommsStream";

const PATTERNS = ["manual", "fill", "sequential", "checkerboard", "single", "moving", "random"] as const;
const DIMS: Record<string, [number, number]> = { legacy16: [4, 4], experimental24: [6, 4] };
const hex = (h: string) => (h.match(/.{1,2}/g) ?? []).join(" ");
const DEPTH_TO_BITS: Record<number, number> = { 25: 0, 60: 1, 100: 2 };

/**
 * Grid dimensions of a packet come from the PACKET (its receiver profile and declared patch count), never from the
 * currently requested profile, so historical bytes are never reinterpreted (Phase 3.1, B-04).
 */
export function packetDims(p: { receiver_profile: string; patch_count: number }): [number, number] {
  const d = DIMS[p.receiver_profile];
  if (d && d[0] * d[1] === p.patch_count) return d;
  return [Math.ceil(p.patch_count / 4), 4];
}

/** Firmware state as a legacy state value, or null where the firmware holds no valid decoded state (TD-02). */
function firmwareState(depth: number, blink: number): number | null {
  const bits = DEPTH_TO_BITS[depth];
  return bits === undefined || blink < 0 || blink > 2 ? null : bits + (blink << 2);
}

function StateGrid({ states, rows, cols, compare, selected, onSelect, testId, packetKey }: {
  states: (number | null)[]; rows: number; cols: number; compare?: (number | null)[] | null;
  selected?: number | null; onSelect?: (i: number) => void; testId: string; packetKey?: string;
}) {
  return (
    <div className="state-grid" style={{ gridTemplateColumns: `repeat(${cols}, 1fr)` }} data-testid={testId}
      data-rows={rows} data-cols={cols} data-packet={packetKey}>
      {Array.from({ length: rows * cols }, (_, i) => {
        const s = states[i] ?? null;
        const diff = compare != null && compare[i] !== s;
        return (
          <button key={i} type="button" className={`cell${selected === i ? " sel" : ""}${diff ? " diff" : ""}${s === null ? " na" : ""}`}
            onClick={onSelect ? () => onSelect(i) : undefined} disabled={!onSelect} title={s === null ? "unavailable" : describeState(s)}
            data-patch={i} data-state={s ?? ""}>
            <span className="pid">{i}</span>
            <span className="sv">{s === null ? "—" : s}</span>
          </button>
        );
      })}
    </div>
  );
}

export function CommsWorkspace({ stream }: { stream: CommsStream }) {
  const m: CommsMessage | null = stream.message;
  const [draft, setDraft] = useState<CommsConfig | null>(null);
  const [selPatch, setSelPatch] = useState<number | null>(0);
  const [sel, setSel] = useState<{ session: string; seq: number } | null>(null);
  const [detail, setDetail] = useState<PacketRecord | null>(null);
  const [error, setError] = useState<string | null>(null);

  // TD-03: a backend restart can reuse a revision number, so the draft follows (epoch, revision).
  const reqRev = m?.requested_config.revision;
  const epoch = m?.epoch_wall_time;
  useEffect(() => { if (m) setDraft(m.requested_config); }, [reqRev, epoch]); // eslint-disable-line react-hooks/exhaustive-deps

  const session = m?.session ?? null;
  const running = m?.state === "running" && stream.synced;
  // B-04 identity: the history lists the packets of exactly one session (the message's session). A selection is
  // valid only for that session; any other selection is ignored synchronously (and cleared by the effect below).
  const historySession = session?.id ?? null;
  const packets = (m?.packets ?? []).filter((p) => p.session_id === historySession);
  const validSel = sel && sel.session === historySession ? sel : null;
  useEffect(() => { if (sel && sel.session !== historySession) setSel(null); }, [historySession]); // eslint-disable-line react-hooks/exhaustive-deps
  const latest = packets[0] ?? null;
  const target = validSel ?? (latest ? { session: latest.session_id, seq: latest.packet_seq } : null);
  const targetSummary = target ? packets.find((p) => p.packet_seq === target.seq) : undefined;
  useEffect(() => {
    if (!target) return;
    let cancelled = false;
    api.commsPacket(target.session, target.seq).then((r) => {
      if (!cancelled && r.session_id === target.session && r.packet_seq === target.seq) setDetail(r);
    }).catch(() => { /* nothing new is shown: the render guard only shows an exact identity match */ });
    return () => { cancelled = true; };
    // refetch when the packet's lifecycle advances (queued -> delivered -> applied)
  }, [target?.session, target?.seq, targetSummary?.stage, targetSummary?.result]); // eslint-disable-line react-hooks/exhaustive-deps
  // Render guard: only a record whose identity equals the current target is ever shown (no stale or late detail).
  const shown = detail && target && detail.session_id === target.session && detail.packet_seq === target.seq ? detail : null;
  const historical = !!shown && !(running && session?.id === shown.session_id);

  const act = async (fn: () => Promise<unknown>) => {
    setError(null);
    try { await fn(); } catch (e) { setError(e instanceof ApiError ? `${e.code}: ${e.message}` : String(e)); }
  };
  const apply = (patch: Partial<CommsConfig>) => act(async () => setDraft(await api.patchComms(patch as never)));

  if (!m || !draft) return <section className="panel"><h2>Communications</h2><p className="muted">Waiting for the comms link…</p></section>;
  const profile = draft.profile;
  const [rows, cols] = DIMS[profile];
  const manual = draft.manual_states && draft.manual_states.length === rows * cols ? draft.manual_states : Array(rows * cols).fill(0);
  const out = stream.synced && m.state === "running" ? m.output ?? null : null; // never show non-current output
  const native = session?.config.profile === "legacy16" ? (out as NativeOutput | null) : null;
  const exp = session?.config.profile === "experimental24" ? (out as ExperimentalOutput | null) : null;
  const u = draft.uart;
  const busy = !!session?.workers.length;
  const pd: [number, number] | null = shown ? packetDims(shown) : null;
  const pkey = shown ? `${shown.session_id}:${shown.packet_seq}` : undefined;
  const c = m.counts;

  return (
    <div className="comms" data-testid="comms-workspace">
      {error && <div className="banner error" role="alert" data-testid="comms-error">{error}</div>}
      {!stream.synced && <div className="banner warn" data-testid="comms-stale">Comms link {stream.connection}: nothing shown is current.</div>}
      {m.error && <div className="banner error" data-testid="comms-session-error">Comms session: {m.error}</div>}

      <div className="comms-grid">
        <section className="panel" data-testid="comms-config">
          <h2>Receiver &amp; transport <span className={`pill state-${m.state}`} data-testid="comms-state">{m.state}</span></h2>
          <label>Receiver profile
            <select aria-label="Receiver profile" value={profile} disabled={!!session && m.state !== "idle"} onChange={(e) => apply({ profile: e.target.value as CommsConfig["profile"] })}>
              <option value="legacy16" disabled={!m.native.available}>Legacy 16-patch (native firmware){m.native.available ? "" : " — unavailable"}</option>
              <option value="experimental24">Experimental 24-patch receiver</option>
            </select>
          </label>
          <p className={`notice small ${profile === "experimental24" ? "warn" : ""}`} data-testid="profile-label">{m.labels[profile]}</p>
          {!m.native.available && <p className="notice warn small" data-testid="native-unavailable">Native firmware unavailable: {m.native.reason}</p>}
          <div className="row3">
            <label>Baud<input aria-label="Baud" type="number" value={u.baud} disabled={!!session && m.state !== "idle"} onChange={(e) => setDraft({ ...draft, uart: { ...u, baud: Number(e.target.value) } })} /></label>
            <label>Send Hz<input aria-label="Send Hz" type="number" value={draft.send_hz} onChange={(e) => setDraft({ ...draft, send_hz: Number(e.target.value) })} /></label>
            <label>Delay µs<input aria-label="Delay" type="number" value={u.delivery_delay_us} disabled={!!session && m.state !== "idle"} onChange={(e) => setDraft({ ...draft, uart: { ...u, delivery_delay_us: Number(e.target.value) } })} /></label>
          </div>
          <div className="row3">
            <label>Drop p<input aria-label="Drop probability" type="number" step="0.05" value={u.drop_probability} disabled={!!session && m.state !== "idle"} onChange={(e) => setDraft({ ...draft, uart: { ...u, drop_probability: Number(e.target.value) } })} /></label>
            <label>Corrupt p<input aria-label="Corrupt probability" type="number" step="0.05" value={u.corrupt_probability} disabled={!!session && m.state !== "idle"} onChange={(e) => setDraft({ ...draft, uart: { ...u, corrupt_probability: Number(e.target.value) } })} /></label>
            <label>Truncate p<input aria-label="Truncate probability" type="number" step="0.05" value={u.truncate_probability} disabled={!!session && m.state !== "idle"} onChange={(e) => setDraft({ ...draft, uart: { ...u, truncate_probability: Number(e.target.value) } })} /></label>
          </div>
          <p className="muted small">UART faults, baud and delay apply to the next session (wire timing is fixed per session).</p>
          <div className="actions">
            <button type="button" onClick={() => apply({ send_hz: draft.send_hz, ...(session && m.state !== "idle" ? {} : { uart: draft.uart }) })}>Apply</button>
            {!session || m.state === "idle" || m.state === "error"
              ? <button type="button" className="primary" onClick={() => act(async () => { if (m.state === "error") await api.commsControl("stop"); await api.commsControl("start"); })}>Start comms</button>
              : <button type="button" onClick={() => act(() => api.commsControl("stop"))}>Stop comms</button>}
            <button type="button" disabled={!running || busy} onClick={() => act(() => api.commsSend())}>Send packet</button>
            <button type="button" disabled={!running || busy} onClick={() => act(() => api.commsAdvance())} title="Let one send period of virtual time pass without sending">Advance 1 period</button>
            <label className="check"><input type="checkbox" aria-label="Continuous" checked={!!session?.continuous} disabled={!running} onChange={(e) => act(() => api.commsContinuous(e.target.checked))} /> Continuous</label>
          </div>
          {session && <p className="mono small muted" data-testid="comms-session" data-session={session.id}>session {session.id.slice(0, 8)} · next seq {session.packet_seq_next} · next wire id {session.wire_id_next} · virtual t {(session.vt_us / 1000).toFixed(1)} ms · in flight {m.in_flight ?? 0}</p>}
          {m.state === "unreconciled" && <p className="notice warn small" data-testid="comms-unreconciled">Stop is incomplete: resources are released, but {m.transport_events_outstanding ?? "some"} delivery event(s) are not yet accounted. Stop again to retry; Start is refused until then.</p>}
          {session && session.workers.some((w) => w.state === "retiring") && <p className="notice warn small" data-testid="worker-retiring">Continuous worker {session.workers.map((w) => `#${w.id} ${w.state}`).join(", ")}: waiting for it to exit.</p>}
        </section>

        <section className="panel" data-testid="state-editor">
          <h2>State source <span className="muted small">{rows}×{cols} · test states, not classifier output</span></h2>
          <div className="row3">
            <label>Pattern
              <select aria-label="Pattern" value={draft.pattern} onChange={(e) => apply({ pattern: e.target.value as CommsConfig["pattern"], ...(e.target.value === "manual" ? { manual_states: manual } : {}) })}>
                {PATTERNS.map((p) => <option key={p} value={p}>{p}</option>)}
              </select>
            </label>
            <label>State<select aria-label="State" value={draft.state} onChange={(e) => apply({ state: Number(e.target.value) })}>
              {LEGACY_STATES.map((s) => <option key={s} value={s}>{s} ({describeState(s)})</option>)}
            </select></label>
            <label>Seed<input aria-label="Seed" type="number" value={draft.seed} onChange={(e) => setDraft({ ...draft, seed: Number(e.target.value) })} onBlur={() => apply({ seed: draft.seed })} /></label>
          </div>
          <StateGrid states={manual} rows={rows} cols={cols} selected={selPatch} onSelect={setSelPatch} testId="manual-grid" />
          {selPatch !== null && (
            <div className="row3">
              <label>Patch {selPatch} state
                <select aria-label="Patch state" value={manual[selPatch] ?? 0} onChange={(e) => { const next = [...manual]; next[selPatch] = Number(e.target.value); apply({ pattern: "manual", manual_states: next }); }}>
                  {LEGACY_STATES.map((s) => <option key={s} value={s}>{s} ({describeState(s)})</option>)}
                </select>
              </label>
              <label>&nbsp;<button type="button" onClick={() => apply({ pattern: "manual", manual_states: Array(rows * cols).fill(draft.state) })}>Fill all</button></label>
              <label>&nbsp;<button type="button" onClick={() => apply({ pattern: "single", patch: selPatch })}>Single patch</button></label>
            </div>
          )}
          <p className="notice small">Legacy state = (brightness&lt;&lt;2)|depth. <b>State 0 is NOT off</b>: it is 25% intensity blinking at 1 Hz.</p>
        </section>

        <section className="panel" data-testid="packet-inspector" data-session={shown?.session_id ?? ""} data-seq={shown?.packet_seq ?? ""}>
          <h2>Packet inspector {shown && <span className="muted small mono" data-testid="pkt-identity">session {shown.session_id.slice(0, 8)} · seq {shown.packet_seq} · {shown.receiver_profile} · {shown.patch_count} patches</span>}{" "}
            {shown && (historical
              ? <span className="pill warn" data-testid="pkt-historical">historical · not the current running session</span>
              : <span className="pill" data-testid="pkt-current">current session</span>)}</h2>
          {!shown ? <p className="muted">{target ? "Loading packet…" : "No packet yet."}</p> : (
            <div className="kv-grid compact">
              <div className="kv"><span className="k">Result</span><span className={`v mono res-${shown.result ?? "pending"}`} data-testid="pkt-result">{shown.result ?? `pending (${shown.stage})`}{shown.reason ? ` — ${shown.reason}` : ""}{shown.reason_basis === "host_inferred" ? " (host-inferred)" : ""}</span></div>
              <div className="kv"><span className="k">Stage (virtual)</span><span className="v mono" data-testid="pkt-stage">{shown.stage}{shown.vt_delivered_us != null ? ` · delivered ${shown.vt_delivered_us} µs` : ""}{shown.vt_receiver_us != null ? ` · receiver ${shown.vt_receiver_us.toFixed(1)} µs (${shown.receiver_time_basis === "exact_delimiter_arrival" ? "exact" : "firmware, by window end"})` : ""}{shown.vt_applied_us != null ? ` · applied ${shown.vt_applied_us.toFixed(1)} µs` : ""}</span></div>
              <div className="kv"><span className="k">Wire frame id / host seq</span><span className="v mono" data-testid="pkt-ids">{shown.wire_frame_id} / {shown.packet_seq} (cmd {shown.command_id})</span></div>
              <div className="kv"><span className="k">Header</span><span className="v mono" data-testid="pkt-header">v{parseInt(shown.raw_hex.slice(0, 2), 16)} · id {shown.wire_frame_id} (LE {shown.raw_hex.slice(2, 6)}) · count {parseInt(shown.raw_hex.slice(6, 8), 16)}</span></div>
              <div className="kv"><span className="k">Packed states</span><span className="v mono">{hex(shown.packed_hex)}</span></div>
              <div className="kv"><span className="k">CRC-8/SMBUS</span><span className="v mono">0x{shown.crc.toString(16).padStart(2, "0")}</span></div>
              <div className="kv"><span className="k">Raw ({shown.raw_hex.length / 2} B)</span><span className="v mono">{hex(shown.raw_hex)}</span></div>
              <div className="kv"><span className="k">COBS + 0x00 ({shown.wire_bytes} B)</span><span className="v mono" data-testid="pkt-wire">{hex(shown.wire_hex)}</span></div>
              <div className="kv"><span className="k">Transmitted</span><span className="v mono" data-testid="pkt-tx">{shown.transmitted_hex ? hex(shown.transmitted_hex) : "— (not transmitted)"}{shown.fault ? ` · fault: ${shown.fault} (${shown.fault_detail})` : ""}</span></div>
              <div className="kv"><span className="k">Virtual wire (scheduled)</span><span className="v mono">{shown.serialization_us.toFixed(1)} µs · delay {shown.delivery_delay_us} µs · tx {shown.vt_tx_start_us?.toFixed(1) ?? "—"} → rx {shown.vt_rx_complete_us?.toFixed(1) ?? "—"} µs</span></div>
              <div className="kv"><span className="k">Source</span><span className="v mono">{shown.source_type}{shown.source_frame ? "" : " · no camera frame"}</span></div>
            </div>
          )}
        </section>

        <section className="panel" data-testid="state-compare">
          <h2>Transmitted vs received {shown && pd && <span className="muted small mono">seq {shown.packet_seq} · {pd[0]}×{pd[1]}</span>}</h2>
          {shown && pd ? (
            <div className="compare">
              <div><div className="muted small">transmitted (seq {shown.packet_seq})</div><StateGrid states={shown.states} rows={pd[0]} cols={pd[1]} testId="tx-grid" packetKey={pkey} /></div>
              <div><div className="muted small">decoded by receiver {shown.decoded_states ? "" : shown.result === null ? "(pending: not delivered or decoded yet)" : "(none: not accepted)"}</div>
                <StateGrid states={shown.decoded_states ?? Array(shown.patch_count).fill(null)} rows={pd[0]} cols={pd[1]} compare={shown.decoded_states ? shown.states : null} testId="rx-grid" packetKey={pkey} /></div>
            </div>
          ) : <p className="muted">No packet selected.</p>}
        </section>

        <section className="panel" data-testid="receiver-output">
          <h2>Receiver output <span className="muted small">current session only</span></h2>
          {!out ? <p className="muted" data-testid="no-output">No current output{m.state !== "running" ? " (no running comms session)" : ""}.</p> : native ? (
            <>
              <p className="notice small">{session?.label}. LED drive below is derived from the firmware's own GPIO/PCA9685 writes over its last virtual run window ({(native.window_us / 1000).toFixed(1)} ms). Last applied packet: {native.last_applied_seq ?? "none"}.</p>
              <div className="compare">
                <div><div className="muted small">firmware decoded state (logical patch order; — = no valid state)</div>
                  <StateGrid states={native.depth.map((d, i) => firmwareState(d, native.blink[i]))} rows={4} cols={4} testId="native-state" /></div>
                <div><div className="muted small">virtual 4×4 LEDs (physical row, col)</div>
                  <div className="led-grid" data-testid="led-grid">
                    {native.led_on.map((v, i) => (
                      <div key={i} className="led" style={{ opacity: 0.15 + 0.85 * Math.min(1, v / 0.25) }} title={`LED r${Math.floor(i / 4)} c${i % 4}: ${(v * 100).toFixed(1)}% drive · shows patch ${Math.floor(i / 4) + 4 * (i % 4)}`} data-led={i} data-drive={v.toFixed(4)}>
                        <span>{Math.floor(i / 4) + 4 * (i % 4)}</span>
                      </div>
                    ))}
                  </div>
                </div>
              </div>
              <p className="muted small">{native.mapping_note} · {native.events.gpio} GPIO / {native.events.pca} PCA writes total · {native.loops} loop() calls in window</p>
              <table className="stat-table"><thead><tr><th>t (µs, virtual)</th><th>kind</th><th>pin/ch</th><th>value</th></tr></thead>
                <tbody>{native.tail.slice(-8).map((e, i) => <tr key={i}><td>{e[0]}</td><td>{e[1] === "g" ? "GPIO" : e[1] === "p" ? "PCA9685" : e[1]}</td><td>{e[2]}</td><td>{e[3]}</td></tr>)}</tbody></table>
              {m.native_host && <p className="mono small muted" data-testid="native-health">native host {m.native_host.alive ? "alive" : "stopped"} · {m.native_host.requests} IPC requests · p50 {m.native_host.ipc_ms_p50?.toFixed(2) ?? "—"} ms (host-measured)</p>}
            </>
          ) : exp ? (
            <>
              <p className="notice warn small">{session?.label}. Motors are modelled in the Integrated pipeline, not here.</p>
              <StateGrid states={exp.states} rows={exp.rows} cols={exp.cols} testId="exp-state" />
              <p className="muted small">{exp.applied_frames} frames applied · last applied packet {exp.last_applied_seq ?? "none"} · {exp.output_note}</p>
            </>
          ) : null}
        </section>

        <section className="panel" data-testid="packet-history">
          <h2>Packet history <span className="muted small">{c ? `${c.generated} generated · ${c.delivered} delivered · ${c.accepted} accepted · ${c.applied} applied · ${c.rejected} rejected · ${c.dropped + c.overflow} dropped · ${c.incomplete} incomplete · ${m.in_flight ?? 0} in flight` : ""}</span></h2>
          <table className="patch-table">
            <thead><tr><th>seq</th><th>wire id</th><th>t (ms, virt)</th><th>B</th><th>fault</th><th>result</th></tr></thead>
            <tbody>
              {packets.map((p) => (
                <tr key={`${p.session_id}-${p.packet_seq}`} className={target && target.session === p.session_id && target.seq === p.packet_seq ? "sel" : ""}
                  onClick={() => setSel({ session: p.session_id, seq: p.packet_seq })} data-testid={`pkt-row-${p.packet_seq}`}>
                  <td>{p.packet_seq}</td><td>{p.wire_frame_id}</td><td>{(p.vt_enqueue_us / 1000).toFixed(1)}</td><td>{p.wire_bytes}</td><td>{p.fault ?? ""}</td><td className={`res-${p.result ?? "pending"}`}>{p.result ?? p.stage}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </section>
      </div>
    </div>
  );
}
