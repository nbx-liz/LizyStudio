import { spawn } from "node:child_process";
import { once } from "node:events";
import * as fs from "node:fs";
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
import { OwnServer } from "./helpers/own-server";
import { E2E_TMP_ROOT, e2eTmpPath } from "./helpers/temp-root";

test("the served page receives job progress on port 9000", async ({
  page,
  request,
}) => {
  test.setTimeout(240_000);
  const jobsDir = fs.mkdtempSync(path.join(E2E_TMP_ROOT, "guard_jobs_"));
  const server = new OwnServer(9000, jobsDir);
  let jobId: string | undefined;
  const frames: Array<{ url: string; type: string; job_id?: string }> = [];
  page.on("websocket", (socket) => {
    if (!socket.url().startsWith("ws://localhost:9000/ws/jobs/")) return;
    socket.on("framereceived", ({ payload }) => {
      const frame = JSON.parse(payload.toString());
      frames.push({ url: socket.url(), type: frame.type, job_id: frame.job_id });
    });
  });
  try {
    await server.start(request);
    const csv = createTestCsv(20_000, path.join(jobsDir, "data.csv"));
    const loaded = await request.post(`${server.api}/workspace/data/path`, {
      data: { path: csv },
    });
    expect(loaded.status()).toBe(200);
    expect((await loaded.json()).data_ref.shape).toEqual([20_000, 4]);
    const defaults = await request.get(
      `${server.api}/workspace/config/defaults?task=binary&target=target`,
    );
    expect(defaults.status()).toBe(200);
    const config = await defaults.json();
    config.model.params.n_estimators = 6000;
    config.training.early_stopping.enabled = false;
    const saved = await request.put(`${server.api}/workspace/config`, {
      data: config,
    });
    expect(saved.status()).toBe(200);
    await dismissOnboarding(page);
    await page.goto(`${server.url}/`);
    const fit = await request.post(`${server.api}/workspace/fit`, {
      data: { config },
    });
    expect(fit.status(), await fit.text()).toBe(200);
    jobId = (await fit.json()).job_id as string;
    // Select the running job on the real Jobs page, including mobile layouts.
    await page.goto(`${server.url}/jobs`);
    await expect
      .poll(
        () =>
          frames.some(
            (frame) =>
              frame.url === `ws://localhost:9000/ws/jobs/${jobId}/progress` &&
              frame.type === "progress" &&
              (frame.job_id === undefined || frame.job_id === jobId),
          ),
        { timeout: 90_000 },
      )
      .toBe(true);
  } finally {
    try {
      if (jobId !== undefined) {
        await request.post(`${server.api}/jobs/${jobId}/cancel`);
        await expect
          .poll(
            async () => {
              const job = await request.get(`${server.api}/jobs/${jobId}`);
              expect(job.status()).toBe(200);
              return (await job.json()).status;
            },
            { timeout: 90_000 },
          )
          .toMatch(/^(completed|failed|cancelled)$/);
      }
    } finally {
      await server.stop();
      fs.rmSync(jobsDir, { recursive: true, force: true });
    }
  }
});

test("a Vite page at 127.0.0.1 can reset its workspace", async ({
  page,
  request,
}) => {
  expect((await request.post(`${API}/workspace/reset`)).ok()).toBe(true);
  const csv = createTestCsv(10, e2eTmpPath("request-guard-vite.csv"));
  const loaded = await request.post(`${API}/workspace/data/path`, {
    data: { path: csv },
  });
  expect(loaded.status()).toBe(200);
  expect((await loaded.json()).data_ref.shape).toEqual([10, 4]);
  // The managed Vite server may bind only to IPv6 localhost.
  const host = "127.0.0.1";
  const port = "5174";
  const url = `http://${host}:${port}/`;
  const vite = spawn(
    "pnpm",
    ["exec", "vite", "--host", host, "--port", port, "--strictPort"],
    { detached: true, stdio: "ignore" },
  );
  try {
    await once(vite, "spawn");
    await expect
      .poll(
        () =>
          request
            .get(url)
            .then((res) => res.status())
            .catch(() => 0),
        { timeout: 60_000 },
      )
      .toBe(200);
    await dismissOnboarding(page);
    await page.goto(url);
    const response = await page.evaluate(async () => {
      const reply = await fetch("/api/workspace/reset", { method: "POST" });
      return { status: reply.status, body: await reply.json() };
    });
    expect(response.status).toBe(200);
    expect(response.body).toEqual({ status: "ok" });
    const status = await request.get(`${API}/workspace/status`);
    expect((await status.json()).has_data).toBe(false);
  } finally {
    if (vite.pid && vite.exitCode === null && vite.signalCode === null) {
      const ended = once(vite, "exit");
      process.kill(-vite.pid, "SIGTERM");
      await ended;
    }
  }
});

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
