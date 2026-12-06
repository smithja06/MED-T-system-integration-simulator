/**
 * ADR-0017: starting a run from the dashboard, following it, cancelling one, and reviewing a run frame by frame,
 * against the REAL backend and the real launcher. Local runs only (no Docker needed); Docker-limited runs are the
 * manual end-to-end check in docs/phase-08-handoff.md.
 */
import { expect, test, type Page } from "@playwright/test";

async function open(page: Page) {
  await page.goto("/");
  await page.getByRole("navigation", { name: "Workspaces" }).getByRole("button", { name: /Performance lab/ }).click();
  await expect(page.getByTestId("launch-panel")).toBeVisible();
  await page.getByTestId("launch-target").selectOption("local");
}

async function startRun(page: Page, name: string, measureS: number) {
  await page.getByTestId("launch-name").fill(name);
  await page.getByTestId("launch-measure-s").fill(String(measureS));
  await page.getByTestId("launch-run").click();
  await expect(page.getByTestId("launch-frames")).toBeVisible({ timeout: 30_000 });
}

test("start a local run, follow it, cancel another; host sessions are refused meanwhile", async ({ page }) => {
  test.setTimeout(150_000);
  await open(page);
  await startRun(page, "e2e-launch-done", 3);
  await expect(page.getByTestId("launch-run")).toBeDisabled();
  const refused = await page.evaluate(async () => {
    const { token } = await (await fetch("/api/session-token")).json();
    return (await fetch("/api/control/start", { method: "POST", headers: { "X-MEDT-Token": token } })).status;
  });
  expect(refused).toBe(409); // the run owns the engines
  await expect(page.getByTestId("launch-result")).toContainText("Result: completed", { timeout: 60_000 });
  await expect(page.locator("[data-testid^=cr-row-]").filter({ hasText: "e2e-launch-done" }).first()).toBeVisible();

  await startRun(page, "e2e-launch-cancel", 60);
  await page.getByTestId("launch-cancel").click();
  await expect(page.getByTestId("launch-result")).toContainText("Result: cancelled", { timeout: 60_000 });
});

test("review a run frame by frame: values, overlay and image match the record", async ({ page }) => {
  test.setTimeout(150_000);
  await open(page);
  await startRun(page, "e2e-launch-view", 3);
  await expect(page.getByTestId("launch-result")).toContainText("Result: completed", { timeout: 60_000 });
  await page.getByTestId("launch-view-frames").click();
  await expect(page.getByTestId("fv-verified")).toContainText("✓ verified", { timeout: 20_000 });
  // the viewer opens inside Constrained runs, directly under Start a run and above the list of previous runs
  const box = async (t: string) => (await page.getByTestId(t).boundingBox())!.y;
  expect(await box("launch-panel")).toBeLessThan(await box("frame-viewer"));
  expect(await box("frame-viewer")).toBeLessThan(await box("cr-table"));
  await expect(page.getByTestId("constrained-runs").getByTestId("frame-viewer")).toHaveCount(1);
  await expect(page.getByTestId("frame-viewer")).toBeInViewport();
  const id = await page.evaluate(async () => (await (await fetch("/api/constrained")).json()).runs
    .find((r: { name: string }) => r.name === "e2e-launch-view").id);
  const kinds: string[] = await page.evaluate(async (id) => (await (await fetch(`/api/constrained/${id}/frames`)).json()).series.k, id);
  // a slower machine supersedes some frames in real time: those are shown as superseded, with no values of their own
  const sup = kinds.indexOf("s");
  if (sup >= 0) {
    await page.getByTestId("fv-slider").fill(String(sup));
    await expect(page.getByTestId("fv-status")).toContainText("superseded");
    await expect(page.getByTestId("fv-overlay")).toHaveCount(0);
    await page.getByTestId("fv-slider").fill("0");
  }
  const target = kinds.findIndex((k, i) => i >= 3 && k === "f"); // the first completed frame from the 4th on
  expect(target).toBeGreaterThanOrEqual(3);
  await expect(page.getByTestId("fv-position")).toHaveText(/^1 \//);
  for (let i = 0; i < target; i++) await page.getByTestId("fv-next").click();
  await expect(page.getByTestId("fv-position")).toHaveText(new RegExp(`^${target + 1} /`));
  await expect(page.getByTestId("fv-overlay").locator("rect")).toHaveCount(24);
  const d = await page.evaluate(async ([id, i]) => (await fetch(`/api/constrained/${id}/frames/${i}`)).json(), [id, target] as const);
  expect(d.line.k).toBe("f");
  await expect(page.getByTestId("fv-fid")).toContainText(`id ${d.line.fid} · source index ${d.line.src}`);
  await expect(page.getByTestId("fv-total")).toContainText(d.line.ms.total.toFixed(3));
  await expect(page.getByTestId("fv-wire")).toHaveText(d.line.wire ?? "no packet (not actionable)");
  await expect(page.getByTestId("fv-overlay").locator("g").nth(5)).toContainText(`state ${d.line.s[5]}`);
  await expect(page.getByTestId("fv-verified")).toContainText("✓ verified");
  await page.getByTestId("fv-play").click();
  await expect.poll(async () => parseInt((await page.getByTestId("fv-position").textContent()) ?? "0"), { timeout: 10_000 })
    .toBeGreaterThan(10);
  await page.getByTestId("fv-play").click();
});
