import { expect, test, type Page } from "@playwright/test";

async function canvasIsDrawn(page: Page, testId: string) {
  return page.getByTestId(testId).locator("canvas").evaluate((c: HTMLCanvasElement) => {
    const d = c.getContext("2d")!.getImageData(0, 0, c.width, c.height).data;
    let lit = 0;
    for (let i = 0; i < d.length; i += 4) if (d[i] + d[i + 1] + d[i + 2] > 60) lit++;
    return { w: c.width, h: c.height, lit };
  });
}

async function api(page: Page, method: string, path: string, body?: unknown) {
  return page.evaluate(async ([m, p, b]) => {
    const r = await fetch(p as string, { method: m as string, headers: { "Content-Type": "application/json" }, body: b ? JSON.stringify(b) : undefined });
    return { status: r.status, json: await r.json() };
  }, [method, path, body] as const);
}

test.beforeEach(async ({ page }) => {
  await page.goto("/");
  await expect(page.getByTestId("connection")).toHaveText("Live link");
  await api(page, "POST", "/api/control/stop");
  await api(page, "PATCH", "/api/config", { source: { kind: "synthetic", playback: "realtime" }, grid: { mode: "6x4" }, compensation: { mode: "none" } });
});

test("start, live telemetry and real visualisations", async ({ page }) => {
  await page.getByRole("button", { name: "Start", exact: true }).click();
  await expect(page.getByTestId("engine-state")).toHaveText("Engine: running");
  await expect(page.getByTestId("grid-badge")).toContainText("6×4 · 24 patches");
  await expect(page.getByTestId("processing-fps")).not.toHaveText("—", { timeout: 10_000 });
  const fps = Number(await page.getByTestId("processing-fps").textContent());
  expect(fps).toBeGreaterThan(5);
  for (const v of ["view-original", "view-gray", "view-edges", "view-edge_heat", "view-flow_raw", "view-motion_heat"]) {
    const r = await canvasIsDrawn(page, v);
    expect(r.w, v).toBe(320);
    expect(r.lit, v).toBeGreaterThan(1000);
  }
  await expect(page.getByTestId("unavailable-flow_comp")).toHaveText("Motion compensation disabled");
  await page.screenshot({ path: "test-results/live-6x4.png", fullPage: true });
});

test("grid switching and synchronised patch selection", async ({ page }) => {
  await page.getByRole("button", { name: "Start", exact: true }).click();
  await page.getByRole("button", { name: "4×4 legacy" }).click();
  await expect(page.getByTestId("grid-badge")).toContainText("4×4 · 16 patches");
  await expect(page.getByTestId("patch-table").locator("tbody tr")).toHaveCount(16);
  // click the centre of patch (row 2, col 1) on the edge-density canvas -> id 2*4+1 = 9
  const canvas = page.getByTestId("view-edge_heat").locator("canvas");
  const box = (await canvas.boundingBox())!;
  await canvas.click({ position: { x: box.width * (1.5 / 4), y: box.height * (2.5 / 4) } });
  await expect(page.getByTestId("inspector-patch-id")).toHaveText("9");
  await expect(page.getByTestId("patch-table").locator("tr.sel td").first()).toHaveText("9");
  await page.getByRole("button", { name: "6×4 system" }).click();
  await expect(page.getByTestId("grid-badge")).toContainText("6×4 · 24 patches");
});

test("config validation error is shown and engine keeps running", async ({ page }) => {
  await page.getByRole("button", { name: "Start", exact: true }).click();
  await page.getByLabel("Canny low").fill("300");
  await page.getByLabel("Canny high").fill("100");
  await page.getByRole("button", { name: "Apply" }).click();
  await expect(page.getByTestId("config-error")).toContainText("canny_low must be less than canny_high");
  await expect(page.getByTestId("engine-state")).toHaveText("Engine: running");
});

test("config change affects processing (Canny thresholds)", async ({ page }) => {
  await page.getByRole("button", { name: "Start", exact: true }).click();
  await expect(page.getByTestId("processing-fps")).not.toHaveText("—", { timeout: 10_000 });
  const before = await api(page, "GET", "/api/status");
  await page.getByLabel("Canny high").fill("900");
  await page.getByLabel("Canny low").fill("400");
  await page.getByRole("button", { name: "Apply" }).click();
  await expect.poll(async () => (await api(page, "GET", "/api/status")).json.config_revision).toBeGreaterThan(before.json.config_revision);
  // default thresholds give ~0.38 on this texture; 400/900 suppress almost all edges
  await expect.poll(async () => Number(await page.getByTestId("patch-table").locator("tbody tr").first().locator("td").nth(2).textContent()), { timeout: 10_000 }).toBeLessThan(0.05);
});

test("experimental motion compensation shows compensated flow", async ({ page }) => {
  await page.getByLabel("Motion compensation").selectOption("homography_orb");
  await page.getByRole("button", { name: "Apply" }).click();
  await page.getByRole("button", { name: "Start", exact: true }).click();
  await expect(page.getByTestId("view-flow_comp").locator("canvas")).toBeVisible({ timeout: 10_000 });
  await expect(page.getByTestId("view-flow_comp")).toContainText("Experimental");
  await expect(page.getByTestId("view-flow_comp")).toContainText("inliers");
});

test("pause, resume, restart and stop", async ({ page }) => {
  await page.getByRole("button", { name: "Start", exact: true }).click();
  await page.getByRole("button", { name: "Pause" }).click();
  await expect(page.getByTestId("engine-state")).toHaveText("Engine: paused");
  await page.getByRole("button", { name: "Resume" }).click();
  await expect(page.getByTestId("engine-state")).toHaveText("Engine: running");
  await page.getByRole("button", { name: "Restart" }).click();
  await expect(page.getByTestId("engine-state")).toHaveText("Engine: running");
  await page.getByRole("button", { name: "Stop" }).click();
  await expect(page.getByTestId("engine-state")).toHaveText("Engine: idle");
});
