import { expect, test, type Page } from "@playwright/test";

/** Phase 5A: Performance Laboratory against the REAL backend (real integrated experiments). */
async function api(page: Page, method: string, path: string, body?: unknown) {
  return page.evaluate(async ([m, p, b]) => {
    const tok = (await (await fetch("/api/session-token")).json()).token;
    const r = await fetch(p as string, { method: m as string, headers: { "Content-Type": "application/json", "X-MEDT-Token": tok }, body: b ? JSON.stringify(b) : undefined });
    return { status: r.status, json: await r.json() };
  }, [method, path, body] as const);
}

async function idle(page: Page) {
  await api(page, "POST", "/api/experiments/cancel");
  await expect.poll(async () => (await api(page, "GET", "/api/experiments")).json.active, { timeout: 30_000 }).toBeNull();
  await api(page, "POST", "/api/integrated/stop");
  await api(page, "POST", "/api/control/stop");
  await api(page, "POST", "/api/comms/stop");
}

async function configure(page: Page, name: string, measure: string, width?: string) {
  await page.getByTestId("exp-name").fill(name);
  await page.getByTestId("exp-warmup_s").fill("0.5");
  await page.getByTestId("exp-measure_s").fill(measure);
  if (width) await page.getByTestId("exp-process_width").fill(width);
}

test.beforeEach(async ({ page }) => {
  await page.goto("/");
  await idle(page);
  await page.getByTestId("nav-performance").click();
  await expect(page.getByTestId("exp-form")).toBeVisible();
});
test.afterEach(async ({ page }) => { await idle(page); });

test("live view, configure, start, progress, completion, comparison and export", async ({ page }) => {
  await expect(page.getByTestId("perf-cards")).toBeVisible();
  await expect(page.getByTestId("perf-live-state")).toHaveText("nothing running");
  await expect(page.getByTestId("card-processing")).toContainText("unavailable");

  await configure(page, "e2e-w320", "3");
  await page.getByTestId("exp-run").click();
  await expect(page.getByTestId("exp-phase")).toContainText(/warmup|measuring/);
  await expect(page.getByTestId("perf-live-state")).toHaveText("live", { timeout: 10_000 });
  await expect(page.getByTestId("card-processing")).not.toContainText("unavailable", { timeout: 10_000 });
  await page.waitForTimeout(1500);  // let the 1 Hz series accumulate a few live points for the screenshot
  await page.locator(".perf-ws").screenshot({ path: "test-results/performance-lab-live.png" });
  // the experiment owns the integrated session: manual control is refused
  expect((await api(page, "POST", "/api/integrated/stop")).json.error).toBe("experiment_active");
  await expect(page.getByTestId("exp-idle")).toBeVisible({ timeout: 30_000 });

  await configure(page, "e2e-w160", "3", "160");
  await page.getByTestId("exp-run").click();
  await expect(page.getByTestId("exp-phase")).toBeVisible({ timeout: 10_000 });
  await expect(page.getByTestId("exp-idle")).toBeVisible({ timeout: 30_000 });

  const hist = page.getByTestId("exp-history");
  const rows = hist.locator("tbody tr");
  await expect(rows.filter({ hasText: "e2e-w160" }).getByTestId("exp-status")).toHaveText("completed");
  await expect(rows.filter({ hasText: "e2e-w320" }).first().getByTestId("exp-status")).toHaveText("completed");
  await rows.filter({ hasText: "e2e-w320" }).first().getByRole("checkbox").check();
  await rows.filter({ hasText: "e2e-w160" }).first().getByRole("checkbox").check();
  await page.getByTestId("exp-compare-btn").click();
  const cmp = page.getByTestId("exp-compare");
  await expect(cmp).toContainText("process_width: 320 vs 160");
  await expect(cmp.getByRole("columnheader", { name: "e2e-w320 (baseline)" })).toBeVisible();
  await cmp.screenshot({ path: "test-results/performance-lab-compare.png" });
  // the experiments' settings did not persist as the workstation configuration
  expect((await api(page, "GET", "/api/config")).json.preprocessing.process_width).toBe(320);

  const csvHref = await page.getByTestId("exp-export").getByRole("link", { name: "summary" }).getAttribute("href");
  const csv = await page.evaluate(async (h) => (await fetch(h!)).text(), csvHref);
  expect(csv.split("\n")[0]).toContain("processing_fps");
  expect(csv).toContain("e2e-w160");
  const jsonHref = await rows.filter({ hasText: "e2e-w160" }).first().getByRole("link", { name: "JSON" }).getAttribute("href");
  const rec = await page.evaluate(async (h) => (await fetch(h!)).json(), jsonHref);
  expect(rec.status).toBe("completed");
  expect(rec.environment.measurement_class).toBe("desktop_measured");
});

test("cancel a running experiment: marked cancelled, session released", async ({ page }) => {
  await configure(page, "e2e-cancel", "60");
  await page.getByTestId("exp-run").click();
  await expect(page.getByTestId("exp-phase")).toContainText("measuring", { timeout: 15_000 });
  await page.getByTestId("exp-cancel").click();
  await expect(page.getByTestId("exp-idle")).toBeVisible({ timeout: 20_000 });
  const row = page.getByTestId("exp-history").locator("tbody tr").filter({ hasText: "e2e-cancel" }).first();
  await expect(row.getByTestId("exp-status")).toHaveText("cancelled");
  const st = await api(page, "GET", "/api/integrated/status");
  expect(st.status).toBe(200);
  expect((await api(page, "POST", "/api/integrated/start")).status).toBe(200);  // ownership released
});
