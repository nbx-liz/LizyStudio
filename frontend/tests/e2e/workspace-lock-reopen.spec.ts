/**
 * P-0129 / Issue #843: a Workspace page that did not start the job follows
 * the server's lock too, and gives the controls back by itself.
 *
 * The page's own requests are counted, so "sends nothing" is a count of 0.
 */
import {
  type APIRequestContext,
  expect,
  type Page,
  test,
} from "@playwright/test";
import { type ChildProcess, spawn } from "node:child_process";
import { randomBytes } from "node:crypto";
import * as fs from "node:fs";
import * as path from "node:path";
import { API, cancelJob, createTestCsv } from "./helpers/api";
import { isMobileProject, openWorkspaceSectionIfMobile } from "./helpers/mobile";
import { dismissOnboarding } from "./helpers/onboarding";
import { E2E_TMP_ROOT, e2eTmpPath } from "./helpers/temp-root";
import { seedUiWorkspace } from "./helpers/workspace-ui";

const RUN_TAG = randomBytes(4).toString("hex");
const LOCKED_TOAST = "Config is locked while a job is running";

/** Every request of the page that could change the workspace. */
function recordWrites(page: Page): string[] {
  const writes: string[] = [];
  page.on("request", (req) => {
    const { pathname } = new URL(req.url());
    if (req.method() !== "GET" && pathname.startsWith("/api/workspace/")) {
      writes.push(`${req.method()} ${pathname}`);
    }
  });
  return writes;
}

test.describe("A reopened Workspace under a job (P-0129)", () => {
  test("UI: reload mid-fit locks the page, and the end unlocks it", async ({
    page,
    request,
  }, testInfo) => {
    test.setTimeout(120_000);
    test.skip(
      isMobileProject(testInfo),
      "The Data and Model panels are not on one screen",
    );
    await request.post(`${API}/workspace/reset`);
    const csv = createTestCsv(20_000, e2eTmpPath(`e2e_lock_${RUN_TAG}.csv`));
    // The page completes the config itself, so it owes no save later.
    await seedUiWorkspace(page, testInfo, { csvPath: csv, expectedRows: 20000 });
    // Long enough to outlast the reload; started by another client.
    const own = await (await request.get(`${API}/workspace/config`)).json();
    own.model.params.n_estimators = 6000;
    own.training.early_stopping.enabled = false;
    const fit = await request.post(`${API}/workspace/fit`, {
      data: { config: own },
    });
    expect(fit.status(), await fit.text()).toBe(200);
    const jobId = (await fit.json()).job_id as string;
    const writes = recordWrites(page);
    const folds = page.getByRole("textbox", { name: "Folds", exact: true });
    try {
      await page.reload();
      await expect(page.getByTestId("running-info-bar")).toBeVisible({
        timeout: 15_000,
      });
      await expect(folds).toBeDisabled();
      await expect(folds).toHaveValue("5");
      await expect(page.getByText(/20000 rows × \d+ columns/)).toBeVisible();
      await page.getByRole("radio", { name: "Path" }).click();
      for (const name of ["Load", "Import YAML", "Running..."]) {
        await expect(
          page.getByRole("button", { name, exact: true }),
        ).toBeDisabled();
      }
      await expect(
        page.getByRole("button", { name: "Export YAML" }),
      ).toBeEnabled();
      // Longer than one status poll.
      await page.waitForTimeout(3_000);
      expect(writes).toEqual([]);
      await expect(page.getByText(LOCKED_TOAST)).toHaveCount(0);
      const job = await (await request.get(`${API}/jobs/${jobId}`)).json();
      expect(job.status).toBe("running");
    } finally {
      await cancelJob(request, jobId);
    }

    // No reload and no click: the page notices the end.
    await expect(folds).toBeEnabled({ timeout: 15_000 });
    await expect(page.getByTestId("running-info-bar")).toHaveCount(0);
    expect(writes).toEqual([]);

    const saved = page.waitForResponse(
      (res) =>
        res.request().method() === "PUT" &&
        res.url().endsWith("/api/workspace/config"),
    );
    await folds.fill("7");
    await folds.blur();
    expect((await saved).status()).toBe(200);
    const config = await (await request.get(`${API}/workspace/config`)).json();
    expect(config.split.n_splits).toBe(7);
    // The long fit's own settings survived the reload and the lock.
    expect(config.model.params.n_estimators).toBe(6000);
    expect(writes).toEqual(["PUT /api/workspace/config"]);
  });
});

/** A server of this spec alone, so that it can be restarted. */
class OwnServer {
  static readonly port = 8611;
  static readonly api = `http://localhost:${OwnServer.port}/api`;
  private process: ChildProcess | null = null;

  constructor(private readonly jobsDir: string) {}

  async start(request: APIRequestContext): Promise<void> {
    this.process = spawn(
      "uv",
      ["run", "lizystudio", "--port", String(OwnServer.port)],
      {
        cwd: path.resolve(".."),
        // Its own process group, so `stop` ends `uv` and the server.
        detached: true,
        stdio: "ignore",
        env: {
          ...process.env,
          LIZYSTUDIO_FILES_ROOT: E2E_TMP_ROOT,
          LIZYSTUDIO_JOBS_DIR: this.jobsDir,
        },
      },
    );
    await expect
      .poll(
        () =>
          request
            .get(`${OwnServer.api}/workspace/status`)
            .then((res) => res.status())
            .catch(() => 0),
        { timeout: 60_000 },
      )
      .toBe(200);
  }

  async stop(): Promise<void> {
    const child = this.process;
    this.process = null;
    if (!child?.pid || child.exitCode !== null) return;
    const ended = new Promise((resolve) => child.once("exit", resolve));
    process.kill(-child.pid, "SIGTERM");
    await ended;
  }
}

test.describe("A paused Tune after a server restart (P-0129)", () => {
  test("UI: load the data again, resume the Tune, and it completes", async ({
    page,
    request,
  }, testInfo) => {
    test.setTimeout(240_000);
    test.skip(
      isMobileProject(testInfo),
      "The Data and Model panels are not on one screen",
    );
    const api = OwnServer.api;
    const jobsDir = fs.mkdtempSync(path.join(E2E_TMP_ROOT, "e2e_lock_jobs_"));
    const csv = createTestCsv(100, e2eTmpPath(`e2e_lock_tune_${RUN_TAG}.csv`));
    const server = new OwnServer(jobsDir);
    const status = async (jobId: string) =>
      (await (await request.get(`${api}/jobs/${jobId}`)).json()).status;
    try {
      await server.start(request);
      await request.post(`${api}/workspace/data/path`, { data: { path: csv } });
      const config = await (
        await request.get(
          `${api}/workspace/config/defaults?task=binary&target=target`,
        )
      ).json();
      config.tuning = {
        optuna: {
          params: { n_trials: 6, timeout: null },
          space: {
            learning_rate: { type: "float", low: 0.01, high: 0.3, log: true },
          },
        },
      };
      const tune = await request.post(`${api}/workspace/tune`, {
        data: { config },
      });
      expect(tune.status(), await tune.text()).toBe(200);
      const jobId = (await tune.json()).job_id as string;
      expect((await request.post(`${api}/jobs/${jobId}/pause`)).status()).toBe(
        200,
      );
      await expect.poll(() => status(jobId), { timeout: 90_000 }).toBe("paused");
      await server.stop();
      await server.start(request);

      // The page talks to this server; its WebSocket is not needed.
      const isApi = (url: URL) => url.pathname.startsWith("/api/");
      await page.route(isApi, (route) => {
        const url = new URL(route.request().url());
        return route.continue({
          url: `http://localhost:${OwnServer.port}${url.pathname}${url.search}`,
        });
      });
      await dismissOnboarding(page);
      const writes = recordWrites(page);
      await page.goto("/");
      await expect(page.getByTestId("paused-info-bar")).toBeVisible({
        timeout: 15_000,
      });
      await expect(page.getByTestId("running-info-bar")).toHaveCount(0);
      await expect(
        page.getByRole("button", { name: "Fit", exact: true }),
      ).toBeDisabled();

      await openWorkspaceSectionIfMobile(page, testInfo, "data");
      await page.getByRole("radio", { name: "Path" }).click();
      await page.getByPlaceholder("/path/to/data.csv").fill(csv);
      await page.getByRole("button", { name: "Load", exact: true }).click();
      await expect(page.getByText(/100 rows × \d+ columns/)).toBeVisible({
        timeout: 15_000,
      });

      await page.getByRole("link", { name: "Jobs" }).click();
      await page.getByRole("button", { name: "Resume paused tuning" }).click();
      await expect
        .poll(() => status(jobId), { timeout: 120_000 })
        .toBe("completed");
      // The page saved nothing: the config it could not know stayed out.
      expect(writes).toEqual(["POST /api/workspace/data/path"]);
    } finally {
      await server.stop();
      fs.rmSync(jobsDir, { recursive: true, force: true });
    }
  });
});
