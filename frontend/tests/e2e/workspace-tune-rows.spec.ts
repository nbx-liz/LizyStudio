import {
  type APIRequestContext,
  expect,
  type Page,
  type Request,
  test,
} from "@playwright/test";
import * as fs from "node:fs";
import { API } from "./helpers/api";
import { e2eTmpPath } from "./helpers/temp-root";
import {
  isMobileProject,
  pollJobUntilTerminal,
  seedUiWorkspace,
} from "./helpers/workspace-ui";

const csvPath = e2eTmpPath("e2e_tune_rows.csv");
const configPath = "/api/workspace/config";
const fixed = { type: "fixed" };

function isConfigPut(req: Request): boolean {
  return req.method() === "PUT" && new URL(req.url()).pathname === configPath;
}

function row(page: Page, key: string) {
  const label = new RegExp(`^${key.replaceAll(".", "\\.")}(Modified)?$`);
  return page
    .locator('div[role="button"]')
    .filter({ has: page.getByText(label) });
}

function badge(page: Page, key: string) {
  return page.getByTestId(`search-space-row-modified-${key}`);
}

function mode(page: Page, key: string, name: "Fixed" | "Range" | "Choice") {
  return row(page, key).getByRole("radio", { name, exact: true });
}

async function storedConfig(page: Page) {
  const response = await page.request.get(`${API}/workspace/config`);
  expect(response.status()).toBe(200);
  return response.json();
}

async function putConfig(page: Page, config: Record<string, unknown>) {
  const response = await page.request.put(`${API}/workspace/config`, {
    data: config,
  });
  expect(response.status()).toBe(200);
}

async function runTune(page: Page, request: APIRequestContext) {
  const started = page.waitForResponse(
    (res) =>
      new URL(res.url()).pathname === "/api/workspace/tune" &&
      res.request().method() === "POST",
  );
  await page.getByRole("button", { name: "Tune", exact: true }).click();
  const response = await started;
  expect(response.status()).toBe(200);
  const { job_id: jobId } = await response.json();
  const terminal = await pollJobUntilTerminal(request, jobId);
  expect(terminal.status).toBe("completed");
  const job = await request.get(`${API}/jobs/${jobId}/config`);
  expect(job.ok()).toBe(true);
  return job.json();
}

async function openTune(page: Page) {
  await page.getByRole("tab", { name: "Tune", exact: true }).click();
  await expect(row(page, "learning_rate")).toBeVisible();
}

async function save(
  page: Page,
  action: () => Promise<void>,
  matches: (req: Request) => boolean,
) {
  const answer = page.waitForResponse(
    (res) => isConfigPut(res.request()) && matches(res.request()),
    { timeout: 15_000 },
  );
  await action();
  const response = await answer;
  expect(response.status()).toBe(200);
  expect(await response.finished()).toBeNull();
}

async function changeMinimum(page: Page, key: string, value: string) {
  await row(page, key).getByText(new RegExp(`^${key}$`)).click();
  const input = page.getByRole("textbox", { name: `${key} min`, exact: true });
  await save(
    page,
    async () => {
      await input.fill(value);
      await input.blur();
    },
    (req) =>
      req.postDataJSON()?.tuning?.optuna?.space?.[key]?.low === Number(value),
  );
}

async function setMode(page: Page, key: string, name: "Fixed" | "Range") {
  await save(
    page,
    () => mode(page, key, name).click(),
    (req) =>
      req.postDataJSON()?.tuning?.optuna?.space?.[key]?.type ===
      (name === "Fixed" ? "fixed" : "float"),
  );
  await expect(mode(page, key, name)).toBeChecked();
}

test.describe("Touched Tune rows (P-0123)", () => {
  test.setTimeout(180_000);

  test.beforeAll(() => {
    const rows = ["id,age,target"];
    for (let i = 0; i < 100; i += 1) {
      rows.push(`${i},${20 + (i % 50)},${i % 2}`);
    }
    fs.writeFileSync(csvPath, rows.join("\n"));
  });

  test.afterAll(() => {
    if (fs.existsSync(csvPath)) fs.unlinkSync(csvPath);
  });

  test.beforeEach(async ({ page, request }, testInfo) => {
    test.skip(isMobileProject(testInfo), "Desktop Tune controls");
    await request.post(`${API}/workspace/reset`);
    await seedUiWorkspace(page, testInfo, { csvPath });
  });

  test("only edited rows are saved and get a badge", async ({ page }) => {
    const firstSnapshot = page.waitForResponse(
      (res) =>
        new URL(res.url()).pathname === `${configPath}/tuning-snapshot` &&
        res.request().method() === "GET",
    );
    await openTune(page);
    const snapshot = await firstSnapshot;
    expect(snapshot.status()).toBe(200);
    const initial = await snapshot.json();
    expect(initial.tuning_effective.user_set_paths).toEqual([]);
    expect(initial.tuning_overrides.space ?? {}).toEqual({});

    const modified = page.getByTestId(/^search-space-row-modified-/);
    await changeMinimum(page, "learning_rate", "0.001");
    await expect(badge(page, "learning_rate")).toBeVisible();
    await expect(modified).toHaveCount(1);

    await changeMinimum(page, "max_depth", "4");
    await expect(badge(page, "learning_rate")).toBeVisible();
    await expect(badge(page, "max_depth")).toBeVisible();
    await expect(modified).toHaveCount(2);
    const { tuning } = await storedConfig(page);
    expect(Object.keys(tuning.optuna.space).sort()).toEqual([
      "learning_rate",
      "max_depth",
    ]);

    await expect(mode(page, "max_bin", "Choice")).toBeChecked();
    await setMode(page, "max_bin", "Fixed");
    await expect(badge(page, "max_bin")).toBeVisible();
    const saved = await storedConfig(page);
    expect(saved.tuning.optuna.space.max_bin).toEqual(fixed);
    await page.reload();
    await openTune(page);
    await expect(mode(page, "max_bin", "Fixed")).toBeChecked();
    await expect(badge(page, "max_bin")).toBeVisible();
  });

  test("a real Tune excludes a Fixed learning rate", async ({
    page,
    request,
  }) => {
    await openTune(page);
    await setMode(page, "learning_rate", "Fixed");
    const input = row(page, "learning_rate").getByRole("textbox");
    await save(
      page,
      async () => {
        await input.fill("0.02");
        await input.blur();
      },
      (req) => req.postDataJSON()?.model?.params?.learning_rate === 0.02,
    );
    const customButton = page
      .getByRole("button", { name: "Custom", exact: true })
      .first();
    await save(
      page,
      () => customButton.click(),
      (req) => req.postDataJSON()?.tuning?.optuna?.params?.n_trials === 10,
    );
    const custom = page.getByPlaceholder("Value").first();
    await save(
      page,
      async () => {
        await custom.fill("2");
        await custom.blur();
      },
      (req) => req.postDataJSON()?.tuning?.optuna?.params?.n_trials === 2,
    );

    const config = await runTune(page, request);
    expect(config.tuning.optuna.space).not.toHaveProperty("learning_rate");
    expect(config.model.params.learning_rate).toBe(0.02);

    await page.reload();
    await openTune(page);
    await expect(mode(page, "learning_rate", "Fixed")).toBeChecked();
  });

  test("leaving the Fixed seed untouched sends no PUT", async ({
    page,
    request,
  }) => {
    const config = await storedConfig(page);
    config.training.seed = 5;
    config.tuning = { optuna: { params: { n_trials: 2 } } };
    await putConfig(page, config);
    await page.reload();
    await openTune(page);

    const input = row(page, "seed").getByRole("textbox");
    await expect(input).toHaveValue("1120");
    // Let automatic writes from opening Tune settle before checking the blur.
    await page.waitForTimeout(800);
    const writes: Request[] = [];
    page.on("request", (req) => {
      if (isConfigPut(req)) writes.push(req);
    });
    await input.focus();
    await input.blur();
    await page.waitForTimeout(800);
    expect(writes).toHaveLength(0);
    expect((await storedConfig(page)).training.seed).toBe(5);

    const job = await runTune(page, request);
    expect(job.training.seed).toBe(5);
    expect(job.model.params).not.toHaveProperty("seed");
  });

  test("a value set back before the save has answered is stored", async ({
    page,
  }) => {
    await page.route(`**${configPath}`, async (route) => {
      if (isConfigPut(route.request())) await page.waitForTimeout(500);
      await route.continue();
    });
    await openTune(page);
    await page.waitForTimeout(1500);

    const statuses: number[] = [];
    page.on("response", (res) => {
      if (isConfigPut(res.request())) statuses.push(res.status());
    });

    const seedInput = row(page, "seed").getByRole("textbox");
    await expect(seedInput).toHaveValue("1120");
    await seedInput.fill("5");
    await seedInput.fill("1120");
    await expect.poll(() => statuses).toEqual([200, 200]);
    expect((await storedConfig(page)).model.params.seed).toBe(1120);
    await expect(seedInput).toHaveValue("1120");

    statuses.length = 0;
    await row(page, "learning_rate").getByText(/^learning_rate$/).click();
    const minimum = page.getByRole("textbox", {
      name: "learning_rate min",
      exact: true,
    });
    await expect(minimum).toHaveValue("0.0001");
    await minimum.fill("0.005");
    await minimum.fill("0.0001");
    await expect.poll(() => statuses).toEqual([200, 200]);
    const { tuning } = await storedConfig(page);
    expect(tuning.optuna.space.learning_rate.low).toBe(0.0001);
    await expect(minimum).toHaveValue("0.0001");
  });

  test("a click on the displayed Fixed boolean reaches the next job", async ({
    page,
    request,
  }) => {
    const key = "early_stopping.enabled";
    const config = await storedConfig(page);
    config.training.early_stopping.enabled = false;
    config.tuning = { optuna: { params: { n_trials: 2 } } };
    await putConfig(page, config);
    await page.reload();
    await openTune(page);

    const button = row(page, key).getByRole("button", {
      name: "True",
      exact: true,
    });
    await expect(button).toHaveAttribute("data-active", "true");
    await page.waitForTimeout(800);
    let writes = 0;
    page.on("request", (req) => {
      if (isConfigPut(req)) writes += 1;
    });
    await save(
      page,
      () => button.click(),
      (req) => req.postDataJSON()?.model?.params?.[key] === true,
    );
    await page.waitForTimeout(800);
    expect(writes).toBe(1);

    const job = await runTune(page, request);
    expect(job.model.params[key]).toBe(true);
  });

  test("rows marked through the API are shown as Fixed", async ({ page }) => {
    const config = await storedConfig(page);
    config.tuning ??= {};
    config.tuning.optuna ??= {};
    config.tuning.optuna.space = {
      learning_rate: { type: "float", low: 0.01, high: 0.1 },
      cat_smooth: fixed,
    };
    const uploaded = await page.request.post(`${API}/workspace/config/upload`, {
      multipart: {
        file: {
          name: "config.json",
          mimeType: "application/json",
          buffer: Buffer.from(JSON.stringify(config)),
        },
      },
    });
    expect(uploaded.status()).toBe(200);

    const patched = await page.request.patch(`${API}/workspace/config`, {
      data: {
        ops: [
          {
            op: "merge",
            path: "tuning.optuna.space.learning_rate",
            value: fixed,
          },
        ],
      },
    });
    expect(patched.status()).toBe(200);
    expect((await storedConfig(page)).tuning.optuna.space).toEqual({
      learning_rate: { type: "fixed", low: 0.01, high: 0.1 },
      cat_smooth: fixed,
    });

    await page.reload();
    await openTune(page);
    for (const key of ["learning_rate", "cat_smooth"]) {
      await expect(mode(page, key, "Fixed")).toBeChecked();
      await expect(badge(page, key)).toBeVisible();
    }
  });

  for (const value of [true, false]) {
    test(`Fixed owner rows decide what is shown (${value})`, async ({
      page,
    }) => {
      const config = await storedConfig(page);
      config.model.params.auto_num_leaves = value;
      config.model.params["early_stopping.enabled"] = value;
      config.tuning = {
        optuna: {
          space: { auto_num_leaves: fixed, "early_stopping.enabled": fixed },
        },
      };
      await putConfig(page, config);
      await page.reload();
      await openTune(page);

      for (const key of ["auto_num_leaves", "early_stopping.enabled"]) {
        await expect(mode(page, key, "Fixed")).toBeChecked();
        await expect(badge(page, key)).toBeVisible();
      }
      for (const key of [
        "num_leaves_ratio",
        "early_stopping.rounds",
        "validation_ratio",
        "inner_valid",
      ]) {
        await expect(row(page, key)).toHaveCount(value ? 1 : 0);
      }
      await expect(row(page, "num_leaves")).toHaveCount(value ? 0 : 1);
    });
  }

  test("a preset, Undo and Redo restore the row mode", async ({ page }) => {
    const key = "learning_rate";
    await openTune(page);
    await setMode(page, key, "Fixed");

    await page.getByRole("button", { name: "Save Preset" }).click();
    const dialog = page.getByRole("dialog");
    await dialog.getByLabel("Name").fill("fixed-rate");
    await dialog.getByRole("button", { name: /^save$/i }).click();
    await expect(page.getByText('Preset "fixed-rate" saved')).toBeVisible();
    await setMode(page, key, "Range");
    const range = (await storedConfig(page)).tuning.optuna.space[key];
    expect(range).toMatchObject({ type: "float", low: 0.0001, high: 0.01 });

    await page.getByRole("button", { name: "Load preset" }).click();
    const preset = page.getByRole("menuitem", {
      name: "fixed-rate",
      exact: true,
    });
    await save(page, () => preset.click(), (req) => {
      const space = req.postDataJSON()?.tuning?.optuna?.space;
      return space?.[key]?.type === "fixed";
    });
    await expect(mode(page, key, "Fixed")).toBeChecked();
    expect((await storedConfig(page)).tuning.optuna.space[key]).toEqual(fixed);

    for (const [button, name] of [
      ["Undo", "Range"],
      ["Undo", "Fixed"],
      ["Redo", "Range"],
      ["Redo", "Fixed"],
    ] as const) {
      const expected = name === "Fixed" ? fixed : range;
      const action = page.getByRole("button", { name: button, exact: true });
      await save(page, () => action.click(), (req) => {
        const space = req.postDataJSON()?.tuning?.optuna?.space;
        return space?.[key]?.type === expected.type;
      });
      await expect(mode(page, key, name)).toBeChecked();
      const saved = await storedConfig(page);
      expect(saved.tuning.optuna.space[key]).toEqual(expected);
    }
  });
});
