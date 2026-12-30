import { rmSync, writeFileSync } from "node:fs";
import {
  type APIRequestContext,
  expect,
  type Page,
  type Request,
  type Response,
  test,
} from "@playwright/test";
import { API, deleteAllJobs, setupAndFit, waitForJobDone } from "./helpers/api";
import {
  deepGet,
  readSavedConfig,
  waitForConfigSettle,
} from "./helpers/config-reflection";
import { dismissOnboarding } from "./helpers/onboarding";
import { e2eTmpPath } from "./helpers/temp-root";
import { isMobileProject, seedUiWorkspace } from "./helpers/workspace-ui";

const CONFIG_PATH = "/api/workspace/config";
const REFIT_PATH = "/api/workspace/config/from-job";
const COLUMNS_PATH = "/api/workspace/data/columns";
const JOB_CSV = e2eTmpPath("refit_job.csv");
const OTHER_CSV = e2eTmpPath("refit_other.csv");

const folds = (page: Page) => page.getByRole("textbox", { name: "Folds" });
const learningRate = (page: Page) =>
  page.getByRole("textbox", { name: "Learning Rate", exact: true });
const target = (page: Page) =>
  page.getByRole("combobox", { name: "Target column" });
const exclude = (page: Page, column: string) =>
  page.getByTestId(`column-row-${column}`).getByRole("checkbox");
const preview = (page: Page, value: string) =>
  page
    .getByRole("region", { name: "Data region" })
    .getByRole("cell", { name: value, exact: true });

function fillCsvs() {
  const rows = Array.from({ length: 100 }, (_, i) => i);
  writeFileSync(
    JOB_CSV,
    [
      "job_signal,shared_signal,job_excluded,job_label,target",
      ...rows.map((i) =>
        [1000 + (i % 31), i % 19, i % 23, i % 2, Math.floor(i / 3) % 2].join(
          ",",
        ),
      ),
    ].join("\n"),
  );
  writeFileSync(
    OTHER_CSV,
    [
      "other_signal,shared_signal,target",
      ...rows.map((i) => `${2000 + (i % 37)},${i % 19},${i % 2}`),
    ].join("\n"),
  );
}

function recordConfigPuts(page: Page) {
  const bodies: Array<Record<string, unknown>> = [];
  page.on("request", (request) => {
    const url = new URL(request.url());
    if (request.method() === "PUT" && url.pathname === CONFIG_PATH) {
      bodies.push(request.postDataJSON());
    }
  });
  return bodies;
}

async function holdRefit(page: Page, replace: boolean) {
  let release = () => {};
  const held = new Promise<void>((resolve) => {
    release = resolve;
  });
  let intercepted = false;
  await page.route(
    (url) => url.pathname === REFIT_PATH,
    async (route) => {
      const request = route.request();
      if (
        request.method() === "POST" &&
        request.postDataJSON().replace === replace
      ) {
        intercepted = true;
        await held;
      }
      await route.continue();
    },
  );
  return {
    release,
    waitUntilHeld: () => expect.poll(() => intercepted).toBe(true),
  };
}

async function replaceWorkspace(page: Page) {
  await page.getByRole("link", { name: "Jobs", exact: true }).click();
  await page.getByRole("button", { name: "Re-fit", exact: true }).click();
  await page
    .getByRole("dialog", { name: "Replace the Workspace?" })
    .getByRole("button", { name: "Replace", exact: true })
    .click();
  await expect(
    page.getByRole("tab", { name: "Fit", exact: true }),
  ).toBeVisible();
}

async function fitFromPage(page: Page) {
  const fit = page.waitForResponse(
    (res) =>
      new URL(res.url()).pathname === "/api/workspace/fit" &&
      res.request().method() === "POST",
  );
  await page.getByRole("button", { name: "Fit", exact: true }).click();
  const response = await fit;
  expect(response.status()).toBe(200);
  return (await response.json()).job_id as string;
}

async function readJobConfig(request: APIRequestContext, jobId: string) {
  const response = await request.get(`${API}/jobs/${jobId}/config`);
  expect(response.status()).toBe(200);
  return (await response.json()) as Record<string, unknown>;
}

async function tuneIntent(request: APIRequestContext) {
  const response = await request.get(`${API}/workspace/config/tuning-snapshot`);
  expect(response.status()).toBe(200);
  const snapshot = await response.json();
  return {
    overrides: snapshot.tuning_overrides as Record<string, unknown>,
    paths: snapshot.tuning_effective.user_set_paths as string[],
  };
}

type CorrectionConfig = {
  evaluation: { metrics: string[] };
  model: { params: Record<string, unknown> };
  training: {
    early_stopping: {
      enabled: boolean;
      inner_valid: { method: string; ratio: number };
      inner_valid_explicit: boolean;
    };
  };
};

const corrections = [
  {
    name: "empty evaluation metrics",
    path: "evaluation.metrics",
    before: [],
    adjust: (cfg: CorrectionConfig) => {
      cfg.evaluation.metrics = [];
    },
    corrected: (value: unknown) => Array.isArray(value) && value.length > 0,
  },
  {
    name: "missing objective",
    path: "model.params.objective",
    before: undefined,
    adjust: (cfg: CorrectionConfig) => {
      delete cfg.model.params.objective;
    },
    corrected: (value: unknown) => value === "binary",
  },
  {
    name: "missing model metric",
    path: "model.params.metric",
    before: undefined,
    adjust: (cfg: CorrectionConfig) => {
      delete cfg.model.params.metric;
    },
    corrected: (value: unknown) =>
      Array.isArray(value) && value.includes("auc"),
  },
  {
    name: "inner validation incompatible with the split",
    path: "training.early_stopping.inner_valid.method",
    before: "time_holdout",
    adjust: (cfg: CorrectionConfig) => {
      cfg.training.early_stopping.inner_valid.method = "time_holdout";
    },
    corrected: (value: unknown) => value === "holdout",
  },
  {
    name: "missing Tune inner validation",
    path: "model.params.inner_valid",
    before: undefined,
    adjust: (cfg: CorrectionConfig) => {
      delete cfg.model.params.inner_valid;
    },
    corrected: (value: unknown) => value === "holdout",
    openTune: true,
  },
];

test.describe("P-0142 Re-fit Workspace", () => {
  test.setTimeout(120_000);

  test.beforeEach(async ({ request }, testInfo) => {
    test.skip(isMobileProject(testInfo), "Desktop Workspace coverage (#918)");
    expect((await request.post(`${API}/workspace/reset`)).status()).toBe(200);
    await deleteAllJobs(request);
    fillCsvs();
  });

  test.afterAll(() => {
    rmSync(JOB_CSV, { force: true });
    rmSync(OTHER_CSV, { force: true });
  });

  test("restores the job's data and config through reload and Fit", async ({
    page,
    request,
  }, testInfo) => {
    await seedUiWorkspace(page, testInfo, {
      csvPath: JOB_CSV,
      target: "job_label",
    });
    await waitForConfigSettle(
      request,
      (cfg) => deepGet(cfg, "data.target") === "job_label",
    );
    await exclude(page, "job_excluded").click();
    await waitForConfigSettle(request, (cfg) => {
      const excluded = deepGet(cfg, "features.exclude");
      return Array.isArray(excluded) && excluded.includes("job_excluded");
    });
    await folds(page).fill("4");
    await folds(page).blur();
    await waitForConfigSettle(
      request,
      (cfg) => deepGet(cfg, "split.n_splits") === 4,
    );
    await learningRate(page).fill("0.05");
    await learningRate(page).blur();
    await waitForConfigSettle(
      request,
      (cfg) => deepGet(cfg, "model.params.learning_rate") === 0.05,
    );
    await page.getByRole("switch", { name: "Enable feature weights" }).click();
    const addFeature = page.getByRole("combobox", { name: "Add feature" });
    await addFeature.click();
    await page
      .getByRole("option", { name: "shared_signal", exact: true })
      .click();
    await waitForConfigSettle(
      request,
      (cfg) => deepGet(cfg, "model.feature_weights.shared_signal") === 1,
    );
    const originalId = await fitFromPage(page);
    const originalJob = await waitForJobDone(request, originalId);
    expect(originalJob.status).toBe("completed");
    const originalConfig = await readJobConfig(request, originalId);

    await seedUiWorkspace(page, testInfo, { csvPath: OTHER_CSV });
    await expect(preview(page, "2000")).toBeVisible();
    await expect(page.getByTestId("column-row-other_signal")).toBeVisible();
    await folds(page).fill("6");
    await folds(page).blur();
    await waitForConfigSettle(
      request,
      (cfg) => deepGet(cfg, "split.n_splits") === 6,
    );
    await learningRate(page).fill("0.12");
    await learningRate(page).blur();
    await waitForConfigSettle(
      request,
      (cfg) => deepGet(cfg, "model.params.learning_rate") === 0.12,
    );
    await expect(learningRate(page)).toHaveValue("0.12");
    const puts = recordConfigPuts(page);

    await replaceWorkspace(page);
    const expectJobInputs = async () => {
      await expect(page.getByPlaceholder("/path/to/data.csv")).toHaveValue(
        JOB_CSV,
      );
      await expect(target(page)).toHaveText("job_label");
      await expect(preview(page, "1000")).toBeVisible();
      await expect(preview(page, "2000")).toHaveCount(0);
      await expect(exclude(page, "job_excluded")).toBeChecked();
      await expect(page.getByTestId("column-row-job_signal")).toBeVisible();
      await expect(page.getByTestId("column-row-other_signal")).toHaveCount(0);
      await expect(folds(page)).toHaveValue("4");
      await expect(learningRate(page)).toHaveValue("0.05");
      await expect(
        page.getByRole("button", { name: "Fit", exact: true }),
      ).toBeEnabled();
      await addFeature.click();
      await expect(
        page.getByRole("option", { name: "job_signal", exact: true }),
      ).toBeVisible();
      for (const name of ["other_signal", "job_label", "job_excluded"]) {
        await expect(
          page.getByRole("option", { name, exact: true }),
        ).toHaveCount(0);
      }
      await page.keyboard.press("Escape");
    };
    await expectJobInputs();
    await page.reload();
    await expectJobInputs();
    expect(puts).toHaveLength(0);

    const newId = await fitFromPage(page);
    expect(newId).not.toBe(originalId);
    expect((await waitForJobDone(request, newId)).status).toBe("completed");
    expect(await readJobConfig(request, newId)).toEqual(originalConfig);
  });

  test("feature weights wait for the job's column list", async ({
    page,
    request,
  }, testInfo) => {
    const jobId = await setupAndFit(
      request,
      JOB_CSV,
      "target",
      "binary",
      (cfg) => {
        Object.assign(cfg.model, { feature_weights: { shared_signal: 2.5 } });
      },
    );
    expect((await waitForJobDone(request, jobId)).status).toBe("completed");

    await seedUiWorkspace(page, testInfo, { csvPath: OTHER_CSV });
    const weights = page.getByRole("switch", {
      name: "Enable feature weights",
    });
    await weights.click();
    await waitForConfigSettle(
      request,
      (cfg) => deepGet(cfg, "model.feature_weights") != null,
    );
    const add = page.getByRole("combobox", { name: "Add feature" });
    await add.click();
    const oldColumn = page.getByRole("option", { name: "other_signal" });
    await expect(oldColumn).toBeVisible();
    await page.keyboard.press("Escape");

    let release = () => {};
    const held = new Promise<void>((resolve) => {
      release = resolve;
    });
    let reads = 0;
    await page.route(
      (url) => url.pathname === COLUMNS_PATH && !url.search,
      async (route) => {
        if (route.request().method() === "GET") {
          reads += 1;
          await held;
        }
        await route.continue();
      },
    );
    try {
      await replaceWorkspace(page);
      await expect.poll(() => reads).toBeGreaterThan(0);
      await expect(weights).toBeChecked();
      const row = page
        .getByRole("button", { name: "Remove shared_signal" })
        .locator("..");
      await expect(row.getByRole("textbox")).toHaveValue("2.5");
      await expect(add).toHaveCount(0);
    } finally {
      release();
    }
    await add.click();
    const jobColumn = page.getByRole("option", { name: "job_signal" });
    await expect(jobColumn).toBeVisible();
    await expect(oldColumn).toHaveCount(0);

    await page.reload();
    await add.click();
    await expect(jobColumn).toBeVisible();
    await expect(oldColumn).toHaveCount(0);
  });

  for (const replace of [false, true]) {
    test(
      replace
        ? "browser Back waits for a sent Replace"
        : "the Workspace link waits for a sent Re-fit",
      async ({ page, request }, testInfo) => {
        await seedUiWorkspace(page, testInfo, {
          csvPath: JOB_CSV,
          target: "job_label",
        });
        await folds(page).fill("3");
        await folds(page).blur();
        await waitForConfigSettle(
          request,
          (cfg) => deepGet(cfg, "split.n_splits") === 3,
        );
        const jobId = await fitFromPage(page);
        expect((await waitForJobDone(request, jobId)).status).toBe("completed");

        if (replace) {
          await seedUiWorkspace(page, testInfo, { csvPath: OTHER_CSV });
          await expect(
            page.getByTestId("column-row-other_signal"),
          ).toBeVisible();
          await page.getByRole("link", { name: "Jobs", exact: true }).click();
        } else {
          const reset = await request.post(`${API}/workspace/reset`);
          expect(reset.status()).toBe(200);
          await page.goto("/jobs");
        }

        const puts = recordConfigPuts(page);
        const { release, waitUntilHeld } = await holdRefit(page, replace);
        try {
          await page
            .getByRole("button", { name: "Re-fit", exact: true })
            .click();
          if (replace) {
            await page
              .getByRole("dialog", { name: "Replace the Workspace?" })
              .getByRole("button", { name: "Replace", exact: true })
              .click();
          }
          await waitUntilHeld();

          if (replace) {
            await page.goBack();
          } else {
            await page
              .getByRole("link", { name: "Workspace", exact: true })
              .click();
          }
          await expect(
            page.getByRole("status").filter({
              hasText: "Loading the job into the Workspace...",
            }),
          ).toBeVisible();
          await expect(
            page.getByRole("tab", { name: "Fit", exact: true }),
          ).toHaveCount(0);
        } finally {
          release();
        }

        await expect(page.getByPlaceholder("/path/to/data.csv")).toHaveValue(
          JOB_CSV,
        );
        await expect(target(page)).toHaveText("job_label");
        await expect(folds(page)).toHaveValue("3");
        await expect(page.getByTestId("column-row-job_signal")).toBeVisible();
        await expect(
          page.getByTestId("column-row-other_signal"),
        ).toHaveCount(0);
        expect(puts).toHaveLength(0);
      },
    );
  }

  test("drops an unsent Re-fit when another job is selected", async ({
    page,
    request,
  }, testInfo) => {
    let refitPosts = 0;
    page.on("request", (req) => {
      const url = new URL(req.url());
      if (req.method() === "POST" && url.pathname === REFIT_PATH) {
        refitPosts += 1;
      }
    });

    const first = await setupAndFit(request, JOB_CSV);
    expect((await waitForJobDone(request, first)).status).toBe("completed");
    const second = await setupAndFit(request, OTHER_CSV);
    expect((await waitForJobDone(request, second)).status).toBe("completed");
    await seedUiWorkspace(page, testInfo, { csvPath: OTHER_CSV });

    const editedFolds = 6;
    const isFoldsPut = (req: Request) =>
      req.method() === "PUT" &&
      new URL(req.url()).pathname === CONFIG_PATH &&
      deepGet(req.postDataJSON(), "split.n_splits") === editedFolds;
    let release = () => {};
    const held = new Promise<void>((resolve) => {
      release = resolve;
    });
    let intercepted = false;
    await page.route(
      (url) => url.pathname === CONFIG_PATH,
      async (route) => {
        if (isFoldsPut(route.request())) {
          intercepted = true;
          await held;
        }
        await route.continue();
      },
    );

    const secondJob = page.getByRole("heading", { name: /^Fit\s*#2\b/ });
    let answer: Promise<Response>;
    try {
      await folds(page).fill(String(editedFolds));
      await folds(page).blur();
      await expect.poll(() => intercepted).toBe(true);

      await page.getByRole("link", { name: "Jobs", exact: true }).click();
      await page.getByRole("button", { name: /^✓ #1\b/ }).click();
      await expect(
        page.getByRole("heading", { name: /^Fit\s*#1\b/ }),
      ).toBeVisible();
      const refit = page.getByRole("button", { name: "Re-fit", exact: true });
      await refit.click();
      await expect(refit).toBeDisabled();
      await page.getByRole("button", { name: /^✓ #2\b/ }).click();
      await expect(secondJob).toBeVisible();
      expect(refitPosts).toBe(0);
      answer = page.waitForResponse((res) => isFoldsPut(res.request()));
    } finally {
      release();
    }

    const response = await answer;
    expect(response.status()).toBe(200);
    expect(await response.finished()).toBeNull();
    await waitForConfigSettle(
      request,
      (cfg) => deepGet(cfg, "split.n_splits") === editedFolds,
    );
    await expect(secondJob).toBeVisible();
    await expect(page).toHaveURL("/jobs");
    expect(refitPosts).toBe(0);
  });

  test("keeps the selected job when a sent Re-fit finishes", async ({
    page,
    request,
  }) => {
    const first = await setupAndFit(request, JOB_CSV);
    expect((await waitForJobDone(request, first)).status).toBe("completed");
    const second = await setupAndFit(request, OTHER_CSV);
    expect((await waitForJobDone(request, second)).status).toBe("completed");
    const reset = await request.post(`${API}/workspace/reset`);
    expect(reset.status()).toBe(200);

    await dismissOnboarding(page);
    await page.goto("/jobs");
    await page.getByRole("button", { name: /^✓ #1\b/ }).click();
    await expect(
      page.getByRole("heading", { name: /^Fit\s*#1\b/ }),
    ).toBeVisible();

    const secondJob = page.getByRole("heading", { name: /^Fit\s*#2\b/ });
    const { release, waitUntilHeld } = await holdRefit(page, false);
    let answer: Promise<Response>;
    try {
      await page.getByRole("button", { name: "Re-fit", exact: true }).click();
      await waitUntilHeld();
      await page.getByRole("button", { name: /^✓ #2\b/ }).click();
      await expect(secondJob).toBeVisible();
      answer = page.waitForResponse(
        (res) =>
          new URL(res.url()).pathname === REFIT_PATH &&
          res.request().method() === "POST",
      );
    } finally {
      release();
    }

    const response = await answer;
    expect(response.status()).toBe(200);
    await response.finished();
    expect(deepGet(await readSavedConfig(request), "data.path")).toBe(JOB_CSV);
    await expect(page).toHaveURL("/jobs");
    await expect(secondJob).toBeVisible();
  });

  for (const correction of corrections) {
    test(`preserves Tune intent while correcting ${correction.name}`, async ({
      page,
      request,
    }, testInfo) => {
      const jobId = await setupAndFit(
        request,
        JOB_CSV,
        "target",
        "binary",
        (cfg) => {
          const config = cfg as CorrectionConfig;
          config.evaluation = { metrics: ["auc"] };
          Object.assign(config.model.params, {
            objective: "binary",
            metric: ["auc"],
            inner_valid: "holdout",
          });
          Object.assign(config.training.early_stopping, {
            inner_valid: { method: "holdout", ratio: 0.2 },
            inner_valid_explicit: false,
          });
          correction.adjust(config);
        },
      );
      const job = await waitForJobDone(request, jobId);
      expect(["completed", "failed"]).toContain(job.status);
      const jobConfig = await readJobConfig(request, jobId);
      expect(deepGet(jobConfig, correction.path)).toEqual(correction.before);

      await seedUiWorkspace(page, testInfo, { csvPath: OTHER_CSV });
      const override = { n_trials: 7, evaluation_metrics: null };
      const response = await request.put(
        `${API}/workspace/config/tuning-overrides`,
        { data: override },
      );
      expect(response.status()).toBe(200);
      const before = await tuneIntent(request);
      expect(before.overrides).toMatchObject(override);
      expect(before.paths).toEqual(
        expect.arrayContaining(["n_trials", "evaluation_metrics"]),
      );
      const puts = recordConfigPuts(page);

      await replaceWorkspace(page);
      if (correction.openTune) {
        await page.getByRole("tab", { name: "Tune", exact: true }).click();
      }
      await waitForConfigSettle(
        request,
        (cfg) =>
          deepGet(cfg, "data.path") === JOB_CSV &&
          correction.corrected(deepGet(cfg, correction.path)),
        { timeoutMs: 15_000 },
      );
      await expect.poll(() => puts.length).toBeGreaterThan(0);
      expect(puts.filter((body) => "tuning" in body)).toHaveLength(0);
      expect(await tuneIntent(request)).toEqual(before);
    });
  }
});
