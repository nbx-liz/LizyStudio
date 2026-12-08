import type { FullConfig } from "@playwright/test";
import { E2E_TMP_ROOT } from "./helpers/temp-root";

/**
 * Check the managed backend's configuration before any spec runs.
 * GET /api/workspace/status must report the E2E temp root as its files root.
 */
export default async function globalSetup(
  _config: FullConfig,
): Promise<void> {
  const expected = E2E_TMP_ROOT;
  const statusUrl = "http://localhost:8501/api/workspace/status";

  // Give the webServer block a brief window to start its managed backend
  // before we probe; if it's already up, this resolves on the first try.
  const deadline = Date.now() + 30_000;
  let lastError: unknown = null;
  while (Date.now() < deadline) {
    try {
      const res = await fetch(statusUrl);
      if (!res.ok) {
        // Use the "E2E env guard:" prefix so the catch re-throws
        // immediately instead of retrying a genuine 4xx/5xx until the
        // 30s deadline. Retries are only useful while the backend is
        // coming up (connect/ECONNREFUSED), not when it is actively
        // saying "no".
        throw new Error(
          `E2E env guard: /api/workspace/status returned HTTP ${res.status}. ` +
            `The backend is reachable but rejecting the status probe — ` +
            `fix the backend before re-running tests.`,
        );
      }
      const body = (await res.json()) as { files_root?: string };
      const actual = body.files_root;
      if (!actual) {
        throw new Error(
          `E2E env guard: /api/workspace/status did not return files_root. ` +
            `Regenerate the OpenAPI schema and restart the backend.`,
        );
      }
      if (actual !== expected) {
        throw new Error(
          `E2E env guard: the managed backend on :8501 reports files_root=${JSON.stringify(
            actual,
          )}, but its files root must be the E2E temp root ${JSON.stringify(
            expected,
          )}. Check LIZYSTUDIO_FILES_ROOT in playwright.config.ts.`,
        );
      }
      return;
    } catch (err) {
      lastError = err;
      // If it's our explicit guard error (mismatch, missing field, or
      // non-OK HTTP), do not retry — re-throw now.
      if (err instanceof Error && err.message.startsWith("E2E env guard:")) {
        throw err;
      }
      await new Promise((r) => setTimeout(r, 500));
    }
  }
  const suffix =
    lastError instanceof Error
      ? `${lastError.message}\n${lastError.stack ?? ""}`
      : String(lastError);
  throw new Error(
    `E2E env guard: backend on :8501 was not reachable within 30s. ` +
      `Last error: ${suffix}`,
  );
}
