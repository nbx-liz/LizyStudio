import * as fs from "node:fs";
import * as os from "node:os";
import type { FullConfig } from "@playwright/test";
import { E2E_TMP_ROOT } from "./helpers/temp-root";

/**
 * Playwright globalSetup — env-fingerprint guard (Issue #256, P-0088).
 *
 * Why: when a developer runs ``uv run lizystudio --reload`` by hand and
 * then kicks off ``pnpm test:e2e``, Playwright's ``reuseExistingServer``
 * hits the already-listening process on port 8501 and skips its own
 * managed backend. That process uses the default ``LIZYSTUDIO_FILES_ROOT``
 * (``$HOME``). Specs can fail to find their fixtures or delete dev jobs.
 *
 * The guard rejects a temp root equal to the home directory because a reused
 * dev server would also match. It then checks ``GET /api/workspace/status``
 * before the suite starts to confirm the backend's active ``files_root``
 * matches the E2E temp root.
 */
export default async function globalSetup(
  _config: FullConfig,
): Promise<void> {
  if (E2E_TMP_ROOT === fs.realpathSync(os.homedir())) {
    throw new Error(
      "E2E env guard: the temp root equals the home directory, so the " +
        "files-root check cannot detect a reused dev server. " +
        "TMPDIR must point at a dedicated directory.",
    );
  }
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
          `E2E env guard: backend on :8501 reports files_root=${JSON.stringify(
            actual,
          )} but E2E expects ${JSON.stringify(expected)}.\n` +
            `\n` +
            `Most likely cause: a dev server is already running on :8501 with ` +
            `the default files_root (HOME). Playwright's reuseExistingServer ` +
            `picked it up and specs using files under the temp root will ` +
            `fail with PATH_NOT_FOUND.\n` +
            `\n` +
            `Fix: stop the dev server (pkill -f 'lizystudio --port 8501') and ` +
            `re-run pnpm test:e2e.`,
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
