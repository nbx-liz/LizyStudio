import { defineConfig } from "@playwright/test";
import { E2E_JOBS_DIR, E2E_TMP_ROOT } from "./tests/e2e/helpers/temp-root";

// Flaky-test strategy (Issue #29):
// - CI retries failing tests twice before reporting red. Local runs do
//   NOT retry so flakiness is visible during development.
// - Chromium (primary) retries 2×; tablet/mobile retry 1× to cap CI
//   walltime. Override per-project via `projects[].retries` below.
// - `trace`/`video` are retained only on retry to keep artifact size
//   bounded while still providing debug context.
const CI = !!process.env.CI;

export default defineConfig({
  testDir: "tests/e2e",
  outputDir: "test-results",
  forbidOnly: CI,
  workers: 1,
  timeout: 120_000,
  retries: CI ? 2 : 0,
  // Playwright starts both servers and refuses to start if either port is busy.
  // Before any spec runs, verify the managed backend's files root.
  globalSetup: "./tests/e2e/global-setup.ts",
  snapshotPathTemplate:
    "{testDir}/__screenshots__/{projectName}/{testFilePath}/{arg}{ext}",
  expect: {
    toHaveScreenshot: {
      maxDiffPixelRatio: 0.01,
      animations: "disabled",
    },
  },
  // Always start a managed backend and Vite server. Both ports must be free.
  webServer: [
    {
      command: "uv run lizystudio --port 8501",
      env: {
        LIZYSTUDIO_FILES_ROOT: E2E_TMP_ROOT,
        LIZYSTUDIO_JOBS_DIR: E2E_JOBS_DIR,
        TMPDIR: E2E_TMP_ROOT,
      },
      url: "http://localhost:8501/api/workspace/status",
      reuseExistingServer: false,
      cwd: "..",
    },
    {
      // E2E Vite must bind :5173 or exit. A server on :5173 that responds with
      // an error would otherwise push Vite to another port while Playwright
      // keeps polling :5173.
      command: "pnpm dev --strictPort",
      url: "http://localhost:5173",
      reuseExistingServer: false,
    },
  ],
  use: {
    baseURL: "http://localhost:5173",
    screenshot: "on",
    trace: CI ? "retain-on-failure" : "off",
    video: CI ? "retain-on-failure" : "off",
    viewport: { width: 1440, height: 900 },
    // Dismiss onboarding dialog for all E2E tests
    storageState: {
      cookies: [],
      origins: [
        {
          origin: "http://localhost:5173",
          localStorage: [
            { name: "lizystudio-onboarding-completed", value: "true" },
          ],
        },
      ],
    },
  },
  projects: [
    {
      name: "chromium",
      use: { browserName: "chromium" },
    },
    {
      name: "chromium-tablet",
      retries: CI ? 1 : 0,
      use: {
        browserName: "chromium",
        viewport: { width: 768, height: 1024 },
      },
    },
    {
      name: "chromium-mobile",
      retries: CI ? 1 : 0,
      use: {
        browserName: "chromium",
        viewport: { width: 375, height: 812 },
      },
    },
  ],
});
