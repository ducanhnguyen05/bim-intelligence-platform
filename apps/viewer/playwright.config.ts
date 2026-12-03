import { defineConfig } from "@playwright/test";

// End-to-end tests run against the production build (vite preview), like a user would get it.
const PORT = 4173;
// E2E_BASE_URL: test a running deployment instead (the Compose stack in CI: https://localhost:8443, with its
// self-signed certificate). Nothing is started then, and the backend must allow sign-up.
const external = process.env.E2E_BASE_URL;

export default defineConfig({
  testDir: "tests/e2e",
  timeout: 60_000,
  expect: { timeout: 15_000 },
  fullyParallel: false,
  workers: 1, // software WebGL in CI/VMs: keep one browser at a time for stable timings
  retries: process.env.CI ? 1 : 0,
  // "github": failures also become annotations on the CI run (readable without the job log).
  reporter: process.env.CI ? [["list"], ["github"], ["html", { open: "never" }]] : "list",
  use: {
    baseURL: external ?? `http://127.0.0.1:${PORT}`,
    ignoreHTTPSErrors: Boolean(external),
    viewport: { width: 1280, height: 800 },
    launchOptions: { args: ["--enable-unsafe-swiftshader", "--ignore-gpu-blocklist"] },
    trace: "retain-on-failure",
  },
  webServer: external ? [] : [
    {
      command: `npm run build && npx vite preview --host 127.0.0.1 --port ${PORT} --strictPort`,
      url: `http://127.0.0.1:${PORT}`,
      reuseExistingServer: !process.env.CI,
      timeout: 180_000,
    },
    // Backend (Django + ingestion worker) on a freshly emptied *_e2e database. Needs PostgreSQL and the
    // backend's Python environment (see backend/README.md). The viewer proxies /api to it.
    {
      command: "bash ../../backend/scripts/e2e-server.sh",
      url: "http://127.0.0.1:8000/api/health",
      reuseExistingServer: false,
      timeout: 120_000,
      stdout: "ignore",
      stderr: "pipe",
    },
  ],
});
