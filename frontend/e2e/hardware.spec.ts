/**
 * Phase 6A: the Hardware configuration workspace in Chromium against the REAL backend. A CM4 2 GB / dual-PCA9685
 * configuration is activated at an idle boundary, an integrated session drives the modeled controllers, faults are
 * injected through the real token-protected routes, and the physical transport stays unarmed. No serial device is
 * opened. Screenshots go to test-results/ (gitignored).
 */
import { expect, test, type Page } from "@playwright/test";

const ws = (page: Page) => page.getByTestId("hardware-workspace");
const shot = (page: Page, name: string) => page.screenshot({ path: `test-results/hardware-${name}.png`, fullPage: true });

async function call(page: Page, method: string, url: string, body?: unknown) {
  return page.evaluate(async ({ method, url, body }) => {
    const { token } = await (await fetch("/api/session-token")).json();
    const r = await fetch(url, { method, body: body === undefined ? undefined : JSON.stringify(body),
      headers: { "Content-Type": "application/json", "X-MEDT-Token": token } });
    return { status: r.status, json: await r.json() };
  }, { method, url, body });
}

test.afterEach(async ({ page }) => {
  await call(page, "POST", "/api/integrated/stop");
  expect((await call(page, "PUT", "/api/hardware/active", {})).status).toBe(200); // back to the default configuration
});

test("configure a CM4 2 GB dual-PCA9685 target, drive it from the integrated pipeline and inspect the mapping", async ({ page }) => {
  await page.goto("/");
  await page.getByTestId("nav-hardware").click();
  await expect(page.getByTestId("hardware-workspace")).toBeVisible();
  await ws(page).getByLabel("hardware preset").selectOption("cm4_2gb");
  await ws(page).getByLabel("output profile").selectOption("dual_pca9685");
  await ws(page).getByLabel("cv threads").fill("1");
  await expect(page.getByTestId("hw-effective-carrier")).toContainText("1017.25");
  await expect(page.getByTestId("hw-dirty")).toBeVisible();
  await page.getByTestId("hw-activate").click();
  await expect(page.getByTestId("hw-msg")).toContainText("activated");
  await expect(page.getByTestId("hw-threads-applied")).toContainText("1 applied");
  await expect(page.getByTestId("hw-combo-A")).toContainText("available");
  await shot(page, "1-configured");

  // the integrated pipeline now drives the modeled PCA9685 stage
  expect((await call(page, "POST", "/api/integrated/start")).status).toBe(200);
  await expect(page.getByTestId("hw-controllers")).toBeVisible({ timeout: 15_000 });
  await expect(page.getByTestId("hw-ctl-A")).toContainText("ready");
  await expect(page.getByTestId("hw-ctl-B")).toContainText("0x41");
  // busy: the active configuration cannot change underneath the session
  await expect(page.getByTestId("hw-busy")).toBeVisible();
  await page.getByTestId("hw-patch-17").click();
  await expect(page.getByTestId("hw-patch-controller")).toHaveText("B · 0x41 · channel 1");
  await expect(page.getByTestId("hw-patch-detail")).toContainText("live modeled values");
  await shot(page, "2-live-inspector");

  // fault: controller B unavailable -> its channels' writes fail and are never shown as applied
  await page.getByTestId("hw-ctl-B").getByRole("button", { name: "Make unavailable" }).click();
  await expect(page.getByTestId("hw-ctl-B")).toContainText(/write_failed|NO/, { timeout: 10_000 });
  await shot(page, "3-controller-b-missing");
  await page.getByTestId("hw-ctl-B").getByRole("button", { name: "Make available" }).click();
  await page.getByRole("button", { name: "Recover" }).click();
  await expect(page.getByTestId("hw-ctl-B")).toContainText("ready");
  await page.getByRole("button", { name: "Disable outputs" }).click();
  await expect(page.getByTestId("hw-ctl-A")).toContainText("DISABLED");
  await page.getByRole("button", { name: "Enable outputs" }).click();
  await expect(page.getByTestId("hw-ctl-A")).toContainText("enabled");
  expect((await call(page, "POST", "/api/integrated/stop")).status).toBe(200);
});

test("physical receiver selection shows the transport but never connects or arms by itself", async ({ page }) => {
  await page.goto("/");
  await page.getByTestId("nav-hardware").click();
  await ws(page).getByLabel("receiver mode").selectOption("physical_esp32");
  await ws(page).getByLabel("output profile").selectOption("legacy_led");
  await expect(page.getByTestId("hw-transport")).toBeVisible();
  await expect(page.getByTestId("hw-combo-C")).toContainText("requires configuration");
  await expect(page.getByTestId("hw-transport-state")).toHaveText("not connected");
  await expect(page.getByTestId("hw-arm")).toBeDisabled();
  await expect(page.getByTestId("hw-connect")).toBeDisabled(); // draft not active yet
  await shot(page, "4-physical-receiver");
  const st = (await call(page, "GET", "/api/hardware")).json;
  expect(st.transport.status).toBeNull();
});
