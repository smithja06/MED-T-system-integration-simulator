import type { FeatureFrame, PatchFeature } from "../contracts/generated";

const fmt = (v: number | null | undefined, d = 3) => (v == null ? "unavailable" : v.toFixed(d));

function Row({ k, v, mono = true }: { k: string; v: React.ReactNode; mono?: boolean }) {
  return (
    <div className="kv">
      <span className="k">{k}</span>
      <span className={mono ? "v mono" : "v"}>{v}</span>
    </div>
  );
}

function Validity({ ok, label }: { ok: boolean; label: string }) {
  return <span className={ok ? "flag ok" : "flag off"}>{label}{ok ? "" : " ✕"}</span>;
}

export function PatchInspector({ f, frameKey, selected, onSelect }: { f: FeatureFrame | null; frameKey: string | null; selected: number | null; onSelect: (id: number) => void }) {
  if (!f) return <section className="panel" data-testid="patch-inspector" data-frame-key=""><h2>Patch inspector</h2><p className="muted">No frame. Start the engine to inspect patches.</p></section>;
  const p: PatchFeature | undefined = f.patches.find((q) => q.patch_id === selected) ?? undefined;
  return (
    <section className="panel" data-testid="patch-inspector" data-frame-key={frameKey ?? ""}>
      <h2>Patch inspector <span className="muted small">frame #{f.frame_id} · rev {f.config_revision}</span></h2>
      {p ? (
        <div className="kv-grid">
          <Row k="Patch id" v={<span data-testid="inspector-patch-id">{p.patch_id}</span>} />
          <Row k="Row, col" v={`${p.row}, ${p.col}`} />
          <Row k="Pixel bounds (canonical)" v={<span data-testid="inspector-bounds">{`x [${p.bounds.x0}, ${p.bounds.x1})  y [${p.bounds.y0}, ${p.bounds.y1})`}</span>} />
          <Row k="Valid pixels" v={p.valid_pixels} />
          <Row k="Edge density" v={<span data-testid="inspector-edge">{fmt(p.edge_density, 4)}</span>} />
          <Row k="Motion raw (px/frame pair)" v={<span data-testid="inspector-motion">{fmt(p.motion_raw_px, 3)}</span>} />
          <Row k={`Motion raw (px/s, ${f.time_basis})`} v={fmt(p.motion_raw_px_per_s, 1)} />
          <Row k="Mean dx, dy (px)" v={p.mean_dx_px == null ? "unavailable" : `${p.mean_dx_px.toFixed(2)}, ${(p.mean_dy_px ?? 0).toFixed(2)}`} />
          <Row k="Motion compensated (px)" v={fmt(p.motion_comp_px, 3)} />
          <Row k="Validity" mono={false} v={<><Validity ok={p.edge_valid} label="edge" /> <Validity ok={p.motion_valid} label="motion" /> <Validity ok={p.motion_comp_valid} label="comp" /></>} />
        </div>
      ) : (
        <p className="muted">Click a patch in any view or in the table below.</p>
      )}
      <table className="patch-table" data-testid="patch-table">
        <thead>
          <tr><th>id</th><th>r,c</th><th>edge</th><th>motion</th><th>comp</th></tr>
        </thead>
        <tbody>
          {f.patches.map((q) => (
            <tr key={q.patch_id} className={q.patch_id === selected ? "sel" : ""} onClick={() => onSelect(q.patch_id)}>
              <td>{q.patch_id}</td>
              <td>{q.row},{q.col}</td>
              <td>{q.edge_density == null ? "—" : q.edge_density.toFixed(3)}</td>
              <td>{q.motion_raw_px == null ? "—" : q.motion_raw_px.toFixed(2)}</td>
              <td>{q.motion_comp_px == null ? "—" : q.motion_comp_px.toFixed(2)}</td>
            </tr>
          ))}
        </tbody>
      </table>
      <p className="muted small">— = unavailable (not computed), never zero. Motion is image displacement, not depth or distance.</p>
    </section>
  );
}
