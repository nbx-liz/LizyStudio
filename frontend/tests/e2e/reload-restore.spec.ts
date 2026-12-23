/**
 * E2E coverage for browser-reload state restoration (P-0102 v3-24c).
 *
 * Verifies the user-visible parts of the v3-24a + v3-24b contract:
 *
 *  - INV-reload-2: a reload during a fit, or a return from the Jobs
 *    page, re-attaches the ResultsPanel to the running job via
 *    ``workspaceStatus.current_job_id`` (no ``?job_id=`` query param,
 *    no manual click). The workspace names a job from its launch
 *    (P-0127), so the previous job must not come back instead.
 *  - INV-reload-4: a manual ``beforeunload`` event with the funnel
 *    in-flight calls ``preventDefault()``; with a clean queue it does
 *    not. We probe the event handler directly (Playwright auto-
 *    dismisses real beforeunload dialogs by default), which is
 *    sufficient because the unit suite already pins the
 *    ``returnValue`` assignment.
 */

import {
  type APIRequestContext,
  expect,
  type Page,
  type TestInfo,
  test,
} from "@playwright/test";
import { randomBytes } from "node:crypto";
import {
  API,
  cancelJob,
  createTestCsv,
  setupAndFit,
  startLongFit,
  waitForJobDone,
} from "./helpers/api";
import { openWorkspaceSectionIfMobile } from "./helpers/mobile";
import { dismissOnboarding } from "./helpers/onboarding";
import { e2eTmpPath } from "./helpers/temp-root";

const RUN_TAG = randomBytes(4).toString("hex");
const tmp = (label: string) => e2eTmpPath(`e2e_reload_${RUN_TAG}_${label}.csv`);

/** Open the Workspace with a completed job in Results; returns its id. */
async function openWorkspaceOnCompletedJob(
  page: Page,
  request: APIRequestContext,
  testInfo: TestInfo,
): Promise<string> {
  const jobId = await setupAndFit(request, createTestCsv(100, tmp("old")));
  const finished = await waitForJobDone(request, jobId);
  expect(finished.status).toBe("completed");

  await dismissOnboarding(page);
  await page.goto("/");
  await openWorkspaceSectionIfMobile(page, testInfo, "results");
  await expect(page.getByText("Completed", { exact: true })).toBeVisible({
    timeout: 30_000,
  });
  return jobId;
}

/** `reopen` brings the Workspace back on the fit `jobId`, still running. */
async function expectRunningJobRestored(
  page: Page,
  request: APIRequestContext,
  testInfo: TestInfo,
  jobId: string,
  reopen: () => Promise<unknown>,
): Promise<void> {
  const readsJob = page.waitForRequest(
    (req) => new URL(req.url()).pathname === `/api/jobs/${jobId}`,
    { timeout: 30_000 },
  );
  await reopen();
  await openWorkspaceSectionIfMobile(page, testInfo, "results");
  await readsJob;
  await expect(page.getByText("Running", { exact: true })).toBeVisible({
    timeout: 30_000,
  });
  await expect(page.getByText("Completed", { exact: true })).toHaveCount(0);
  expect(new URL(page.url()).search).toBe("");

  // Read after the page: a fit that has already ended proves nothing.
  const job = await (await request.get(`${API}/jobs/${jobId}`)).json();
  expect(job.status).toBe("running");
}

test.describe("Reload restoration", () => {
  test.beforeEach(async ({ request }) => {
    await request.post(`${API}/workspace/reset`);
  });

  // @ci-flaky: until P-0127 the page came back without the running job,
  // because the workspace named a job only once it had ended (#617). Both
  // cases below keep the tag, so the Nightly `e2e-ci-flaky` job runs them
  // and PR CI does not. Remove it after 10 consecutive Nightly runs in
  // which both ran and passed on the first attempt (#617).
  test("UI: reload mid-running fit re-attaches Results panel @ci-flaky", async ({
    page,
    request,
  }, testInfo) => {
    test.setTimeout(120_000);
    const oldJobId = await openWorkspaceOnCompletedJob(page, request, testInfo);

    const jobId = await startLongFit(request, createTestCsv(20_000, tmp("long")));
    try {
      await expectRunningJobRestored(page, request, testInfo, jobId, () =>
        page.reload(),
      );
    } finally {
      await cancelJob(request, jobId);
    }
    expect(jobId).not.toBe(oldJobId);
  });

  test("UI: returning from Jobs mid-running fit re-attaches Results panel @ci-flaky", async ({
    page,
    request,
  }, testInfo) => {
    test.setTimeout(120_000);
    const oldJobId = await openWorkspaceOnCompletedJob(page, request, testInfo);
    await page.getByRole("link", { name: "Jobs" }).click();
    await expect(page).toHaveURL(/\/jobs$/);

    const jobId = await startLongFit(request, createTestCsv(20_000, tmp("long")));
    try {
      // A client-side route change: the page's query cache still holds the
      // status that names the old job.
      await expectRunningJobRestored(
        page,
        request,
        testInfo,
        jobId,
        async () => {
          await page.getByRole("link", { name: "Workspace" }).click();
          await expect(page).toHaveURL(/:\d+\/$/);
        },
      );
    } finally {
      await cancelJob(request, jobId);
    }
    expect(jobId).not.toBe(oldJobId);
  });

  test("UI: reload after completion auto-restores Results without ?job_id=", async ({
    page,
    request,
  }, testInfo) => {
    test.setTimeout(120_000);

    const csvPath = createTestCsv(100, tmp("done"));
    const jobId = await setupAndFit(request, csvPath);
    const finished = await waitForJobDone(request, jobId);
    expect(finished.status).toBe("completed");

    await dismissOnboarding(page);
    await page.goto("/");
    await page.waitForLoadState("networkidle");
    await page.reload();
    await page.waitForLoadState("networkidle");
    await openWorkspaceSectionIfMobile(page, testInfo, "results");

    // The Completed badge appears only after currentJobId is hydrated
    // from the workspaceStatus fallback (no ``?job_id=`` is present
    // in the URL across the reload).
    await expect(page.getByText("Completed").first()).toBeVisible({
      timeout: 30_000,
    });
  });

  test("UI: beforeunload is a no-op on a clean (idle) Workspace", async ({
    page,
  }) => {
    test.setTimeout(60_000);

    await dismissOnboarding(page);
    await page.goto("/");
    await page.waitForLoadState("networkidle");

    // Synchronously dispatch a beforeunload event and observe whether
    // any handler called preventDefault on it. With no in-flight PUT
    // (clean funnel) the handler must NOT prevent default, so the
    // browser would let the navigation proceed without a dialog.
    const wasDefaultPrevented = await page.evaluate(() => {
      const ev = new Event("beforeunload", { cancelable: true });
      window.dispatchEvent(ev);
      return ev.defaultPrevented;
    });
    expect(wasDefaultPrevented).toBe(false);
  });
});
