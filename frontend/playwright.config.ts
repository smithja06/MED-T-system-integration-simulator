import { defineConfig } from "@playwright/test";

const port = Number(process.env.MEDT_SIM_E2E_PORT ?? 8799);
const python = process.env.MEDT_SIM_PYTHON ?? (process.platform === "win32" ? String.raw`.venv\Scripts\python.exe` : ".venv/bin/python");

/** Browser tests against the REAL backend serving the production build (run `npm run build` first). */
export default defineConfig({
  testDir: "e2e",
  timeout: 60_000,
  workers: 1,
  use: { baseURL: `http://127.0.0.1:${port}`, viewport: { width: 1600, height: 1000 } },
  webServer: {
    command: `${python} -m medt_sim --port ${port}`,
    cwd: "..",
    env: {
      PYTHONPATH: "backend", MEDT_SIM_ENABLE_TEST_HOOKS: "1", MEDT_SIM_RESULTS_DIR: "frontend/test-results/e2e-experiments",
      // constrained-run records shown by the Laboratory (Phase 5B.1 e2e); override to inspect real launcher records
      MEDT_SIM_CONSTRAINED_DIR: process.env.MEDT_SIM_E2E_CONSTRAINED_DIR ?? "frontend/test-results/e2e-constrained",
      MEDT_SIM_HARDWARE_DIR: "frontend/test-results/e2e-hardware",
      // ADR-0017: dashboard-started runs (e2e/launch.spec.ts uses local runs only; no Docker needed)
      MEDT_SIM_ALLOW_CONTAINER_LAUNCH: "1",
    },
    url: `http://127.0.0.1:${port}/api/health`,
    reuseExistingServer: false,
    timeout: 60_000,
  },
});
