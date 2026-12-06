/**
 * No clipped or off-screen text. Every workspace, and the constrained-run launch panel in each of its states, is
 * checked for: page-level horizontal scrolling; text past the right edge of the window (outside an intentional scroll
 * area); text clipped by its own box; dropdowns and inputs too narrow for their current text.
 */
import { expect, test, type Page } from "@playwright/test";

interface Issue { kind: string; el?: string; text?: string; detail: string }

function audit(): Issue[] {
  const out: Issue[] = [];
  const vw = document.documentElement.clientWidth;
  const main = (document.querySelector(".main") ?? document.body) as HTMLElement;
  if (main.scrollWidth > main.clientWidth + 1) out.push({ kind: "page-scroll", detail: `${main.scrollWidth} > ${main.clientWidth}` });
  const ctx = document.createElement("canvas").getContext("2d") as CanvasRenderingContext2D;
  const textW = (el: Element, t: string) => {
    const cs = getComputedStyle(el);
    ctx.font = `${cs.fontWeight} ${cs.fontSize} ${cs.fontFamily}`;
    return ctx.measureText(t).width;
  };
  const name = (el: HTMLElement) => (el.dataset.testid ? `[${el.dataset.testid}]` : "") + el.tagName.toLowerCase()
    + (typeof el.className === "string" && el.className ? "." + el.className.split(" ").join(".") : "");
  const inScrollArea = (el: Element) => {
    for (let p = el.parentElement; p; p = p.parentElement) {
      const o = getComputedStyle(p).overflowX;
      if ((o === "auto" || o === "scroll") && p !== main && p.scrollWidth > p.clientWidth + 1) return true;
    }
    return false;
  };
  for (const node of document.querySelectorAll("body *")) {
    const el = node as HTMLElement;
    const r = el.getBoundingClientRect();
    const cs = getComputedStyle(el);
    if (!r.width || !r.height || cs.visibility === "hidden") continue;
    if (el.closest("svg") && el.tagName.toLowerCase() !== "svg") continue;
    const own = [...el.childNodes].some((n) => n.nodeType === 3 && (n.textContent ?? "").trim());
    const text = (el.textContent ?? "").trim().slice(0, 60);
    if (own && r.right > vw + 1 && !inScrollArea(el)) out.push({ kind: "off-screen", el: name(el), text, detail: `right ${Math.round(r.right)} > ${vw}` });
    if (own && (cs.overflowX === "hidden" || cs.overflowX === "clip" || cs.textOverflow === "ellipsis") && el.scrollWidth > el.clientWidth + 1)
      out.push({ kind: "clipped", el: name(el), text, detail: `${el.scrollWidth} > ${el.clientWidth}` });
    if (el instanceof HTMLSelectElement && el.selectedIndex >= 0) {
      const t = el.options[el.selectedIndex].text;
      const avail = el.clientWidth - parseFloat(cs.paddingLeft) - parseFloat(cs.paddingRight) - 18; // the arrow
      if (textW(el, t) > avail) out.push({ kind: "select-clipped", el: name(el), text: t, detail: `${Math.round(textW(el, t))} > ${Math.round(avail)}` });
    }
    if (el instanceof HTMLInputElement && ["text", "number"].includes(el.type) && el.value) {
      const avail = el.clientWidth - parseFloat(cs.paddingLeft) - parseFloat(cs.paddingRight) - (el.type === "number" ? 16 : 0);
      if (textW(el, el.value) > avail) out.push({ kind: "input-clipped", el: name(el), text: el.value, detail: `${Math.round(textW(el, el.value))} > ${Math.round(avail)}` });
    }
  }
  return out;
}

async function check(page: Page, where: string) {
  await page.waitForTimeout(250);
  const issues = await page.evaluate(audit);
  expect(issues, `${where}: ${JSON.stringify(issues, null, 1)}`).toEqual([]);
}

for (const width of [1024, 1440]) {
  test(`no clipped or off-screen text in any workspace at ${width} px`, async ({ page }) => {
    test.setTimeout(150_000);
    await page.setViewportSize({ width, height: 900 });
    await page.goto("/");
    const btns = page.getByRole("navigation", { name: "Workspaces" }).getByRole("button");
    const n = await btns.count();
    for (let k = 0; k < n; k++) {
      if (!(await btns.nth(k).isEnabled())) continue;
      const name = ((await btns.nth(k).textContent()) ?? "").trim();
      await btns.nth(k).click();
      await page.waitForTimeout(600);
      await check(page, name);
      if (!/Performance/.test(name)) continue;
      await expect(page.getByTestId("launch-panel")).toBeVisible();
      const boards = await page.getByTestId("launch-hardware").locator("option")
        .evaluateAll((os) => os.map((o) => (o as HTMLOptionElement).value));
      expect(boards.length).toBeGreaterThanOrEqual(10); // every CM4/CM5 size, Pi Zero, Pi Zero 2 W
      for (const v of boards) {
        await page.getByTestId("launch-hardware").selectOption(v);
        await check(page, `launch board ${v}`);
      }
      await page.getByTestId("launch-target").selectOption("profile");
      for (const v of ["cm4_ceiling", "custom"]) {
        await page.getByTestId("launch-profile").selectOption(v);
        await check(page, `launch profile ${v}`);
      }
      await page.getByTestId("launch-target").selectOption("local");
      await page.getByTestId("launch-mode").selectOption("throughput");
      await check(page, "launch local throughput");
      await page.getByTestId("launch-mode").selectOption("realtime");
    }
  });
}
