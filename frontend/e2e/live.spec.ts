import { expect, test, type Page } from "@playwright/test";

const PORT = Number(process.env.MEDT_SIM_E2E_PORT ?? 8799);
const BASE = `http://127.0.0.1:${PORT}`;

async function canvasIsDrawn(page: Page, testId: string) {
  return page.getByTestId(testId).locator("canvas").evaluate((c: HTMLCanvasElement) => {
    const d = c.getContext("2d")!.getImageData(0, 0, c.width, c.height).data;
    let lit = 0;
    for (let i = 0; i < d.length; i += 4) if (d[i] + d[i + 1] + d[i + 2] > 60) lit++;
    return { w: c.width, h: c.height, lit };
  });
}

/** Same-origin API helper running inside the app page (obtains the control token like the UI does). */
async function api(page: Page, method: string, path: string, body?: unknown) {
  return page.evaluate(async ([m, p, b]) => {
    const tok = (await (await fetch("/api/session-token")).json()).token;
    const r = await fetch(p as string, { method: m as string, headers: { "Content-Type": "application/json", "X-MEDT-Token": tok }, body: b ? JSON.stringify(b) : undefined });
    return { status: r.status, json: await r.json() };
  }, [method, path, body] as const);
}

/** Every frame-bound element must show the same (session, frame, revision) key. */
async function frameKeys(page: Page) {
  return page.evaluate(() => [...document.querySelectorAll("[data-frame-key]")].map((e) => e.getAttribute("data-frame-key")));
}

test.beforeEach(async ({ page }) => {
  await page.goto("/");
  await expect(page.getByTestId("connection")).toHaveText("Live link");
  await api(page, "POST", "/api/control/stop");
  await api(page, "PATCH", "/api/config", { source: { kind: "synthetic", playback: "realtime" }, grid: { mode: "6x4" },
    compensation: { mode: "none" }, visualization: { mirror_display: false } });
  await page.reload();
  await expect(page.getByTestId("connection")).toHaveText("Live link");
});

test("start, live telemetry and real visualisations", async ({ page }) => {
  await page.getByRole("button", { name: "Start", exact: true }).click();
  await expect(page.getByTestId("engine-state")).toHaveText("Engine: running");
  await expect(page.getByTestId("grid-badge")).toContainText("6×4 · 24 patches");
  await expect(page.getByTestId("freshness")).toHaveText("live frame");
  await expect(page.getByTestId("processing-fps")).not.toHaveText("—", { timeout: 10_000 });
  for (const v of ["view-original", "view-gray", "view-edges", "view-edge_heat", "view-flow_raw", "view-motion_heat"]) {
    const r = await canvasIsDrawn(page, v);
    expect(r.w, v).toBe(320);
    expect(r.lit, v).toBeGreaterThan(1000);
  }
  await expect(page.getByTestId("unavailable-flow_comp")).toHaveText("Motion compensation disabled");
  await page.screenshot({ path: "test-results/live-6x4.png", fullPage: true });
});

test("delayed and out-of-order JPEG decoding never mixes frame identities (UI-01)", async ({ page }) => {
  // Random 0-350 ms decode delays make completions arrive late and out of order.
  await page.addInitScript(() => {
    const orig = HTMLImageElement.prototype.decode;
    HTMLImageElement.prototype.decode = function () {
      return new Promise((r) => setTimeout(r, Math.random() * 350)).then(() => orig.call(this));
    };
  });
  await page.reload();
  await api(page, "PATCH", "/api/config", { visualization: { preview_fps: 20 } });
  await page.getByRole("button", { name: "Start", exact: true }).click();
  await expect(page.getByTestId("toolbar")).not.toHaveAttribute("data-frame-key", "", { timeout: 10_000 });
  let sawPending = false;
  const seen = new Set<string>();
  for (let i = 0; i < 40; i++) {
    const keys = await frameKeys(page);
    const nonEmpty = keys.filter((k) => k);
    expect(new Set(nonEmpty).size, `mixed keys: ${keys.join(" | ")}`).toBe(1);
    seen.add(nonEmpty[0]!);
    sawPending ||= await page.getByTestId("pending").isVisible();
    if (i === 15) await page.getByRole("button", { name: "4×4 legacy" }).click(); // grid switch mid-run
    await page.waitForTimeout(60);
  }
  expect(seen.size).toBeGreaterThan(5);
  expect(sawPending).toBe(true);
  await expect(page.getByTestId("grid-badge")).toContainText("4×4 · 16 patches");
});

test("session replacement with reused frame ids updates the presentation", async ({ page }) => {
  await page.getByRole("button", { name: "Start", exact: true }).click();
  await expect(page.getByTestId("toolbar")).not.toHaveAttribute("data-frame-key", "", { timeout: 10_000 });
  const before = (await page.getByTestId("toolbar").getAttribute("data-frame-key"))!.split(":")[0];
  await page.getByRole("button", { name: "Restart" }).click();
  // wait for the NEW session's first frame: right after Restart the key is briefly empty (no frame yet), which is
  // "different" but not yet a frame (a race on slow machines, seen on the macOS CI runner)
  await expect.poll(async () => {
    const k = (await page.getByTestId("toolbar").getAttribute("data-frame-key")) ?? "";
    return k !== "" && k.split(":")[0] !== before;
  }, { timeout: 10_000 }).toBe(true);
  const keys = await frameKeys(page);
  expect(new Set(keys.filter((k) => k)).size).toBe(1);
});

test("stop clears previews instead of serving stale frames", async ({ page }) => {
  await page.getByRole("button", { name: "Start", exact: true }).click();
  await expect(page.getByTestId("view-original").locator("canvas")).toBeVisible({ timeout: 10_000 });
  await page.getByRole("button", { name: "Stop" }).click();
  await expect(page.getByTestId("engine-state")).toHaveText("Engine: idle");
  await expect(page.getByTestId("empty-original")).toHaveText("No frame");
  await expect(page.getByTestId("freshness")).toHaveText("no frame");
});

test("grid switching and synchronised patch selection, with mirrored display", async ({ page }) => {
  await page.getByRole("button", { name: "Start", exact: true }).click();
  await page.getByRole("button", { name: "4×4 legacy" }).click();
  await expect(page.getByTestId("grid-badge")).toContainText("4×4 · 16 patches");
  await expect(page.getByTestId("patch-table").locator("tbody tr")).toHaveCount(16);
  const canvas = page.getByTestId("view-edge_heat").locator("canvas");
  const box = (await canvas.boundingBox())!;
  await canvas.click({ position: { x: box.width * (1.5 / 4), y: box.height * (2.5 / 4) } });
  await expect(page.getByTestId("inspector-patch-id")).toHaveText("9");
  // mirrored presentation: the SAME screen position now shows canonical column 4-1-1 = 2 -> patch 10
  await page.getByLabel("Mirror display").check();
  await page.getByRole("button", { name: "Apply" }).click();
  await expect(page.getByTestId("view-edge_heat")).toContainText("mirrored view");
  await canvas.click({ position: { x: box.width * (1.5 / 4), y: box.height * (2.5 / 4) } });
  await expect(page.getByTestId("inspector-patch-id")).toHaveText("10");
  // clicking the mirrored top-RIGHT corner selects canonical top-LEFT patch 0
  await canvas.click({ position: { x: box.width * 0.95, y: box.height * 0.05 } });
  await expect(page.getByTestId("inspector-patch-id")).toHaveText("0");
  await expect(page.getByTestId("inspector-bounds")).toContainText("x [0,");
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
  await page.getByLabel("Canny high").fill("900");
  await page.getByLabel("Canny low").fill("400");
  await page.getByRole("button", { name: "Apply" }).click();
  await expect.poll(async () => Number(await page.getByTestId("patch-table").locator("tbody tr").first().locator("td").nth(2).textContent()), { timeout: 10_000 }).toBeLessThan(0.05);
});

test("experimental motion compensation shows compensated flow", async ({ page }) => {
  await page.getByLabel("Motion compensation").selectOption("homography_orb");
  await page.getByRole("button", { name: "Apply" }).click();
  await page.getByRole("button", { name: "Start", exact: true }).click();
  await expect(page.getByTestId("view-flow_comp").locator("canvas")).toBeVisible({ timeout: 10_000 });
  await expect(page.getByTestId("view-flow_comp")).toContainText("inliers");
});

test("pause, resume, restart and stop", async ({ page }) => {
  await page.getByRole("button", { name: "Start", exact: true }).click();
  await page.getByRole("button", { name: "Pause" }).click();
  await expect(page.getByTestId("engine-state")).toHaveText("Engine: paused");
  await expect(page.getByTestId("freshness")).toHaveText("paused (frozen)");
  await page.getByRole("button", { name: "Resume" }).click();
  await expect(page.getByTestId("engine-state")).toHaveText("Engine: running");
  await page.getByRole("button", { name: "Restart" }).click();
  await expect(page.getByTestId("engine-state")).toHaveText("Engine: running");
  await page.getByRole("button", { name: "Stop" }).click();
  await expect(page.getByTestId("engine-state")).toHaveText("Engine: idle");
});

test("a foreign origin cannot control the engine or read live previews (API-01)", async ({ page, context }) => {
  // Serve a page on a different origin and let it attack the local server from inside the browser.
  await context.route("http://foreign.test/**", (r) => r.fulfill({ contentType: "text/html", body: "<html><body>foreign</body></html>" }));
  const evil = await context.newPage();
  await evil.goto("http://foreign.test/");
  const result = await evil.evaluate(async (base) => {
    const out: Record<string, unknown> = {};
    try {
      const r = await fetch(`${base}/api/control/start`, { method: "POST", mode: "no-cors" });
      out.noCors = r.type; // opaque; the server must still reject it
    } catch (e) { out.noCors = `error:${e}`; }
    try {
      await fetch(`${base}/api/session-token`);
      out.token = "readable";
    } catch { out.token = "blocked"; }
    out.ws = await new Promise((resolve) => {
      const ws = new WebSocket(base.replace("http", "ws") + "/ws/live");
      let got = 0;
      ws.onmessage = () => { got++; };
      ws.onclose = () => resolve(`closed:${got}`);
      ws.onerror = () => {};
      setTimeout(() => resolve(`timeout:${got}`), 3000);
    });
    return out;
  }, BASE);
  expect(result.token).toBe("blocked");
  expect(result.ws).toBe("closed:0");
  // the opaque no-cors POST must not have started the engine
  const st = await api(page, "GET", "/api/status");
  expect(st.json.state).toBe("idle");
});

test("end of stream with unchanged frame identity updates freshness (UI-01 remainder)", async ({ page }) => {
  await api(page, "PATCH", "/api/config", { source: { kind: "synthetic", playback: "realtime", synthetic: { frame_count: 20 } } });
  await page.reload();
  await page.getByRole("button", { name: "Start", exact: true }).click();
  await expect(page.getByTestId("engine-state")).toHaveText("Engine: ended", { timeout: 10_000 });
  const key = await page.getByTestId("toolbar").getAttribute("data-frame-key");
  await expect(page.getByTestId("freshness")).toHaveText("historical (session ended)");
  expect(await page.getByTestId("toolbar").getAttribute("data-frame-key")).toBe(key); // same frame, new status
  await api(page, "PATCH", "/api/config", { source: { synthetic: { frame_count: null } } });
});

test("stop during delayed image decoding cannot resurrect the preview (PUB-01 / UI-01)", async ({ page }) => {
  await page.addInitScript(() => {
    const orig = HTMLImageElement.prototype.decode;
    HTMLImageElement.prototype.decode = function () {
      return new Promise((r) => setTimeout(r, 1200)).then(() => orig.call(this));
    };
  });
  await page.reload();
  await page.getByRole("button", { name: "Start", exact: true }).click();
  await expect(page.getByTestId("toolbar")).not.toHaveAttribute("data-frame-key", "", { timeout: 10_000 });
  await expect(page.getByTestId("pending")).toBeVisible(); // newer frames are mid-decode
  await page.getByRole("button", { name: "Stop" }).click();
  await expect(page.getByTestId("engine-state")).toHaveText("Engine: idle");
  await expect(page.getByTestId("empty-original")).toHaveText("No frame");
  await page.waitForTimeout(2000); // every pending decode has now completed
  await expect(page.getByTestId("empty-original")).toHaveText("No frame");
  await expect(page.getByTestId("freshness")).toHaveText("no frame");
  expect(await page.getByTestId("toolbar").getAttribute("data-frame-key")).toBe("");
});

test("an obsolete publisher error after Stop cannot restore the stopped preview as live (PUB-01 error path, Test F)", async ({ page }) => {
  // Proxy the real WebSocket so we can inject the envelope the pre-2.3 backend could commit after Stop.
  let client: import("@playwright/test").WebSocketRoute | null = null;
  let oldSession: string | null = null;
  let maxSeq = 0;
  await page.routeWebSocket("**/ws/live", (ws) => {
    client = ws;
    const server = ws.connectToServer();
    server.onMessage((m) => {
      const msg = JSON.parse(String(m));
      maxSeq = Math.max(maxSeq, msg.seq ?? 0);
      if (msg.features) oldSession = msg.features.session_id;
      ws.send(m);
    });
  });
  await page.reload();
  await page.getByRole("button", { name: "Start", exact: true }).click();
  await expect(page.getByTestId("view-original").locator("canvas")).toBeVisible({ timeout: 10_000 });
  await page.getByRole("button", { name: "Stop" }).click();
  await expect(page.getByTestId("engine-state")).toHaveText("Engine: idle");
  await expect(page.getByTestId("empty-original")).toHaveText("No frame");
  expect(oldSession).not.toBeNull();
  // obsolete error from the stopped session, newer seq (as the old error path produced)
  client!.send(JSON.stringify({ type: "error", seq: maxSeq + 1000, published_ns: 1, session_id: oldSession,
    publication_generation: 1, error: "publisher failed (ValueError)" }));
  await page.waitForTimeout(500);
  await expect(page.getByTestId("empty-original")).toHaveText("No frame");
  await expect(page.getByTestId("freshness")).toHaveText("no frame");
  await expect(page.getByTestId("publisher-error")).toHaveCount(0);
});

test("EOF while the first JPEG of the final frame is decoding is shown as historical, not live (secondary A)", async ({ page }) => {
  await page.addInitScript(() => {
    const orig = HTMLImageElement.prototype.decode;
    HTMLImageElement.prototype.decode = function () {
      return new Promise((r) => setTimeout(r, 900)).then(() => orig.call(this));
    };
  });
  await api(page, "PATCH", "/api/config", { source: { kind: "synthetic", playback: "realtime", synthetic: { frame_count: 6 } } });
  await page.reload();
  await page.getByRole("button", { name: "Start", exact: true }).click();
  await expect(page.getByTestId("engine-state")).toHaveText("Engine: ended", { timeout: 10_000 });
  await expect(page.getByTestId("toolbar")).not.toHaveAttribute("data-frame-key", "", { timeout: 10_000 });
  await expect(page.getByTestId("freshness")).toHaveText("historical (session ended)");
  await api(page, "PATCH", "/api/config", { source: { synthetic: { frame_count: null } } });
});

test("reconnect: session B's first messages are real backend error envelopes (PUB-01 reconnect)", async ({ page }) => {
  // Codex reproduction: A live -> disconnect -> session B starts while disconnected and its publisher fails
  // persistently -> reconnect -> first messages are genuine B error envelopes from the real backend.
  let connections = 0;
  let releaseReconnect: () => void = () => {};
  const reconnectGate = new Promise<void>((r) => { releaseReconnect = r; });
  let dropFirst: () => void = () => {};
  const firstMessages: any[] = [];
  await page.routeWebSocket("**/ws/live", async (ws) => {
    const n = ++connections;
    if (n === 2) await reconnectGate; // hold the reconnection until session B is failing
    const server = ws.connectToServer();
    server.onMessage((m) => {
      if (n === 2 && firstMessages.length < 3) firstMessages.push(JSON.parse(String(m)));
      ws.send(m);
    });
    if (n === 1) dropFirst = () => ws.close();
  });
  await page.reload();
  await page.getByRole("button", { name: "Start", exact: true }).click();
  await expect(page.getByTestId("freshness")).toHaveText("live frame", { timeout: 10_000 });
  const keyA = await page.getByTestId("toolbar").getAttribute("data-frame-key");
  try {
    dropFirst(); // transport drops
    await expect(page.getByTestId("connection")).not.toHaveText("Live link");
    await expect(page.getByTestId("freshness")).not.toHaveText("live frame"); // disconnect invalidates freshness
    expect((await api(page, "POST", "/api/test/publisher-fault?on=true")).status).toBe(200);
    expect((await api(page, "POST", "/api/control/restart")).status).toBe(200); // session B
    await page.waitForTimeout(1200); // B's publisher has failed several times; the cache holds B's error envelope
    releaseReconnect();
    await expect(page.getByTestId("connection")).toHaveText("Live link", { timeout: 10_000 });
    await expect(page.getByTestId("publisher-error")).toContainText("publisher failed", { timeout: 5_000 });
    expect(firstMessages[0].type).toBe("error"); // the scenario really started with a B error envelope
    expect(firstMessages[0].session_id).not.toBe(keyA!.split(":")[0]);
    await expect(page.getByTestId("freshness")).not.toHaveText("live frame");
    await expect(page.getByTestId("empty-original")).toHaveText("No frame"); // A's preview is gone
    await page.waitForTimeout(1000); // repeated B errors keep the state truthful
    await expect(page.getByTestId("freshness")).not.toHaveText("live frame");
    // recovery: B publishes successfully
    expect((await api(page, "POST", "/api/test/publisher-fault?on=false")).status).toBe(200);
    await expect(page.getByTestId("freshness")).toHaveText("live frame", { timeout: 10_000 });
    const keyB = await page.getByTestId("toolbar").getAttribute("data-frame-key");
    expect(keyB!.split(":")[0]).not.toBe(keyA!.split(":")[0]);
    await expect(page.getByTestId("publisher-error")).toHaveCount(0);
  } finally {
    releaseReconnect();
    await api(page, "POST", "/api/test/publisher-fault?on=false");
  }
});


test("reconnect: successful session B frame with delayed JPEG decode never relabels session A live (Phase 2.5)", async ({ page }) => {
  await page.addInitScript(() => {
    const orig = HTMLImageElement.prototype.decode;
    (window as any).__decodeDelayMs = 0;
    HTMLImageElement.prototype.decode = function () {
      const d = (window as any).__decodeDelayMs;
      return d ? new Promise((r) => setTimeout(r, d)).then(() => orig.call(this)) : orig.call(this);
    };
  });
  let connections = 0;
  let releaseReconnect: () => void = () => {};
  const gate = new Promise<void>((r) => { releaseReconnect = r; });
  let dropFirst: () => void = () => {};
  await page.routeWebSocket("**/ws/live", async (ws) => {
    const n = ++connections;
    if (n === 2) await gate;
    const server = ws.connectToServer();
    server.onMessage((m) => ws.send(m));
    if (n === 1) dropFirst = () => ws.close();
  });
  await page.reload();
  await page.getByRole("button", { name: "Start", exact: true }).click();
  await expect(page.getByTestId("freshness")).toHaveText("live frame", { timeout: 10_000 });
  const sessionA = (await page.getByTestId("toolbar").getAttribute("data-frame-key"))!.split(":")[0];
  dropFirst();
  await expect(page.getByTestId("freshness")).toHaveText("stale (awaiting live link)");
  expect((await api(page, "POST", "/api/control/restart")).status).toBe(200); // session B, publishing normally
  await page.evaluate(() => { (window as any).__decodeDelayMs = 2500; }); // B's first JPEGs decode slowly
  releaseReconnect();
  await expect(page.getByTestId("connection")).toHaveText("Live link", { timeout: 10_000 });
  await expect(page.getByTestId("pending")).toBeVisible({ timeout: 5_000 }); // B accepted, decode pending
  // the invariant: while B is pending, nothing of session A is rendered or labelled live
  for (let i = 0; i < 10; i++) {
    const key = (await page.getByTestId("toolbar").getAttribute("data-frame-key")) ?? "";
    const fresh = await page.getByTestId("freshness").textContent();
    expect(key.startsWith(sessionA + ":")).toBe(false);
    expect(fresh === "live frame" && key === "").toBe(false);
    await page.waitForTimeout(150);
  }
  await expect(page.getByTestId("empty-original")).toHaveText("No frame");
  await page.evaluate(() => { (window as any).__decodeDelayMs = 0; });
  // recovery: B's frame renders with real pixels and a B key
  await expect(page.getByTestId("freshness")).toHaveText("live frame", { timeout: 10_000 });
  const keyB = (await page.getByTestId("toolbar").getAttribute("data-frame-key"))!;
  expect(keyB.split(":")[0]).not.toBe(sessionA);
  const lit = await page.getByTestId("view-original").locator("canvas").evaluate((c: HTMLCanvasElement) => {
    const d = c.getContext("2d")!.getImageData(0, 0, c.width, c.height).data;
    let n = 0;
    for (let i = 0; i < d.length; i += 4) if (d[i] + d[i + 1] + d[i + 2] > 60) n++;
    return n;
  });
  expect(lit).toBeGreaterThan(1000);
});
