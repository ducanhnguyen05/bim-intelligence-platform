import { defineConfig } from "@playwright/test";

// The CP2 real-model browser demo (docs/ai/cp2-report.md): the production build in a real browser, the backend of
// bench/ai/cp2/demo-server.sh on the synthetic evaluation database, and the local Qwen3.5-9B server. Explicit only:
//   npx playwright test -c playwright.ai-demo.config.ts
// Not part of the e2e suite or CI (it needs the model server and a GPU).
export default defineConfig({
  testDir: "tests/ai-demo",
  testMatch: "*.demo.ts",
  timeout: 600_000,
  expect: { timeout: 180_000 },
  workers: 1,
  reporter: "list",
  use: {
    baseURL: "http://127.0.0.1:4173",
    viewport: { width: 1440, height: 900 },
    launchOptions: { args: ["--enable-unsafe-swiftshader", "--ignore-gpu-blocklist"] },
  },
  webServer: {
    command: "npm run build && npx vite preview --host 127.0.0.1 --port 4173 --strictPort",
    url: "http://127.0.0.1:4173",
    reuseExistingServer: true,
    timeout: 180_000,
  },
});
