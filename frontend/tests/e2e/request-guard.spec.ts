import * as path from "node:path";
import { expect, test } from "@playwright/test";
import {
  API,
  createTestCsv,
  deleteAllJobs,
  setupAndFit,
  waitForJobDone,
} from "./helpers/api";
import { dismissOnboarding } from "./helpers/onboarding";
import { E2E_TMP_ROOT, e2eTmpPath } from "./helpers/temp-root";

test("cross-origin workspace form is refused", async ({ page, request }) => {
  expect((await request.post(`${API}/workspace/reset`)).ok()).toBe(true);
  const csvPath = createTestCsv(10, e2eTmpPath("request-guard-refused.csv"));
  const loaded = await request.post(`${API}/workspace/data/path`, {
    data: { path: csvPath },
  });
  expect((await loaded.json()).data_ref.shape).toEqual([10, 4]);
  await page.route("http://evil.example/**", (route) =>
    route.fulfill({
      contentType: "text/html",
      body: '<form method="post" action="http://localhost:8501/api/workspace/reset"><button>Reset</button></form>',
    }),
  );
  await page.goto("http://evil.example/");
  const responsePromise = page.waitForResponse(
    (response) =>
      response.url() === `${API}/workspace/reset` &&
      response.request().method() === "POST",
  );
  await page.getByRole("button", { name: "Reset" }).click();
  const response = await responsePromise;
  expect(response.status()).toBe(403);
  expect((await response.json()).code).toBe("ORIGIN_NOT_ALLOWED");
  const status = await request.get(`${API}/workspace/status`);
  expect((await status.json()).has_data).toBe(true);
});

test("same-origin workspace form remains available", async ({ page, request }) => {
  expect((await request.post(`${API}/workspace/reset`)).ok()).toBe(true);
  const csvPath = createTestCsv(10, e2eTmpPath("request-guard-control.csv"));
  const loaded = await request.post(`${API}/workspace/data/path`, {
    data: { path: csvPath },
  });
  expect((await loaded.json()).data_ref.shape).toEqual([10, 4]);

  const controlPage = "http://localhost:8501/request-guard-control";
  await page.route(controlPage, (route) =>
    route.fulfill({
      contentType: "text/html",
      body: '<form method="post" action="/api/workspace/reset"><button>Reset</button></form>',
    }),
  );
  await page.goto(controlPage);
  const responsePromise = page.waitForResponse(
    (response) =>
      response.url() === `${API}/workspace/reset` &&
      response.request().method() === "POST",
  );
  await page.getByRole("button", { name: "Reset" }).click();
  const response = await responsePromise;
  expect(response.status()).toBe(200);
  expect(await response.json()).toEqual({ status: "ok" });
  const status = await request.get(`${API}/workspace/status`);
  expect((await status.json()).has_data).toBe(false);
});

test("export refusal shows the server message", async ({ page, request }) => {
  test.setTimeout(120_000);
  expect((await request.post(`${API}/workspace/reset`)).ok()).toBe(true);
  await deleteAllJobs(request);
  const csv = createTestCsv(100, e2eTmpPath("request-guard-export.csv"));
  const jobId = await setupAndFit(request, csv);
  expect((await waitForJobDone(request, jobId)).status).toBe("completed");
  await dismissOnboarding(page);
  await page.goto("/jobs");
  await expect(
    page.getByRole("heading", { name: /^Fit\s*#1\b/ }),
  ).toBeVisible({ timeout: 15_000 });
  await page.getByRole("button", { name: "Export", exact: true }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog).toBeVisible();
  await dialog
    .getByRole("textbox")
    .first()
    .fill(path.join(E2E_TMP_ROOT, "..", `export-${jobId}`));
  const responsePromise = page.waitForResponse(
    (response) =>
      response.url().includes(`/api/jobs/${jobId}/export`) &&
      response.request().method() === "POST",
  );
  await dialog.getByRole("button", { name: "Export", exact: true }).click();
  const response = await responsePromise;
  expect(response.status()).toBe(400);
  const body = await response.json();
  expect(body.error.code).toBe("PATH_NOT_FOUND");
  await expect(page.getByText(body.error.message, { exact: true })).toBeVisible();
  await dialog
    .getByRole("textbox")
    .first()
    .fill(e2eTmpPath(`export-${jobId}`));
  const controlPromise = page.waitForResponse(
    (reply) =>
      reply.url().includes(`/api/jobs/${jobId}/export`) &&
      reply.request().method() === "POST",
  );
  await dialog.getByRole("button", { name: "Export", exact: true }).click();
  expect((await controlPromise).status()).toBe(200);
  await expect(dialog).not.toBeVisible();
});
