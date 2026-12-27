import { expect, type Page, test } from "@playwright/test";
import * as fs from "node:fs";
import { API } from "./helpers/api";
import { dismissOnboarding } from "./helpers/onboarding";
import { e2eTmpPath } from "./helpers/temp-root";
import {
  isMobileProject,
  pollJobUntilTerminal,
  seedUiWorkspace,
  selectTuneTrialPreset,
} from "./helpers/workspace-ui";

const csvPath = e2eTmpPath("e2e_tune_export_import.csv");

async function importFile(
  page: Page,
  file: string | { name: string; mimeType: string; buffer: Buffer },
) {
  const chooser = page.waitForEvent("filechooser");
  await page.getByRole("button", { name: "Import YAML" }).click();
  await (await chooser).setFiles(file);
}

async function startTune(page: Page): Promise<string> {
  const response = page.waitForResponse(
    (res) =>
      new URL(res.url()).pathname === "/api/workspace/tune" &&
      res.request().method() === "POST",
  );
  await page.getByRole("button", { name: "Tune", exact: true }).click();
  const res = await response;
  expect(res.status()).toBe(200);
  return (await res.json()).job_id;
}

test.describe("Tune export and import (P-0139)", () => {
  test.setTimeout(180_000);
  test.beforeAll(() => {
    fs.writeFileSync(
      csvPath,
      ["id,age,target", ...Array.from({ length: 100 }, (_, i) => `${i},${20 + (i % 10)},${i % 2}`)].join("\n"),
    );
  });
  test.afterAll(() => {
    fs.unlinkSync(csvPath);
  });
  test.beforeEach(async ({ request }, testInfo) => {
    test.skip(isMobileProject(testInfo), "Desktop Tune controls");
    await request.post(`${API}/workspace/reset`);
  });

  test("the exported trials survive import and reach the Tune job", async ({
    page,
    request,
  }, testInfo) => {
    await seedUiWorkspace(page, testInfo, { csvPath });
    await page.getByRole("tab", { name: "Tune", exact: true }).click();
    await selectTuneTrialPreset(page, 10);
    const download = page.waitForEvent("download");
    await page.getByRole("button", { name: "Export YAML" }).click();
    const exported = await download;
    const path = e2eTmpPath("e2e_exported_tune.yaml");
    await exported.saveAs(path);

    await selectTuneTrialPreset(page, 100);
    try {
      await importFile(page, path);
    } finally {
      fs.unlinkSync(path);
    }
    await expect(page.getByText("Config imported", { exact: true })).toBeVisible();
    await expect(page.getByRole("button", { name: "10", exact: true })).toHaveClass(/bg-primary/);
    const jobId = await startTune(page);
    const job = await request.get(`${API}/jobs/${jobId}/config`);
    expect(job.ok()).toBe(true);
    expect((await job.json()).tuning.optuna.params.n_trials).toBe(10);
    expect((await pollJobUntilTerminal(request, jobId)).status).toBe("completed");
  });

  test("unused settings are named before data and during the Tune auto-reset", async ({
    page,
    request,
  }, testInfo) => {
    const response = await request.get(`${API}/workspace/config/defaults?task=binary&target=target`);
    expect(response.ok()).toBe(true);
    const config = await response.json();
    delete config.model.params.inner_valid;
    config.tuning = {
      optuna: { params: { n_trials: 2 } },
      model_params: {},
    };
    const file = {
      name: "unused.json",
      mimeType: "application/json",
      buffer: Buffer.from(JSON.stringify(config)),
    };
    await dismissOnboarding(page);
    await page.goto("/");
    await importFile(page, file);
    const toast = page.getByText("Config imported. Not used: tuning.model_params", { exact: true });
    await expect(toast).toBeVisible();
    await seedUiWorkspace(page, testInfo, { csvPath });
    await page.getByRole("tab", { name: "Tune", exact: true }).click();
    await expect(toast).toBeHidden();
    await expect.poll(async () => (await (await request.get(`${API}/workspace/config`)).json()).model.params.inner_valid).toBe("holdout");

    // The imported config omits the inner-valid method. Observe the real
    // reconciliation PUT after upload, then require the warning toast.
    const correction = page.waitForResponse(
      (res) =>
        new URL(res.url()).pathname === "/api/workspace/config" &&
        res.request().method() === "PUT" &&
        res.request().postDataJSON()?.model?.params?.inner_valid === "holdout",
    );
    await importFile(page, file);
    await expect(toast).toBeVisible();
    expect((await correction).status()).toBe(200);
    const jobId = await startTune(page);
    const job = await request.get(`${API}/jobs/${jobId}/config`);
    expect((await job.json()).tuning.optuna.params.n_trials).toBe(2);
    expect((await pollJobUntilTerminal(request, jobId)).status).toBe("completed");
  });
});
