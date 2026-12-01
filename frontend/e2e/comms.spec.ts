import { expect, test, type Page } from "@playwright/test";

/** Phase 3: communications workspace against the REAL backend (native firmware host when built). */
async function api(page: Page, method: string, path: string, body?: unknown) {
  return page.evaluate(async ([m, p, b]) => {
    const tok = (await (await fetch("/api/session-token")).json()).token;
    const r = await fetch(p as string, { method: m as string, headers: { "Content-Type": "application/json", "X-MEDT-Token": tok }, body: b ? JSON.stringify(b) : undefined });
    return { status: r.status, json: await r.json() };
  }, [method, path, body] as const);
}

test.beforeEach(async ({ page }) => {
  await page.goto("/");
  await api(page, "POST", "/api/comms/stop");
  await api(page, "PATCH", "/api/comms/config", { profile: "legacy16", pattern: "single", patch: 1, state: 10,
    uart: { drop_probability: 0, corrupt_probability: 0, truncate_probability: 0 } });
  await page.getByTestId("nav-comms").click();
  await expect(page.getByTestId("comms-workspace")).toBeVisible();
});

test("native legacy firmware: send, inspect, compare, LED transpose", async ({ page }) => {
  const native = (await api(page, "GET", "/api/comms/status")).json.native;
  test.skip(!native.available, `native firmware host unavailable: ${native.reason}`);
  await page.getByRole("button", { name: "Start comms" }).click();
  await expect(page.getByTestId("comms-state")).toHaveText("running");
  await page.getByRole("button", { name: "Send packet" }).click();
  await expect(page.getByTestId("pkt-result")).toHaveText("accepted");
  await expect(page.getByTestId("pkt-ids")).toContainText("0 / 0");
  // 15-byte COBS frame ending with the delimiter
  await expect(page.getByTestId("pkt-wire")).toHaveText(/^([0-9a-f]{2} ){14}00$/);
  await expect(page.getByTestId("rx-grid").locator(".cell.diff")).toHaveCount(0);
  // patch p=1 is driven on physical LED (r=1, c=0) => led index 4; that LED is the brightest
  const drives = await page.getByTestId("led-grid").locator(".led").evaluateAll((els) => els.map((e) => Number(e.getAttribute("data-drive"))));
  expect(drives.indexOf(Math.max(...drives))).toBe(4);
  await expect(page.getByTestId("native-health")).toContainText("native host alive");
  await page.getByRole("button", { name: "Stop comms" }).click();
  await expect(page.getByTestId("comms-state")).toHaveText("idle");
  await expect(page.getByTestId("no-output")).toBeVisible();
});

test("corruption fault is rejected and shown as host-inferred", async ({ page }) => {
  const native = (await api(page, "GET", "/api/comms/status")).json.native;
  test.skip(!native.available, `native firmware host unavailable: ${native.reason}`);
  await api(page, "PATCH", "/api/comms/config", { uart: { corrupt_probability: 1, seed: 7 } });
  await page.getByRole("button", { name: "Start comms" }).click();
  for (let i = 0; i < 3; i++) await page.getByRole("button", { name: "Send packet" }).click();
  await expect(page.getByTestId("packet-history")).toContainText("corrupt");
  await expect(page.getByTestId("pkt-result")).toHaveText(/rejected|incomplete/);
  await page.getByRole("button", { name: "Stop comms" }).click();
});

test("experimental 24-patch receiver is labelled and works without a camera", async ({ page }) => {
  await api(page, "PATCH", "/api/comms/config", { profile: "experimental24", pattern: "checkerboard" });
  await expect(page.getByTestId("profile-label")).toContainText("Experimental 24-patch compatibility receiver");
  await page.getByRole("button", { name: "Start comms" }).click();
  await page.getByRole("button", { name: "Send packet" }).click();
  await expect(page.getByTestId("pkt-result")).toHaveText("accepted");
  await expect(page.getByTestId("exp-state").locator(".cell")).toHaveCount(24);
  await expect(page.getByTestId("led-grid")).toHaveCount(0);
  await page.getByLabel("Continuous").click();
  await expect(page.getByLabel("Continuous")).toBeChecked();
  await expect.poll(async () => (await api(page, "GET", "/api/comms/status")).json.counts.generated, { timeout: 5000 }).toBeGreaterThan(10);
  await page.getByRole("button", { name: "Stop comms" }).click();
  await expect(page.getByTestId("comms-state")).toHaveText("idle");
});

test("workspace switch keeps the live workspace intact", async ({ page }) => {
  await page.getByTestId("nav-live").click();
  await expect(page.getByTestId("connection")).toHaveText("Live link");
});

test("manual state editing is transmitted exactly", async ({ page }) => {
  await api(page, "PATCH", "/api/comms/config", { profile: "experimental24", pattern: "fill", state: 0 });
  await expect(page.getByTestId("manual-grid").locator(".cell")).toHaveCount(24); // UI has the new requested config
  await page.getByTestId("manual-grid").locator('[data-patch="5"]').click();
  await page.getByLabel("Patch state").selectOption("6");
  await expect(page.getByLabel("Pattern")).toHaveValue("manual");
  await page.getByRole("button", { name: "Start comms" }).click();
  await page.getByRole("button", { name: "Send packet" }).click();
  await expect(page.getByTestId("pkt-result")).toHaveText("accepted");
  await expect(page.getByTestId("tx-grid").locator('[data-patch="5"]')).toHaveAttribute("data-state", "6");
  await expect(page.getByTestId("rx-grid").locator('[data-patch="5"]')).toHaveAttribute("data-state", "6");
  await expect(page.getByTestId("rx-grid").locator(".cell.diff")).toHaveCount(0);
  await page.getByRole("button", { name: "Stop comms" }).click();
});

test("session replacement: old session's packets and output never appear as current", async ({ page }) => {
  await api(page, "PATCH", "/api/comms/config", { profile: "experimental24", pattern: "sequential" });
  await page.getByRole("button", { name: "Start comms" }).click();
  for (let i = 0; i < 3; i++) await page.getByRole("button", { name: "Send packet" }).click();
  await expect(page.getByTestId("pkt-ids")).toContainText("2 / 2");
  const oldSession = (await page.getByTestId("comms-session").textContent())!.split(" ")[1];
  await page.getByRole("button", { name: "Stop comms" }).click();
  await expect(page.getByTestId("no-output")).toBeVisible();
  await page.getByRole("button", { name: "Start comms" }).click();
  await expect(page.getByTestId("comms-session")).not.toContainText(oldSession);
  await expect(page.getByTestId("packet-inspector")).toContainText("No packet yet.");
  await expect(page.getByTestId("packet-history").locator("tbody tr")).toHaveCount(0);
  await expect(page.getByTestId("no-output")).toBeVisible();
  await page.getByRole("button", { name: "Send packet" }).click();
  await expect(page.getByTestId("pkt-ids")).toContainText("0 / 0");
  await page.getByRole("button", { name: "Stop comms" }).click();
});
