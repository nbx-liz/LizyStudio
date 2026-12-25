import { expect } from "@playwright/test";
import * as fs from "node:fs";
import { e2eTmpPath } from "./temp-root";

export const API = "http://localhost:8501/api";

/**
 * Create a test CSV with the given number of rows.
 * Columns: id, age, gender, target (binary classification).
 */
export function createTestCsv(
  rows = 100,
  filename = e2eTmpPath("e2e_test_data.csv"),
): string {
  const lines = ["id,age,gender,target"];
  for (let i = 0; i < rows; i++) {
    lines.push(`${i},${20 + (i % 50)},${i % 2 === 0 ? "M" : "F"},${i % 2}`);
  }
  fs.writeFileSync(filename, lines.join("\n"));
  return filename;
}

/**
 * Create a test CSV without target column (for prediction-only inference).
 */
export function createTestCsvNoTarget(
  rows = 50,
  filename = e2eTmpPath("e2e_no_target.csv"),
): string {
  const lines = ["id,age,gender"];
  for (let i = 0; i < rows; i++) {
    lines.push(`${i},${20 + (i % 50)},${i % 2 === 0 ? "M" : "F"}`);
  }
  fs.writeFileSync(filename, lines.join("\n"));
  return filename;
}

/**
 * Upload a local file via multipart POST /workspace/data/upload.
 * Returns the raw APIResponse so callers can assert status / body
 * themselves (mirrors the negative-path tests that craft the multipart
 * payload inline).
 */
export async function uploadDataFile(
  request: import("@playwright/test").APIRequestContext,
  filePath: string,
  mimeType = "text/csv",
): Promise<import("@playwright/test").APIResponse> {
  const buffer = fs.readFileSync(filePath);
  const name = filePath.split("/").pop() ?? "upload.csv";
  return await request.post(`${API}/workspace/data/upload`, {
    multipart: {
      file: { name, mimeType, buffer },
    },
  });
}

/**
 * Load data, get defaults, save config, start fit. Returns job_id.
 * `adjust` changes the default config before it is saved.
 */
export async function setupAndFit(
  request: import("@playwright/test").APIRequestContext,
  csvPath: string,
  target = "target",
  task = "binary",
  adjust: (config: FitConfig) => void = () => {},
): Promise<string> {
  const loadRes = await request.post(`${API}/workspace/data/path`, {
    data: { path: csvPath },
  });
  expect(loadRes.status()).toBe(200);

  const defaultsRes = await request.get(
    `${API}/workspace/config/defaults?task=${task}&target=${target}`,
  );
  expect(defaultsRes.status()).toBe(200);
  const config = await defaultsRes.json();
  adjust(config);

  const putRes = await request.put(`${API}/workspace/config`, {
    data: config,
  });
  expect(putRes.status()).toBe(200);

  const fitRes = await request.post(`${API}/workspace/fit`);
  expect(fitRes.status()).toBe(200);
  const fitBody = await fitRes.json();
  return fitBody.job_id as string;
}

/** The parts of the default config that the helpers change. */
interface FitConfig {
  model: { params: Record<string, unknown> };
  training: { early_stopping: { enabled: boolean } };
}

/**
 * Start a fit that outlasts a page reload. The caller ends it with
 * `cancelJob`: running it to the end takes far longer than the test.
 */
export async function startLongFit(
  request: import("@playwright/test").APIRequestContext,
  csvPath: string,
): Promise<string> {
  return await setupAndFit(request, csvPath, "target", "binary", (config) => {
    config.model.params.n_estimators = 6000;
    config.training.early_stopping.enabled = false;
  });
}

/** Cancel a job and wait for the worker, so the next test starts clean. */
export async function cancelJob(
  request: import("@playwright/test").APIRequestContext,
  jobId: string,
): Promise<void> {
  // 400 when the job has already ended; the wait below covers both.
  await request.post(`${API}/jobs/${jobId}/cancel`);
  await waitForJobDone(request, jobId);
}

/**
 * Delete every job persisted on the current server.
 *
 * Visual-regression specs rely on this in ``beforeAll`` because the
 * Nightly ``jobs_dir`` is reused across runs; carrying jobs over from
 * an earlier session changes the Jobs-list screenshot and produces
 * spurious diffs that have nothing to do with the PR under test. The
 * helper tolerates the case where the list API itself is unavailable
 * (first-ever startup, permission issue) so a test suite can still
 * proceed and surface the underlying error on its own terms.
 */
export async function deleteAllJobs(
  request: import("@playwright/test").APIRequestContext,
): Promise<void> {
  const res = await request.get(`${API}/jobs/`);
  if (res.status() !== 200) return;
  const body = (await res.json()) as Array<{ job_id: string }>;
  for (const job of body) {
    // Cascade deletes the full H-0062 lineage subtree so deleting a
    // parent also removes its Re-tune / Resume children in one call.
    // Errors are swallowed — a concurrent delete race or a transient
    // backend glitch should not abort the cleanup loop.
    await request
      .delete(`${API}/jobs/${job.job_id}?cascade=true`)
      .catch(() => {});
  }
}

/**
 * Poll until job reaches terminal status.
 */
export async function waitForJobDone(
  request: import("@playwright/test").APIRequestContext,
  jobId: string,
  timeoutMs = 90_000,
): Promise<Record<string, unknown>> {
  const start = Date.now();
  while (Date.now() - start < timeoutMs) {
    const res = await request.get(`${API}/jobs/${jobId}`);
    expect(res.status()).toBe(200);
    const body = await res.json();
    if (
      ["completed", "failed", "cancelled"].includes(body.status as string)
    ) {
      return body as Record<string, unknown>;
    }
    await new Promise((r) => setTimeout(r, 1000));
  }
  throw new Error(`Job ${jobId} did not finish within ${timeoutMs}ms`);
}
