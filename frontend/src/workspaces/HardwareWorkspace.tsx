/**
 * Phase 6A: hardware configuration workspace. Nominal hardware, requested budgets and ACTUAL applied values are shown
 * apart. Configurations change only at an idle boundary (the backend refuses otherwise); the physical transport is
 * explicit (connect -> arm -> disarm -> disconnect). Modeled output is never presented as confirmed physical output.
 */
import { useCallback, useEffect, useMemo, useState } from "react";
import { ApiError, api } from "../api/client";
import type {
  CapabilityStatus, Describe, HardwareConfig, HardwareStatus, ModuleId, OutputProfile, PcaChannel, PcaSnapshot,
  Registry, Validation,
} from "../contracts/hardware";
import type { IntegratedStream } from "../hooks/useIntegratedStream";

const STATUS_TEXT: Record<CapabilityStatus, string> = {
  available: "available", requires_configuration: "requires configuration", requires_hardware: "requires hardware",
  unsupported: "unsupported on this platform", unverified_on_physical_hardware: "unverified on physical hardware",
  connected: "connected", connection_failed: "connection failed",
};
const STATUS_CLASS: Partial<Record<CapabilityStatus, string>> = {
  available: "res-accepted", connected: "res-accepted", connection_failed: "res-rejected", unsupported: "res-rejected",
};
const COMPUTE: Record<string, string> = { virtual_desktop: "Virtual desktop", docker: "Docker-constrained", physical_pi: "Physical Raspberry Pi" };
const RECEIVER: Record<string, string> = { virtual: "Virtual receiver", physical_esp32: "Physical ESP32" };
const OUTPUT: Record<OutputProfile, string> = {
  legacy_led: "Legacy LED (4×4, native firmware)", direct_erm: "Direct ERM (6×4 virtual motors)",
  dual_pca9685: "Dual PCA9685 ERM (6×4, modeled I²C/PWM)",
};
const ram = (mib: number) => (mib >= 1024 && mib % 1024 === 0 ? `${mib / 1024} GB` : `${mib} MiB`);
const hex = (n: number) => `0x${n.toString(16).toUpperCase().padStart(2, "0")}`;
const f = (x: number | null | undefined, d = 3) => (x == null ? "—" : x.toFixed(d));
const errText = (e: unknown) => (e instanceof ApiError ? `${e.code}: ${e.message}` : String(e));

type Patch = (c: HardwareConfig) => HardwareConfig;

export function HardwareWorkspace({ integrated }: { integrated: IntegratedStream }) {
  const [reg, setReg] = useState<Registry | null>(null);
  const [status, setStatus] = useState<HardwareStatus | null>(null);
  const [draft, setDraft] = useState<HardwareConfig | null>(null);
  const [check, setCheck] = useState<Validation | null>(null);
  const [invalid, setInvalid] = useState<string | null>(null);
  const [msg, setMsg] = useState<{ kind: "ok" | "error"; text: string } | null>(null);
  const [ports, setPorts] = useState<string[]>([]);
  const [shutdownOk, setShutdownOk] = useState(false);
  const [selected, setSelected] = useState(0);

  const refresh = useCallback(async () => {
    try {
      const s = await api.hardware();
      setStatus(s);
      return s;
    } catch (e) {
      setMsg({ kind: "error", text: errText(e) });
      return null;
    }
  }, []);

  useEffect(() => {
    void (async () => {
      try {
        const [r, s] = await Promise.all([api.hardwareRegistry(), api.hardware()]);
        setReg(r);
        setStatus(s);
        setDraft(s.active);
      } catch (e) {
        setMsg({ kind: "error", text: errText(e) });
      }
    })();
  }, []);
  useEffect(() => {
    const t = setInterval(() => { void refresh(); }, 2000);
    return () => clearInterval(t);
  }, [refresh]);

  // validate every draft change (nothing becomes active here)
  useEffect(() => {
    if (!draft) return;
    const t = setTimeout(() => {
      api.validateHardware(draft).then((v) => { setCheck(v); setInvalid(null); })
        .catch((e) => { setCheck(null); setInvalid(errText(e)); });
    }, 150);
    return () => clearTimeout(t);
  }, [draft]);

  const edit = (fn: Patch) => setDraft((d) => (d ? fn(structuredClone(d)) : d));
  const spec = reg?.modules.find((m) => m.id === draft?.module);
  const activeId = status?.describe.config_id;
  const dirty = !!check && check.describe.config_id !== activeId;
  const describe: Describe | null = check?.describe ?? status?.describe ?? null;
  const pca: PcaSnapshot | null | undefined = integrated.message?.motors?.pca9685;
  const tr = status?.transport.status ?? null;

  const act = async (what: string, fn: () => Promise<unknown>) => {
    setMsg(null);
    try {
      await fn();
      setMsg({ kind: "ok", text: what });
    } catch (e) {
      setMsg({ kind: "error", text: `${what} failed — ${errText(e)}` });
    }
    await refresh();
  };

  const setModule = (m: ModuleId) => edit((c) => {
    const s = reg!.modules.find((x) => x.id === m)!;
    c.module = m;
    c.ram_mib = s.ram_options_mib.includes(c.ram_mib) || m === "custom" ? c.ram_mib : s.default_ram_mib;
    c.custom = m === "custom" ? (c.custom ?? { name: "Custom board", cores: 4, architecture: "aarch64", isa: "user-defined", notes: "" }) : null;
    return c;
  });

  const loadPorts = async () => {
    try {
      setPorts((await api.serialPorts()).ports.map((p) => p.device));
    } catch (e) {
      setMsg({ kind: "error", text: errText(e) });
    }
  };

  if (!draft || !reg) return <div className="panel" data-testid="hw-loading">Loading hardware configuration…</div>;
  const physical = draft.receiver_mode === "physical_esp32";
  const motors = draft.output !== "legacy_led";

  return (
    <div className="hw-ws" data-testid="hardware-workspace">
      <div className="toolbar">
        <h2>Hardware configuration</h2>
        <span className="pill neutral mono" data-testid="hw-active-id">active {status?.active.name} · {activeId}</span>
        {dirty && <span className="pill warn" data-testid="hw-dirty">draft differs from the active configuration</span>}
        {status?.busy && <span className="pill warn" data-testid="hw-busy">idle boundary not reached: {status.busy}</span>}
        <span className="spacer" />
        <select aria-label="hardware preset" value="" onChange={(e) => e.target.value && setDraft(structuredClone(reg.presets[e.target.value]))}>
          <option value="">Start from a preset…</option>
          {Object.entries(reg.presets).map(([k, p]) => <option key={k} value={k}>{p.name}</option>)}
        </select>
        <button type="button" onClick={() => status && setDraft(structuredClone(status.active))}>Revert to active</button>
        <button type="button" className="primary" data-testid="hw-activate" disabled={!check || !!invalid || !!status?.busy}
          onClick={() => act("Configuration activated", async () => { const s = await api.activateHardware(draft); setStatus(s); })}>
          Activate
        </button>
      </div>
      {msg && <div className={`banner ${msg.kind === "error" ? "error" : ""}`} role={msg.kind === "error" ? "alert" : undefined} data-testid="hw-msg">{msg.text}</div>}
      {invalid && <div className="banner error" role="alert" data-testid="hw-invalid">Invalid configuration (cannot be activated or saved): {invalid}</div>}

      <div className="hw-grid">
        {/* A. compute module */}
        <section className="panel" data-testid="hw-module">
          <h3>A · Compute module</h3>
          <label>Configuration name <input value={draft.name} onChange={(e) => edit((c) => { c.name = e.target.value; return c; })} /></label>
          <label>Module
            <select aria-label="module" value={draft.module} onChange={(e) => setModule(e.target.value as ModuleId)}>
              {reg.modules.map((m) => <option key={m.id} value={m.id}>{m.name}</option>)}
            </select>
          </label>
          {draft.module !== "custom" ? (
            <label>Installed RAM (nominal)
              <select aria-label="ram" value={draft.ram_mib} onChange={(e) => edit((c) => { c.ram_mib = Number(e.target.value); return c; })}>
                {spec?.ram_options_mib.map((r) => <option key={r} value={r}>{ram(r)}</option>)}
              </select>
            </label>
          ) : (
            <div className="kv-grid">
              <label>Board name <input aria-label="custom name" value={draft.custom?.name ?? ""} onChange={(e) => edit((c) => { c.custom!.name = e.target.value; return c; })} /></label>
              <label>Cores <input aria-label="custom cores" type="number" min={1} value={draft.custom?.cores ?? 1} onChange={(e) => edit((c) => { c.custom!.cores = Number(e.target.value); return c; })} /></label>
              <label>Architecture <input aria-label="custom architecture" value={draft.custom?.architecture ?? ""} onChange={(e) => edit((c) => { c.custom!.architecture = e.target.value; return c; })} /></label>
              <label>Nominal RAM (MiB) <input aria-label="custom ram" type="number" min={64} value={draft.ram_mib} onChange={(e) => edit((c) => { c.ram_mib = Number(e.target.value); return c; })} /></label>
            </div>
          )}
          {describe && (
            <table className="kv"><tbody>
              <tr><th>SoC / CPU</th><td>{describe.nominal.soc ?? "—"} · {describe.nominal.cpu ?? "—"}</td></tr>
              <tr><th>Architecture</th><td>{describe.nominal.isa}{describe.nominal.architecture ? ` (${describe.nominal.architecture})` : ""}</td></tr>
              <tr><th>Nominal cores</th><td>{describe.nominal.cores}{describe.nominal.clock_ghz ? ` @ ${describe.nominal.clock_ghz} GHz` : ""}</td></tr>
              <tr><th>Published RAM</th><td>{describe.nominal.ram_options_mib.length ? describe.nominal.ram_options_mib.map(ram).join(" / ") : "user-defined"}</td></tr>
            </tbody></table>
          )}
          {spec?.notes.map((n) => <p key={n} className="notice warn small">{n}</p>)}
          <p className="muted small">Specifications: <span className="mono">{spec?.source}</span> (checked {reg.verified_utc}). Nominal values only.</p>
        </section>

        {/* B. resources */}
        <section className="panel" data-testid="hw-resources">
          <h3>B · Resource allocation</h3>
          <div className="kv-grid">
            <label>App memory budget (MiB)
              <input aria-label="app memory" type="number" placeholder={`${Math.floor(draft.ram_mib * reg.default_app_memory_fraction)} (75 %)`}
                value={draft.resources.app_memory_mib ?? ""} onChange={(e) => edit((c) => { c.resources.app_memory_mib = e.target.value ? Number(e.target.value) : null; return c; })} />
            </label>
            <label>CPU quota
              <input aria-label="cpu quota" type="number" step={0.1} placeholder={String(describe?.nominal.cores ?? "")}
                value={draft.resources.cpu_quota ?? ""} onChange={(e) => edit((c) => { c.resources.cpu_quota = e.target.value ? Number(e.target.value) : null; return c; })} />
            </label>
            <label>CPU affinity (optional)
              <input aria-label="cpuset" placeholder="e.g. 0-3" value={draft.resources.cpuset ?? ""} onChange={(e) => edit((c) => { c.resources.cpuset = e.target.value || null; return c; })} />
            </label>
            <label>OpenCV threads
              <input aria-label="cv threads" type="number" min={1} placeholder="automatic" value={draft.resources.cv_threads ?? ""}
                onChange={(e) => edit((c) => { c.resources.cv_threads = e.target.value ? Number(e.target.value) : null; return c; })} />
            </label>
            <label>Swap
              <select aria-label="swap" value={draft.resources.swap} onChange={(e) => edit((c) => { c.resources.swap = e.target.value as "disabled" | "host_default"; return c; })}>
                <option value="disabled">disabled (verified in Docker runs)</option>
                <option value="host_default">host default</option>
              </select>
            </label>
          </div>
          {describe && (
            <table className="kv" data-testid="hw-requested-actual"><thead><tr><th /><th>Nominal</th><th>Requested</th><th>Actual (this process)</th></tr></thead><tbody>
              <tr><th>Memory</th><td>{ram(describe.nominal.ram_mib)}</td><td>{describe.requested.app_memory_mib} MiB budget · {describe.requested.reserved_mib} MiB reserved</td><td className="muted">{draft.compute_mode === "docker" ? "verified by the launcher record" : "not enforced"}</td></tr>
              <tr><th>CPU</th><td>{describe.nominal.cores} cores</td><td>{describe.requested.cpu_quota} CPU quota{describe.requested.cpuset ? ` · cpus ${describe.requested.cpuset}` : ""}</td><td className="muted">{draft.compute_mode === "docker" ? "verified by the launcher record" : "not enforced"}</td></tr>
              <tr><th>OpenCV threads</th><td>—</td><td>{describe.requested.cv_threads ?? "automatic"}</td><td data-testid="hw-threads-applied">{status?.applied.cv_threads_applied} applied (auto default {status?.applied.auto_default})</td></tr>
            </tbody></table>
          )}
          <p className="muted small">{describe?.requested.app_memory_basis}. {check?.enforcement ?? status?.enforcement}</p>
        </section>

        {/* C. execution */}
        <section className="panel wide" data-testid="hw-execution">
          <h3>C · Execution mode</h3>
          <div className="kv-grid">
            <label>Compute
              <select aria-label="compute mode" value={draft.compute_mode} onChange={(e) => edit((c) => { c.compute_mode = e.target.value as HardwareConfig["compute_mode"]; return c; })}>
                {reg.compute_modes.map((m) => <option key={m} value={m}>{COMPUTE[m]}</option>)}
              </select>
            </label>
            <label>Receiver
              <select aria-label="receiver mode" value={draft.receiver_mode} onChange={(e) => edit((c) => { c.receiver_mode = e.target.value as HardwareConfig["receiver_mode"]; return c; })}>
                {reg.receiver_modes.map((m) => <option key={m} value={m}>{RECEIVER[m]}</option>)}
              </select>
            </label>
          </div>
          <table className="patch-table" data-testid="hw-matrix"><thead><tr><th /><th>Compute</th><th>Receiver</th><th>Status</th><th>Path</th></tr></thead><tbody>
            {(check?.capabilities ?? status?.capabilities)?.combinations.map((c) => (
              <tr key={c.id} className={c.selected ? "selected" : undefined} data-testid={`hw-combo-${c.id}`}>
                <td className="mono">{c.id}{c.selected ? " ◀" : ""}</td><td>{COMPUTE[c.compute]}</td><td>{RECEIVER[c.receiver]}</td>
                <td className={STATUS_CLASS[c.status] ?? "muted"}>{STATUS_TEXT[c.status]}{c.notes.length ? <div className="small muted">{c.notes.join("; ")}</div> : null}</td>
                <td className="small">{c.path}</td>
              </tr>
            ))}
          </tbody></table>
        </section>

        {/* D. transport */}
        {physical && (
          <section className="panel" data-testid="hw-transport">
            <h3>D · Physical transport (V1 over serial)</h3>
            <div className="kv-grid">
              <label>Serial port
                <input aria-label="serial port" list="hw-ports" value={draft.serial.port ?? ""} placeholder="COM5 or /dev/ttyUSB0"
                  onChange={(e) => edit((c) => { c.serial.port = e.target.value || null; return c; })} />
                <datalist id="hw-ports">{ports.map((p) => <option key={p} value={p} />)}</datalist>
              </label>
              <button type="button" onClick={loadPorts}>List ports</button>
              <label>Baud
                <select aria-label="baud" value={draft.serial.baud} onChange={(e) => edit((c) => { c.serial.baud = Number(e.target.value); return c; })}>
                  {reg.supported_bauds.map((b) => <option key={b} value={b}>{b}{b === reg.approved_baud ? " (approved V1)" : ""}</option>)}
                </select>
              </label>
              <label>Receiver firmware
                <select aria-label="firmware" value={draft.receiver_firmware} onChange={(e) => edit((c) => { c.receiver_firmware = e.target.value as HardwareConfig["receiver_firmware"]; return c; })}>
                  {Object.entries(reg.firmware).map(([k, fw]) => <option key={k} value={k}>{fw.label}</option>)}
                </select>
              </label>
            </div>
            <p className="notice warn small">{reg.firmware[draft.receiver_firmware].note}</p>
            <div className="actions">
              <button type="button" data-testid="hw-connect" disabled={dirty || tr?.state === "connected" || tr?.state === "armed"} title={dirty ? "activate the configuration first" : undefined}
                onClick={() => act("Connected (nothing is sent until armed)", () => api.transport("connect"))}>Connect</button>
              {motors && <label className="small"><input type="checkbox" checked={shutdownOk} onChange={(e) => setShutdownOk(e.target.checked)} /> I have independently verified the output shutdown path</label>}
              <button type="button" data-testid="hw-arm" disabled={tr?.state !== "connected" || (motors && !shutdownOk)}
                onClick={() => act("Armed: actuator packets are being written", () => api.transport("arm", { output_shutdown_verified: shutdownOk }))}>Arm</button>
              <button type="button" disabled={tr?.state !== "armed"} onClick={() => act("Disarmed", () => api.transport("disarm"))}>Disarm</button>
              <button type="button" disabled={!tr || tr.state === "disconnected"} onClick={() => act("Disconnected", () => api.transport("disconnect"))}>Disconnect</button>
            </div>
            <table className="kv" data-testid="hw-transport-status"><tbody>
              <tr><th>State</th><td data-testid="hw-transport-state">{tr ? tr.state : status?.transport.error ? "connection failed" : "not connected"}</td></tr>
              <tr><th>Endpoint</th><td className="mono">{tr ? `${tr.sink.endpoint} (${tr.sink.physical ? "physical device" : "test endpoint"})` : draft.serial.port ?? "—"}</td></tr>
              <tr><th>Bytes written by sender</th><td>{tr?.counts.bytes_written ?? 0} ({tr?.counts.written_packets ?? 0} packets)</td></tr>
              <tr><th>Refused / dropped</th><td>not armed {tr?.counts.refused_not_armed ?? 0} · incompatible {tr?.counts.refused_incompatible ?? 0} · queue full {tr?.counts.dropped_queue_full ?? 0}</td></tr>
              <tr><th>Errors</th><td className={tr?.error || status?.transport.error ? "res-rejected" : undefined}>{tr?.counts.write_errors ?? 0} errors · {tr?.counts.write_timeouts ?? 0} timeouts {tr?.error ?? status?.transport.error ?? ""}</td></tr>
              <tr><th>Receiver confirmation</th><td className="muted">none available (V1 has no acknowledgment)</td></tr>
            </tbody></table>
            {status?.transport.warnings.map((w) => <p key={w} className="notice warn small">{w}</p>)}
          </section>
        )}

        {/* E. output */}
        <section className="panel" data-testid="hw-output">
          <h3>E · Output hardware</h3>
          <label>Output profile
            <select aria-label="output profile" value={draft.output} onChange={(e) => edit((c) => { c.output = e.target.value as OutputProfile; return c; })}>
              {reg.outputs.map((o) => <option key={o} value={o}>{OUTPUT[o]}</option>)}
            </select>
          </label>
          <p className="muted small">Classification profile: <b>{reg.tactile_profile[draft.output]}</b>. Packets are never truncated, transposed or resized.</p>
          {draft.output === "dual_pca9685" && (
            <>
              <div className="kv-grid">
                <label>Controller A address <input aria-label="address a" value={hex(draft.pca9685.address_a)} onChange={(e) => { const v = parseInt(e.target.value, 16); if (!Number.isNaN(v)) edit((c) => { c.pca9685.address_a = v; return c; }); }} /></label>
                <label>Controller B address <input aria-label="address b" value={hex(draft.pca9685.address_b)} onChange={(e) => { const v = parseInt(e.target.value, 16); if (!Number.isNaN(v)) edit((c) => { c.pca9685.address_b = v; return c; }); }} /></label>
                <label>Requested carrier (Hz) <input aria-label="carrier" type="number" value={draft.pca9685.carrier_hz} onChange={(e) => edit((c) => { c.pca9685.carrier_hz = Number(e.target.value); return c; })} /></label>
                <label>I²C bus (Hz)
                  <select aria-label="i2c speed" value={draft.pca9685.i2c_hz} onChange={(e) => edit((c) => { c.pca9685.i2c_hz = Number(e.target.value); return c; })}>
                    {[100000, 400000, 1000000].map((h) => <option key={h} value={h}>{h / 1000} kHz</option>)}
                  </select>
                </label>
                <label>On write failure
                  <select aria-label="failure policy" value={draft.pca9685.failure_policy} onChange={(e) => edit((c) => { c.pca9685.failure_policy = e.target.value as "hold" | "disable_outputs"; return c; })}>
                    <option value="hold">hold last output (chip behaviour)</option>
                    <option value="disable_outputs">disable outputs (explicit controller policy)</option>
                  </select>
                </label>
              </div>
              <table className="kv" data-testid="hw-carrier"><tbody>
                <tr><th>Requested carrier</th><td>{f(describe?.pca9685?.requested_carrier_hz ?? draft.pca9685.carrier_hz, 1)} Hz</td></tr>
                <tr><th>Effective carrier (modeled)</th><td data-testid="hw-effective-carrier">{f(describe?.pca9685?.effective_carrier_hz, 2)} Hz (prescale {describe?.pca9685?.prescale ?? "—"}, oscillator {(draft.pca9685.oscillator_hz / 1e6).toFixed(1)} MHz nominal)</td></tr>
              </tbody></table>
              <Controllers pca={pca} onAct={act} />
            </>
          )}
          <p className="muted small">Carrier PWM is not the tactile pattern. Effective duty is not vibration intensity; motor responses are uncalibrated models. Electrical values (current, supply) are unavailable.</p>
        </section>

        {/* F. mapping inspector */}
        <section className="panel" data-testid="hw-inspector">
          <h3>F · Mapping inspector</h3>
          <Inspector output={draft.output} pca={pca} motors={integrated.message?.motors?.channels ?? null}
            selected={selected} onSelect={setSelected} live={!!integrated.message?.motors && integrated.message?.state === "running"} />
        </section>

        {/* G. save / load */}
        <section className="panel wide" data-testid="hw-saved">
          <h3>G · Saved configurations</h3>
          <div className="actions">
            <button type="button" data-testid="hw-save" disabled={!check || !!invalid}
              onClick={() => act(`Saved "${draft.name}"`, () => api.saveHardware(draft))}>Save draft</button>
          </div>
          <table className="patch-table"><tbody>
            {status?.saved.map((s) => (
              <tr key={s.file} data-testid={`hw-saved-${s.file}`}>
                <td>{s.name ?? s.file}</td><td className="small muted">{s.valid ? `${s.module} · ${ram(s.ram_mib ?? 0)} · ${s.config_id}` : `invalid: ${s.error}`}</td>
                <td><button type="button" disabled={!s.valid} onClick={() => act(`Loaded "${s.file}" into the draft (not active)`, async () => setDraft(await api.loadHardware(s.file)))}>Load</button></td>
                <td><button type="button" onClick={() => act(`Deleted "${s.file}"`, () => api.deleteHardware(s.file))}>Delete</button></td>
              </tr>
            ))}
            {!status?.saved.length && <tr><td className="muted">No saved configurations.</td></tr>}
          </tbody></table>
          <h4 className="small">Host-side commands (never run by this application)</h4>
          <pre className="mono small trace wrap" data-testid="hw-launcher">{Object.entries(check?.launcher ?? status?.launcher ?? {}).filter(([k]) => k !== "note").map(([k, v]) => `# ${k}\n${v}`).join("\n")}</pre>
        </section>
      </div>
    </div>
  );
}

function Controllers({ pca, onAct }: { pca: PcaSnapshot | null | undefined; onAct: (w: string, fn: () => Promise<unknown>) => Promise<void> }) {
  if (!pca) return <p className="muted small" data-testid="hw-pca-idle">Controller status appears while an integrated session runs with this output (Integrated pipeline → Start).</p>;
  return (
    <div data-testid="hw-controllers">
      <table className="patch-table"><thead><tr><th>Ctl</th><th>Addr</th><th>Present</th><th>Status</th><th>Output enable</th><th>Carrier</th></tr></thead><tbody>
        {pca.controllers.map((c, i) => (
          <tr key={c.name} data-testid={`hw-ctl-${c.name}`}>
            <td>{c.name}</td><td className="mono">{c.address}</td><td>{c.present ? "yes" : "NO"}</td>
            <td className={c.status === "ready" ? "res-accepted" : "res-rejected"}>{c.status}{c.error ? ` — ${c.error}` : ""}</td>
            <td>{c.output_enabled ? "enabled" : "DISABLED"}</td><td>{c.effective_carrier_hz} Hz</td>
            <td><button type="button" onClick={() => onAct(`Controller ${c.name} ${c.present ? "removed" : "restored"} (modeled)`, () => api.pcaControl({ action: "present", controller: i, value: !c.present }))}>{c.present ? "Make unavailable" : "Make available"}</button></td>
          </tr>
        ))}
      </tbody></table>
      <div className="actions">
        <button type="button" onClick={() => onAct("Outputs disabled (OE, modeled)", () => api.pcaControl({ action: "output_enable", value: false }))}>Disable outputs</button>
        <button type="button" onClick={() => onAct("Outputs enabled (OE, modeled)", () => api.pcaControl({ action: "output_enable", value: true }))}>Enable outputs</button>
        <button type="button" onClick={() => onAct("Next I²C transaction will fail (modeled)", () => api.pcaControl({ action: "fail_next", count: 1 }))}>Fail next write</button>
        <button type="button" onClick={() => onAct("Controllers reinitialised (modeled)", () => api.pcaControl({ action: "recover" }))}>Recover</button>
      </div>
      <p className="muted small">I²C (modeled, {pca.i2c.hz / 1000} kHz): {pca.i2c.transactions} transactions · {pca.i2c.nack} NACK · {pca.i2c.failed_writes} failed writes · bus busy {(pca.i2c.busy_us / 1000).toFixed(1)} ms (virtual time, not measured).</p>
    </div>
  );
}

function Inspector({ output, pca, motors, selected, onSelect, live }: {
  output: OutputProfile; pca: PcaSnapshot | null | undefined; motors: { duty: number; speed_norm: number; off: boolean }[] | null;
  selected: number; onSelect: (p: number) => void; live: boolean;
}) {
  const legacy = output === "legacy_led";
  const rows = legacy ? 4 : 6;
  const cols = 4;
  const n = rows * cols;
  const p = Math.min(selected, n - 1);
  const r = Math.floor(p / cols);
  const c = p % cols;
  const ch: PcaChannel | undefined = pca?.channels[p];
  const mot = motors?.[p];
  const cells = useMemo(() => Array.from({ length: n }, (_, i) => i), [n]);
  return (
    <div className="side-by-side">
      <div className="hw-patches" style={{ gridTemplateColumns: `repeat(${cols}, 2.6rem)` }} role="grid" aria-label="patch grid">
        {cells.map((i) => {
          const v = pca?.channels[i]?.effective_duty ?? motors?.[i]?.speed_norm ?? null;
          return (
            <button key={i} type="button" data-testid={`hw-patch-${i}`} className={i === p ? "hw-patch sel" : "hw-patch"}
              style={{ background: v == null ? undefined : `hsl(${210 - 190 * v} 70% ${18 + 32 * v}%)` }} onClick={() => onSelect(i)}>
              {i}
            </button>
          );
        })}
      </div>
      <table className="kv" data-testid="hw-patch-detail"><tbody>
        <tr><th>Row / column</th><td>{r} / {c}</td></tr>
        <tr><th>Patch index</th><td>{p} (= 4·{r} + {c})</td></tr>
        {legacy ? (
          <tr><th>Legacy LED</th><td>wire index {p} → LED (row {p % 4}, col {Math.floor(p / 4)}) via p = r + 4·c in the sketch (transpose); unchanged</td></tr>
        ) : output === "dual_pca9685" ? (
          <>
            <tr><th>Controller</th><td data-testid="hw-patch-controller">{p < 16 ? "A" : "B"} · {ch?.address ?? (p < 16 ? "addr A" : "addr B")} · channel {p % 16}</td></tr>
            <tr><th>Requested duty</th><td>{f(ch?.requested_duty)}</td></tr>
            <tr><th>Effective duty</th><td>{ch ? (ch.effective_duty == null ? "undefined (high impedance)" : f(ch.effective_duty, 4)) : "—"}{ch ? ` (ON ${ch.on} / OFF ${ch.off}${ch.full_on ? ", full on" : ""}${ch.full_off ? ", full off" : ""})` : ""}</td></tr>
            <tr><th>Write applied</th><td className={ch && !ch.applied ? "res-rejected" : undefined}>{ch ? (ch.applied ? "yes" : "NO — last write failed; previous output held") : "—"}</td></tr>
            <tr><th>Motor response (model)</th><td>{ch ? `${f(ch.speed_norm)} of max · ${ch.omega_rpm} rpm` : "—"}</td></tr>
          </>
        ) : (
          <>
            <tr><th>Channel</th><td>motor {p} (identity map, direct ERM)</td></tr>
            <tr><th>Commanded duty</th><td>{mot ? (mot.off ? "explicit off" : f(mot.duty)) : "—"}</td></tr>
            <tr><th>Motor response (model)</th><td>{mot ? `${f(mot.speed_norm)} of max` : "—"}</td></tr>
          </>
        )}
        <tr><th>Hardware-model status</th><td className="muted">{live ? "live modeled values from the integrated session" : "no running integrated session (mapping only)"}</td></tr>
      </tbody></table>
    </div>
  );
}
