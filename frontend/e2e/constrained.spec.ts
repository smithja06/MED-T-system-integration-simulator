/**
 * Phase 5B.1: constrained-run resource limits in Chromium against the REAL backend. Requested, Docker-configured and
 * kernel-observed limits are shown apart; mismatched and unverified runs are marked and never shown as effective.
 *
 * Records: imported through the real token-protected import route when absent (minimal records shaped like the
 * launcher's). Set MEDT_SIM_E2E_CONSTRAINED_DIR to a launcher output directory to run the same checks on real records
 * (names 5b1-V1-match, 5b1-V3-mismatch-late, 5b1-V5-unavailable).
 */
import { expect, test, type Page } from "@playwright/test";

const MiB = 1024 * 1024;
const severe = { name: "severe", label: "Severe stress", cpus: 1, memory_mib: 256, cpuset: null };
const hc = (cpus: number, mib: number) => ({ NanoCpus: cpus * 1e9, Memory: mib * MiB, MemorySwap: mib * MiB });
const checks = (cpus: number, mib: number) => [
  { limit: "cpu", requested: 1, docker_configured: cpus, kernel_observed: cpus, ok: cpus === 1 },
  { limit: "memory", requested: 256 * MiB, docker_configured: mib * MiB, kernel_observed: mib * MiB, ok: mib === 256 },
  { limit: "swap", requested: 0, docker_configured: 0, kernel_observed: 0, ok: true },
];
const base = (id: string, extra: Record<string, unknown>) => ({
  schema: "medt-sim/container-experiment/1", id, name: id, workload: "embedded_workload", requested_profile: severe,
  container: { image_architecture: "amd64" }, environment: { docker: { architecture: "x86_64" } },
  resources: { measurement_window: { cpu_equivalents: 0.9, cpu_fraction_of_quota: 0.9 } },
  workload_result: { status: "completed", spec: { mode: "throughput" }, window: { rates: { completed_fps_acquisition_inclusive: 140 } } },
  ...extra,
});
const FIXTURES = [
  base("5b1-V1-match", { status: "completed", workload_status: "completed", docker_configured: hc(1, 256),
    verification: { valid: true, state: "verified", decisive_source: "controller_start", checks: checks(1, 256) } }),
  base("5b1-V3-mismatch-late", { status: "resource_limits_not_applied", workload_status: "completed",
    reason: "requested limits not enforced (workload_start)", docker_configured: hc(2, 512), resource_flags: ["limits_mismatch"],
    verification: { valid: false, state: "mismatch", decisive_source: "workload_start", checks: checks(2, 512) } }),
  base("5b1-V5-unavailable", { status: "incomplete", workload_status: "completed", docker_configured: hc(1, 256),
    reason: "workload completed but its resource limits could not be verified", resource_flags: ["limits_unverified"],
    verification: { valid: false, state: "unavailable", decisive_source: null,
      checks: [{ limit: "kernel", requested: null, docker_configured: null, kernel_observed: null, ok: false }] } }),
];

async function ensureRecords(page: Page) {
  const present = await page.evaluate(async () => (await (await fetch("/api/constrained")).json()).runs.map((r: { name: string }) => r.name));
  for (const rec of FIXTURES) {
    if (present.includes(rec.name)) continue;
    const status = await page.evaluate(async (body) => {
      const { token } = await (await fetch("/api/session-token")).json();
      return (await fetch("/api/constrained/import", { method: "POST", body: JSON.stringify(body),
        headers: { "Content-Type": "application/json", "X-MEDT-Token": token } })).status;
    }, rec);
    expect(status).toBe(200);
  }
}

const row = (page: Page, name: string) => page.locator("[data-testid^=cr-row-]").filter({ hasText: name }).first();

test("resource limits: requested, Docker and kernel apart; mismatch and unverified never shown as effective", async ({ page }) => {
  await page.goto("/");
  await ensureRecords(page);
  await page.getByRole("button", { name: /performance/i }).first().click();
  const panel = page.getByTestId("constrained-runs");
  await panel.getByRole("button", { name: "refresh" }).click();
  await expect(panel.getByTestId("cr-table")).toBeVisible();

  const mis = row(page, "5b1-V3-mismatch-late");
  await expect(mis.getByTestId("cr-mismatch")).toHaveText("MISMATCH");
  await expect(mis.locator("td.res-resource_limits_not_applied")).toContainText("resource_limits_not_applied");
  await expect(mis.getByText("diagnostic", { exact: true })).toBeVisible();
  await expect(mis.getByText(/requested 1 CPU · 256 MiB limit/)).toBeVisible();
  await expect(row(page, "5b1-V5-unavailable").getByText("NOT verified", { exact: true })).toBeVisible();
  await expect(row(page, "5b1-V5-unavailable").getByText("diagnostic", { exact: true })).toBeVisible();
  await expect(row(page, "5b1-V1-match").getByText("verified", { exact: true })).toBeVisible();

  const cell = (label: string | RegExp) => page.getByTestId("cr-limits").locator("tr").filter({ hasText: label }).locator("td");
  await mis.getByRole("checkbox").check();
  await expect(cell("Requested")).toHaveText("1 CPU · 256 MiB limit");
  await expect(cell("Docker configured")).toHaveText("2 CPU · 512 MiB limit");
  await expect(cell("Kernel observed (MISMATCH)")).toHaveText("2 CPU · 512 MiB limit");
  await expect(page.getByTestId("cr-limits").getByText(/Effective/)).toHaveCount(0);
  await expect(page.getByTestId("cr-details").getByText(/workload reported completed/)).toBeVisible();
  await mis.getByRole("checkbox").uncheck();

  const un = row(page, "5b1-V5-unavailable");
  await un.getByRole("checkbox").check();
  await expect(cell("Kernel observed")).toHaveText("unavailable (no kernel reading)");
  await expect(page.getByTestId("cr-limits").getByText(/Effective/)).toHaveCount(0);
  await un.getByRole("checkbox").uncheck();

  const ok = row(page, "5b1-V1-match");
  await ok.getByRole("checkbox").check();
  await expect(cell("Effective (kernel, verified)")).toHaveText("1 CPU · 256 MiB limit");
  await mis.getByRole("checkbox").check();
  await page.getByTestId("cr-compare").click();
  const cmp = page.getByTestId("cr-comparison");
  await expect(cmp.getByText(/Resource limits MISMATCHED/)).toBeVisible();
  await expect(cmp.locator("[data-testid^=cr-cmp-diag-]")).toHaveCount(1);

  const href = await page.getByTestId("cr-csv").getAttribute("href");
  const csv = await page.evaluate(async (u) => (await fetch(u!)).text(), href);
  const [hdr, ...lines] = csv.trim().split("\n");
  const cols = hdr.split(",");
  const recs = lines.map((l) => Object.fromEntries(l.split(",").map((v, i) => [cols[i], v])));
  const byState = Object.fromEntries(recs.map((r) => [r.verification_state, r]));
  expect(Number(byState.mismatch.requested_cpus)).toBe(1);
  expect(Number(byState.mismatch.kernel_cpus)).toBe(2);
  expect(byState.mismatch.valid_constrained_trial).toBe("False");
  expect(byState.verified.valid_constrained_trial).toBe("True");
});

test("long list: a footer repeats the toolbar once it scrolls away; compare and delete from it", async ({ page }) => {
  test.setTimeout(90_000);
  await page.setViewportSize({ width: 1280, height: 720 });
  await page.goto("/");
  const tag = `e2e-footer-${Date.now().toString(36)}`;
  const names = Array.from({ length: 12 }, (_, k) => `${tag}-${String(k).padStart(2, "0")}`);
  for (const name of names) {
    const rec = { ...FIXTURES[0], id: name, name };
    const status = await page.evaluate(async (body) => {
      const { token } = await (await fetch("/api/session-token")).json();
      return (await fetch("/api/constrained/import", { method: "POST", body: JSON.stringify(body),
        headers: { "Content-Type": "application/json", "X-MEDT-Token": token } })).status;
    }, rec);
    expect(status).toBe(200);
  }
  await page.getByRole("button", { name: /performance/i }).first().click();
  const panel = page.getByTestId("constrained-runs");
  await panel.getByRole("button", { name: "refresh" }).click();
  await expect(row(page, names[11])).toBeVisible();
  await panel.getByTestId("cr-toolbar").scrollIntoViewIfNeeded();
  await expect(page.getByTestId("cr-footer")).toHaveCount(0); // the toolbar itself is on screen
  // scroll down the list: the toolbar leaves the top of the screen and the footer appears at the bottom
  await row(page, names[0]).scrollIntoViewIfNeeded();
  await page.mouse.wheel(0, 400);
  const footer = page.getByTestId("cr-footer");
  await expect(footer).toBeVisible();
  await expect(footer).toBeInViewport();
  await expect(page.getByTestId("cr-toolbar")).not.toBeInViewport();
  const fb = (await footer.boundingBox())!;
  expect(fb.y + fb.height).toBeLessThanOrEqual(720 + 1); // pinned to the bottom edge, fully on screen
  await row(page, names[0]).getByRole("checkbox").check();
  await row(page, names[1]).getByRole("checkbox").check();
  await expect(page.getByTestId("cr-footer-count")).toHaveText("2 selected");
  await page.getByTestId("cr-footer-compare").click();
  await expect(page.getByTestId("cr-comparison")).toBeInViewport();
  // delete every run this test imported, from the footer
  await page.getByTestId("cr-comparison").getByRole("button", { name: "close" }).click();
  for (const name of names.slice(2)) await row(page, name).getByRole("checkbox").check();
  await row(page, names[11]).scrollIntoViewIfNeeded();
  await page.mouse.wheel(0, 200);
  await expect(page.getByTestId("cr-footer-count")).toHaveText("12 selected");
  await page.getByTestId("cr-footer-delete").click();
  await expect(page.getByTestId("cr-footer-confirm")).toContainText("Delete 12 runs?");
  await page.getByTestId("cr-footer-delete-yes").click();
  await expect(page.getByTestId("cr-msg")).toHaveText("Deleted 12 runs.");
  await expect(page.locator("[data-testid^=cr-row-]").filter({ hasText: tag })).toHaveCount(0);
  const left = await page.evaluate(async (t) => (await (await fetch("/api/constrained")).json()).runs
    .filter((r: { name: string }) => r.name.startsWith(t)).length, tag);
  expect(left).toBe(0);
  await expect(row(page, "5b1-V1-match")).toBeVisible(); // other runs are untouched
});
