/** Phase 6A: hardware configuration workspace. Fixtures are real backend responses (src/fixtures/hardware.json). */
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { resetToken } from "./api/client";
import fx from "./fixtures/hardware.json";
import type { PcaSnapshot } from "./contracts/hardware";
import type { IntegratedStream } from "./hooks/useIntegratedStream";
import { HardwareWorkspace } from "./workspaces/HardwareWorkspace";

let calls: { url: string; method: string; body: unknown }[];
let status: Record<string, unknown>;
const idle: IntegratedStream = { connection: "open", synced: true, message: null };

beforeEach(() => {
  resetToken();
  calls = [];
  status = structuredClone(fx.status) as Record<string, unknown>;
  vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
    const method = init?.method ?? "GET";
    const body = init?.body ? JSON.parse(String(init.body)) : undefined;
    calls.push({ url, method, body });
    const json = (b: unknown, s = 200) => ({ ok: s < 400, status: s, statusText: "", json: async () => b });
    if (url === "/api/session-token") return json({ token: "t".repeat(32) });
    if (url === "/api/hardware/registry") return json(fx.registry);
    if (url === "/api/hardware" && method === "GET") return json(status);
    if (url === "/api/hardware/validate") {
      if (body.ram_mib === 1000) return json(fx.invalid, 422);
      return json(body.receiver_mode === "physical_esp32" ? fx.validation_physical
        : body.module === "cm4" ? fx.validation_cm4_pca : { ...fx.validation_cm4_pca, describe: fx.status.describe,
          capabilities: fx.status.capabilities, config: body });
    }
    if (url === "/api/hardware/active") return json({ ...status, active: body });
    if (url === "/api/hardware/transport/connect") return json({ error: "transport_failed", detail: "cannot open COM250" }, 409);
    return json({ error: "not_found" }, 404);
  }));
});
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

const select = (label: string, value: string) => fireEvent.change(screen.getByLabelText(label), { target: { value } });

describe("Hardware configuration workspace", () => {
  it("shows the active configuration, nominal vs requested vs applied, and the honest capability matrix", async () => {
    render(<HardwareWorkspace integrated={idle} />);
    await screen.findByTestId("hardware-workspace");
    expect(screen.getByTestId("hw-active-id").textContent).toContain(fx.status.describe.config_id);
    const res = screen.getByTestId("hw-requested-actual");
    expect(res.textContent).toMatch(/not enforced/);
    expect(screen.getByTestId("hw-threads-applied").textContent).toContain("applied");
    await waitFor(() => expect(screen.getByTestId("hw-combo-A").textContent).toContain("available"));
    expect(screen.getByTestId("hw-combo-F").textContent).toContain("requires hardware");
    expect(screen.queryByTestId("hw-transport")).toBeNull(); // virtual receiver: no physical transport controls
  });

  it("module change keeps a published RAM variant and shows requested vs effective PCA carrier", async () => {
    render(<HardwareWorkspace integrated={idle} />);
    await screen.findByTestId("hardware-workspace");
    select("module", "cm4");
    const ram = screen.getByLabelText("ram") as HTMLSelectElement;
    expect(Array.from(ram.options).map((o) => o.textContent)).toEqual(["1 GB", "2 GB", "4 GB", "8 GB"]);
    select("module", "cm5");
    expect(Array.from((screen.getByLabelText("ram") as HTMLSelectElement).options).map((o) => o.textContent))
      .not.toContain("1 GB"); // no 1 GB CM5 is assumed
    select("module", "cm4");
    select("output profile", "dual_pca9685");
    await waitFor(() => expect(screen.getByTestId("hw-effective-carrier").textContent).toContain("1017.25"));
    expect(screen.getByTestId("hw-carrier").textContent).toContain("1000.0 Hz");
    expect(screen.getByTestId("hw-pca-idle")).toBeTruthy(); // no session: status not invented
    expect(screen.getByTestId("hw-dirty")).toBeTruthy();
  });

  it("invalid drafts are reported with the backend's reason and cannot be activated or saved", async () => {
    render(<HardwareWorkspace integrated={idle} />);
    await screen.findByTestId("hardware-workspace");
    select("module", "custom");
    fireEvent.change(screen.getByLabelText("custom ram"), { target: { value: "1000" } }); // fixture: backend 422
    await waitFor(() => expect(screen.getByTestId("hw-invalid").textContent).toContain("not offered with 1000 MiB"));
    expect((screen.getByTestId("hw-activate") as HTMLButtonElement).disabled).toBe(true);
    expect((screen.getByTestId("hw-save") as HTMLButtonElement).disabled).toBe(true);
    select("module", "cm4"); // switching back snaps to a published variant
    expect((screen.getByLabelText("ram") as HTMLSelectElement).value).toBe("1024");
    await waitFor(() => expect(screen.queryByTestId("hw-invalid")).toBeNull());
  });

  it("physical receiver: transport needs activation, connect failures are shown, arm needs the shutdown acknowledgement", async () => {
    status = { ...status, active: fx.validation_physical.config, describe: fx.validation_physical.describe };
    render(<HardwareWorkspace integrated={idle} />);
    await screen.findByTestId("hw-transport");
    expect(screen.getByTestId("hw-transport-state").textContent).toBe("not connected");
    expect((screen.getByTestId("hw-arm") as HTMLButtonElement).disabled).toBe(true);
    expect(screen.getByTestId("hw-transport-status").textContent).toContain("no acknowledgment");
    await waitFor(() => expect((screen.getByTestId("hw-connect") as HTMLButtonElement).disabled).toBe(false));
    fireEvent.click(screen.getByTestId("hw-connect"));
    await waitFor(() => expect(screen.getByTestId("hw-msg").textContent).toContain("cannot open COM250"));
    expect(calls.some((c) => c.url === "/api/hardware/transport/arm")).toBe(false);
  });

  it("mapping inspector: patch -> controller/address/channel and live modeled values when a session runs", async () => {
    const ch = (p: number) => ({ patch: p, controller: p < 16 ? "A" : "B", address: p < 16 ? "0x40" : "0x41", channel: p % 16,
      requested_duty: 0.3, applied: p !== 20, effective_duty: 1229 / 4096, on: 0, off: 1229, full_on: false, full_off: false,
      speed_norm: 0.25, omega_rpm: 2000 });
    const pca = { controllers: [], channels: Array.from({ length: 24 }, (_, p) => ch(p)), i2c: { hz: 400000 } } as unknown as PcaSnapshot;
    const live = { ...idle, message: { state: "running", motors: { channels: [], output: "dual_pca9685", pca9685: pca } } } as unknown as IntegratedStream;
    status = { ...status, active: fx.validation_cm4_pca.config, describe: fx.validation_cm4_pca.describe };
    render(<HardwareWorkspace integrated={live} />);
    await screen.findByTestId("hw-inspector");
    fireEvent.click(screen.getByTestId("hw-patch-20"));
    const d = screen.getByTestId("hw-patch-detail");
    expect(within(d).getByTestId("hw-patch-controller").textContent).toBe("B · 0x41 · channel 4");
    expect(d.textContent).toContain("5 / 0");
    expect(d.textContent).toContain("NO — last write failed");
    fireEvent.click(screen.getByTestId("hw-patch-5"));
    expect(d.textContent).toContain("0.3000");
    expect(d.textContent).toContain("live modeled values");
  });

  it("activation sends the draft once and never the launcher", async () => {
    render(<HardwareWorkspace integrated={idle} />);
    await screen.findByTestId("hardware-workspace");
    select("module", "cm4");
    await waitFor(() => expect((screen.getByTestId("hw-activate") as HTMLButtonElement).disabled).toBe(false));
    fireEvent.click(screen.getByTestId("hw-activate"));
    await waitFor(() => expect(calls.filter((c) => c.url === "/api/hardware/active")).toHaveLength(1));
    expect(calls.find((c) => c.url === "/api/hardware/active")!.method).toBe("PUT");
    expect(screen.getByTestId("hw-launcher").textContent).toContain("medt_container.py");
    expect(calls.some((c) => /docker|shell|exec/.test(c.url))).toBe(false);
  });
});
