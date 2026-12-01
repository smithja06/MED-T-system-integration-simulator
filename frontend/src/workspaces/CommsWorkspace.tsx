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

function StateGrid({ states, rows, cols, compare, selected, onSelect, testId }: {
  states: (number | null)[]; rows: number; cols: number; compare?: (number | null)[] | null;
  selected?: number | null; onSelect?: (i: number) => void; testId: string;
}) {
  return (
    <div className="state-grid" style={{ gridTemplateColumns: `repeat(${cols}, 1fr)` }} data-testid={testId}>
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

  const reqRev = m?.requested_config.revision;
  useEffect(() => { if (m) setDraft(m.requested_config); }, [reqRev]); // eslint-disable-line react-hooks/exhaustive-deps

  const session = m?.session ?? null;
  const running = m?.state === "running" && stream.synced;
  // identity: a selection belongs to one session; a different current session invalidates it
  useEffect(() => { if (sel && session && sel.session !== session.id) { setSel(null); setDetail(null); } }, [session?.id]); // eslint-disable-line react-hooks/exhaustive-deps
  const latest = m?.packets?.[0] ?? null;
  const target = sel ?? (latest ? { session: latest.session_id, seq: latest.packet_seq } : null);
  useEffect(() => {
    if (!target) { setDetail(null); return; }
    let cancelled = false;
    api.commsPacket(target.session, target.seq).then((r) => {
      if (!cancelled && r.session_id === target.session && r.packet_seq === target.seq) setDetail(r);
    }).catch(() => { if (!cancelled) setDetail(null); });
    return () => { cancelled = true; };
  }, [target?.session, target?.seq]); // eslint-disable-line react-hooks/exhaustive-deps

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
            <button type="button" disabled={!running || session?.continuous} onClick={() => act(() => api.commsSend())}>Send packet</button>
            <label className="check"><input type="checkbox" aria-label="Continuous" checked={!!session?.continuous} disabled={!running} onChange={(e) => act(() => api.commsContinuous(e.target.checked))} /> Continuous</label>
          </div>
          {session && <p className="mono small muted" data-testid="comms-session">session {session.id.slice(0, 8)} · next seq {session.packet_seq_next} · next wire id {session.wire_id_next} · virtual t {(session.vt_us / 1000).toFixed(1)} ms</p>}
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

        <section className="panel" data-testid="packet-inspector">
          <h2>Packet inspector {detail && <span className="muted small mono">session {detail.session_id.slice(0, 8)} · seq {detail.packet_seq}</span>}</h2>
          {!detail ? <p className="muted">No packet yet.</p> : (
            <div className="kv-grid compact">
              <div className="kv"><span className="k">Result</span><span className={`v mono res-${detail.result}`} data-testid="pkt-result">{detail.result}{detail.reason ? ` — ${detail.reason}` : ""}{detail.reason_basis === "host_inferred" ? " (host-inferred)" : ""}</span></div>
              <div className="kv"><span className="k">Wire frame id / host seq</span><span className="v mono" data-testid="pkt-ids">{detail.wire_frame_id} / {detail.packet_seq} (cmd {detail.command_id})</span></div>
              <div className="kv"><span className="k">Header</span><span className="v mono">v{parseInt(detail.raw_hex.slice(0, 2), 16)} · id {detail.wire_frame_id} (LE {detail.raw_hex.slice(2, 6)}) · count {detail.patch_count}</span></div>
              <div className="kv"><span className="k">Packed states</span><span className="v mono">{hex(detail.packed_hex)}</span></div>
              <div className="kv"><span className="k">CRC-8/SMBUS</span><span className="v mono">0x{detail.crc.toString(16).padStart(2, "0")}</span></div>
              <div className="kv"><span className="k">Raw ({detail.raw_hex.length / 2} B)</span><span className="v mono">{hex(detail.raw_hex)}</span></div>
              <div className="kv"><span className="k">COBS + 0x00 ({detail.wire_bytes} B)</span><span className="v mono" data-testid="pkt-wire">{hex(detail.wire_hex)}</span></div>
              <div className="kv"><span className="k">Transmitted</span><span className="v mono" data-testid="pkt-tx">{detail.transmitted_hex ? hex(detail.transmitted_hex) : "— (not transmitted)"}{detail.fault ? ` · fault: ${detail.fault} (${detail.fault_detail})` : ""}</span></div>
              <div className="kv"><span className="k">Virtual wire</span><span className="v mono">{detail.serialization_us.toFixed(1)} µs · tx {detail.vt_tx_start_us?.toFixed(1) ?? "—"} → rx {detail.vt_rx_complete_us?.toFixed(1) ?? "—"} µs (virtual)</span></div>
              <div className="kv"><span className="k">Source</span><span className="v mono">{detail.source_type}{detail.source_frame ? "" : " · no camera frame"}</span></div>
            </div>
          )}
        </section>

        <section className="panel" data-testid="state-compare">
          <h2>Transmitted vs received</h2>
          {detail ? (
            <div className="compare">
              <div><div className="muted small">transmitted (seq {detail.packet_seq})</div><StateGrid states={detail.states} rows={rows} cols={cols} testId="tx-grid" /></div>
              <div><div className="muted small">decoded by receiver {detail.decoded_states ? "" : "(none: not accepted)"}</div>
                <StateGrid states={detail.decoded_states ?? Array(detail.patch_count).fill(null)} rows={rows} cols={cols} compare={detail.states} testId="rx-grid" /></div>
            </div>
          ) : <p className="muted">No packet selected.</p>}
        </section>

        <section className="panel" data-testid="receiver-output">
          <h2>Receiver output</h2>
          {!out ? <p className="muted" data-testid="no-output">No current output{m.state !== "running" ? " (no running comms session)" : ""}.</p> : native ? (
            <>
              <p className="notice small">{session?.label}. LED drive below is derived from the firmware's own GPIO/PCA9685 writes over its last virtual run window ({(native.window_us / 1000).toFixed(1)} ms).</p>
              <div className="compare">
                <div><div className="muted small">firmware decoded state (logical patch order)</div>
                  <StateGrid states={native.depth.map((d, i) => ({ 25: 0, 60: 1, 100: 2 } as Record<number, number>)[d] + (native.blink[i] << 2))} rows={4} cols={4} testId="native-state" /></div>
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
              {m.native_host && <p className="mono small muted" data-testid="native-health">native host {m.native_host.alive ? "alive" : "stopped"} · {m.native_host.requests} IPC requests · p50 {m.native_host.ipc_ms_p50?.toFixed(2) ?? "—"} ms</p>}
            </>
          ) : exp ? (
            <>
              <p className="notice warn small">{session?.label}. ERM/motor output modelling is deferred to Phase 4.</p>
              <StateGrid states={exp.states} rows={exp.rows} cols={exp.cols} testId="exp-state" />
              <p className="muted small">{exp.applied_frames} frames applied · {exp.output_note}</p>
            </>
          ) : null}
        </section>

        <section className="panel" data-testid="packet-history">
          <h2>Packet history <span className="muted small">{m.counts ? `${m.counts.generated} generated · ${m.counts.accepted} accepted · ${m.counts.rejected} rejected · ${m.counts.dropped} dropped · ${m.counts.incomplete} incomplete` : ""}</span></h2>
          <table className="patch-table">
            <thead><tr><th>seq</th><th>wire id</th><th>t (ms, virt)</th><th>B</th><th>fault</th><th>result</th></tr></thead>
            <tbody>
              {(m.packets ?? []).map((p) => (
                <tr key={`${p.session_id}-${p.packet_seq}`} className={target && target.session === p.session_id && target.seq === p.packet_seq ? "sel" : ""}
                  onClick={() => setSel({ session: p.session_id, seq: p.packet_seq })} data-testid={`pkt-row-${p.packet_seq}`}>
                  <td>{p.packet_seq}</td><td>{p.wire_frame_id}</td><td>{(p.vt_enqueue_us / 1000).toFixed(1)}</td><td>{p.wire_bytes}</td><td>{p.fault ?? ""}</td><td className={`res-${p.result}`}>{p.result}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </section>
      </div>
    </div>
  );
}
