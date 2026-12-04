import { expect, test, type Page } from "@playwright/test";

/** Phase 4B: integrated vision -> classification -> V1 -> receiver -> tactile workspace against the REAL backend. */
async function api(page: Page, method: string, path: string, body?: unknown) {
  return page.evaluate(async ([m, p, b]) => {
    const tok = (await (await fetch("/api/session-token")).json()).token;
    const r = await fetch(p as string, { method: m as string, headers: { "Content-Type": "application/json", "X-MEDT-Token": tok }, body: b ? JSON.stringify(b) : undefined });
    return { status: r.status, json: await r.json() };
  }, [method, path, body] as const);
}

const CLEAN_UART = { delivery_delay_us: 0, drop_probability: 0, corrupt_probability: 0, truncate_probability: 0 };

async function setup(page: Page, scene: string, cfg: Record<string, unknown>) {
  await api(page, "POST", "/api/integrated/stop");
  await api(page, "POST", "/api/control/stop");
  await api(page, "POST", "/api/comms/stop");
  await api(page, "PATCH", "/api/config", { source: { kind: "synthetic", synthetic: { scene } } });
  const r = await api(page, "PATCH", "/api/integrated/config", { profile: "experimental24", strategy: "combined_table",
    experimental_mapping: null, legacy_mapping: null, uart: CLEAN_UART, ...cfg });
  expect(r.status).toBe(200);
  await page.getByTestId("nav-integrated").click();
  await expect(page.getByTestId("integrated-workspace")).toBeVisible();
}

test.beforeEach(async ({ page }) => { await page.goto("/"); });
test.afterEach(async ({ page }) => { await api(page, "POST", "/api/integrated/stop"); });

test("experimental 6x4: vision, classification, receiver-applied motors, patch inspector, ownership", async ({ page }) => {
  await setup(page, "global_translation", {});
  await page.getByTestId("int-start").click();
  await expect(page.getByTestId("int-state")).toHaveText("running");
  await expect(page.getByTestId("int-class-grid").getByRole("button")).toHaveCount(24);
  await expect(page.getByTestId("int-motor-grid").getByRole("button")).toHaveCount(24);
  await expect(page.getByTestId("int-last-app")).toContainText("last applied: packet");
  await expect(page.getByTestId("int-authority")).toHaveText("receiver-authorized");
  await expect(page.getByTestId("int-vision")).toContainText(/frame #\d+ · 6x4/);
  await expect(page.getByTestId("int-packets").locator("tbody tr").first()).toHaveAttribute("data-result", "accepted");
  // patch inspector follows the selection; applied value comes from a receiver application
  await page.getByTestId("int-class-grid").locator('[data-patch="13"]').click();
  await expect(page.getByTestId("int-patch-inspector")).toHaveAttribute("data-patch", "13");
  await expect(page.getByTestId("pi-received")).toContainText("ms (virtual)");
  await expect(page.getByTestId("pi-motor-resp")).toContainText("modeled, not measured");
  await expect(page.getByTestId("int-trace")).toBeVisible();
  // standalone controllers are refused while the integrated session owns the engines
  const busy = await api(page, "POST", "/api/comms/start");
  expect(busy.status).toBe(409);
  expect(busy.json.error).toBe("integrated_session_active");
  await page.getByTestId("int-stop").click();
  await expect(page.getByTestId("int-state")).toHaveText("idle"); // coordinator state; the stopped session stays as history
  await expect(page.getByTestId("int-motor-grid")).toHaveCount(0);
  await expect(page.getByTestId("int-historical")).toBeVisible();
});

test("explicit off is a received command, shown as OFF", async ({ page }) => {
  await setup(page, "uniform", {});
  await page.getByTestId("int-start").click();
  await expect(page.getByTestId("int-last-app")).toBeVisible();
  const offs = page.getByTestId("int-motor-grid").locator('[data-off="1"]');
  await expect(offs).toHaveCount(24);
  await expect(page.getByTestId("int-motor-grid").getByRole("button").first()).toContainText("OFF");
});

test("dropped packets never drive the motors", async ({ page }) => {
  await setup(page, "global_translation", { uart: { ...CLEAN_UART, drop_probability: 1 } });
  await page.getByTestId("int-start").click();
  await expect(page.getByTestId("int-packets").locator('tr[data-result="dropped"]').first()).toBeVisible();
  await expect(page.getByTestId("int-apps")).toContainText("0 applied");
  await expect(page.getByTestId("int-last-app")).toHaveCount(0);
  await expect(page.getByTestId("int-motor-grid").locator('[data-off="1"]')).toHaveCount(24);
});

test("pinned settings are locked while running and the profile changes via restart", async ({ page }) => {
  await setup(page, "global_translation", {});
  await page.getByTestId("int-start").click();
  await expect(page.getByTestId("int-state")).toHaveText("running");
  await expect(page.getByLabel("Integrated profile")).toBeDisabled();
  const r = await api(page, "PATCH", "/api/integrated/config", { strategy: "edge_only" });
  expect(r.status).toBe(409);
  const sid = await page.getByTestId("int-session").getAttribute("data-session");
  await page.getByTestId("int-restart").click();
  await expect(page.getByTestId("int-session")).not.toHaveAttribute("data-session", sid!);
  await expect(page.getByTestId("int-state")).toHaveText("running");
});

test("native legacy 4x4: firmware-observed LED output in canonical layout", async ({ page }) => {
  const native = (await api(page, "GET", "/api/integrated/status")).json.native;
  test.skip(!native.available, `native firmware host unavailable: ${native.reason}`);
  await setup(page, "global_translation", { profile: "legacy16" });
  await page.getByTestId("int-start").click();
  await expect(page.getByTestId("int-state")).toHaveText("running");
  await expect(page.getByTestId("int-class-grid").getByRole("button")).toHaveCount(16);
  await expect(page.getByTestId("int-led-grid").locator(".led")).toHaveCount(16);
  await expect(page.getByTestId("int-motor-grid")).toHaveCount(0);
  await expect(page.getByTestId("int-authority")).toHaveText("current");
  await expect(page.getByTestId("int-labels")).toContainText("Legacy state 0 is NOT off");
});
