import { expect, test } from "@playwright/test";
import * as fs from "node:fs";
import { API } from "./helpers/api";
import { deepGet, readSavedConfig } from "./helpers/config-reflection";
import { e2eTmpPath } from "./helpers/temp-root";
import {
  isMobileProject,
  pollJobUntilTerminal,
  seedUiWorkspace,
  selectTuneTrialPreset,
} from "./helpers/workspace-ui";

const CSV_PATH = e2eTmpPath("e2e_tune_default_metric.csv");

test.beforeAll(() => {
  const rows = Array.from({ length: 100 }, (_, i) =>
    [i, i % 17, i * 2 + 1].join(","),
  );
  fs.writeFileSync(CSV_PATH, ["id,x,target", ...rows].join("\n"));
});

test.afterAll(() => {
  if (fs.existsSync(CSV_PATH)) fs.unlinkSync(CSV_PATH);
});

test("untouched Tune uses rmse", async ({ page, request }, testInfo) => {
  test.skip(isMobileProject(testInfo), "Requires the desktop workspace layout");
  test.setTimeout(150_000);

  const reset = await request.post(`${API}/workspace/reset`);
  expect(reset.ok()).toBe(true);
  await seedUiWorkspace(page, testInfo, { csvPath: CSV_PATH });

  const evaluation = page.getByRole("region", { name: "Evaluation" });
  const mae = evaluation.getByRole("button", { name: "mae", exact: true });
  if ((await mae.getAttribute("aria-pressed")) === "false") await mae.click();
  await expect(mae).toHaveAttribute("aria-pressed", "true");
  const selected = evaluation.getByRole("button", { pressed: true });
  for (const name of await selected.allTextContents()) {
    if (name === "mae") continue;
    const metric = evaluation.getByRole("button", { name, exact: true });
    await metric.click();
    await expect(metric).toHaveAttribute("aria-pressed", "false");
  }
  await expect
    .poll(async () => {
      const config = await readSavedConfig(request);
      return deepGet(config, "evaluation.metrics");
    })
    .toEqual(["mae"]);

  await page.getByRole("tab", { name: "Tune", exact: true }).click();
  const rmse = evaluation.getByRole("radio", { name: "rmse", exact: true });
  await expect(rmse).toBeEnabled();
  await expect(rmse).toBeChecked();
  const additional = evaluation
    .getByText("Additional Metrics", { exact: true })
    .locator("xpath=..");
  await expect(additional).toBeVisible();
  await expect(
    additional.locator("[data-slot='badge'][data-variant='default']"),
  ).toHaveCount(0);

  await selectTuneTrialPreset(page, 10);
  const started = page.waitForResponse(
    (response) =>
      new URL(response.url()).pathname === "/api/workspace/tune" &&
      response.request().method() === "POST",
    { timeout: 30_000 },
  );
  await page.getByRole("button", { name: "Tune", exact: true }).click();
  const response = await started;
  expect(response.status()).toBe(200);
  const { job_id: jobId } = (await response.json()) as { job_id: string };
  const job = await pollJobUntilTerminal(request, jobId);
  expect(job.status).toBe("completed");
  expect(job.tune_result).toMatchObject({
    metric_name: "rmse",
    direction: "minimize",
  });
});
