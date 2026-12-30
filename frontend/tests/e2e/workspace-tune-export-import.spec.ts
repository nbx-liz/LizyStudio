import { expect, type Page, type Request, test } from "@playwright/test";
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
    // Choosing the target writes the task defaults, so the imported trials do not stay.
    await selectTuneTrialPreset(page, 10);
    const jobId = await startTune(page);
    const job = await request.get(`${API}/jobs/${jobId}/config`);
    expect((await job.json()).tuning.optuna.params.n_trials).toBe(10);
    expect((await pollJobUntilTerminal(request, jobId)).status).toBe("completed");
    await expect(page.getByRole("button", { name: "Import YAML" })).toBeEnabled();
    await page.getByRole("tab", { name: "Tune", exact: true }).click();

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
  });

  test("legacy preset names unused settings during the Tune auto-reset", async ({
    page,
    request,
  }, testInfo) => {
    await seedUiWorkspace(page, testInfo, { csvPath });
    const config = await (await request.get(`${API}/workspace/config`)).json();
    delete config.model.params.inner_valid;
    delete config.data;
    delete config.features;
    config.tuning = { optuna: { params: { n_trials: 2 } }, model_params: {} };
    await page.evaluate((config) => {
      const key = "lizystudio-config-presets";
      const presets = JSON.parse(localStorage.getItem(key) ?? "[]");
      presets.push({
        name: "legacy-unused",
        config,
        createdAt: new Date().toISOString(),
      });
      localStorage.setItem(key, JSON.stringify(presets));
    }, config);
    await page.reload();
    await page.waitForLoadState("networkidle");
    await page.getByRole("tab", { name: "Tune", exact: true }).click();
    await expect
      .poll(
        async () =>
          (await (await request.get(`${API}/workspace/config`)).json()).model
            .params.inner_valid,
      )
      .toBe("holdout");

    const presetPut = page.waitForResponse(
      (res) =>
        new URL(res.url()).pathname === "/api/workspace/config" &&
        res.request().method() === "PUT" &&
        res.request().postDataJSON()?.tuning?.model_params !== undefined,
    );
    const correction = page.waitForResponse(
      (res) =>
        new URL(res.url()).pathname === "/api/workspace/config" &&
        res.request().method() === "PUT" &&
        res.request().postDataJSON()?.model?.params?.inner_valid === "holdout",
    );
    await page.getByRole("button", { name: "Load preset" }).click();
    await page
      .getByRole("menuitem", { name: "legacy-unused", exact: true })
      .click();
    await expect(
      page.getByText(
        'Preset "legacy-unused" loaded. Not used: tuning.model_params',
        { exact: true },
      ),
    ).toBeVisible();
    const presetAnswer = await presetPut;
    expect(presetAnswer.status()).toBe(200);
    expect((await presetAnswer.json()).validation_errors).toContainEqual(
      expect.objectContaining({
        path: "tuning.model_params",
        severity: "warning",
      }),
    );
    const correctionAnswer = await correction;
    expect(correctionAnswer.status()).toBe(200);
    // P-0142: Automatic corrections leave the saved Tune settings intact.
    expect(correctionAnswer.request().postDataJSON()).not.toHaveProperty(
      "tuning",
    );
    const storedResponse = await request.get(`${API}/workspace/config`);
    expect(storedResponse.ok()).toBe(true);
    const storedConfig = await storedResponse.json();
    expect(storedConfig.model.params.inner_valid).toBe("holdout");
    expect(storedConfig.tuning.optuna.params.n_trials).toBe(2);
  });

  test("usable Tune page writes produce no Tune warnings", async ({
    page,
    request,
  }, testInfo) => {
    await seedUiWorkspace(page, testInfo, { csvPath });
    await page.getByRole("tab", { name: "Tune", exact: true }).click();
    await expect(
      page.getByRole("button", { name: "Tune", exact: true }),
    ).toBeEnabled();
    const isConfigRequest = (req: Request) => {
      const path = new URL(req.url()).pathname;
      return (
        (req.method() === "PUT" && path === "/api/workspace/config") ||
        (req.method() === "POST" &&
          [
            "/api/workspace/config/validate",
            "/api/workspace/tune",
            "/api/workspace/fit",
          ].includes(path))
      );
    };
    const writes: Request[] = [];
    const answers: Promise<{ status: number; paths: string[] }>[] = [];
    page.on("request", (req) => {
      if (isConfigRequest(req)) writes.push(req);
    });
    page.on("response", (res) => {
      if (!writes.includes(res.request())) return;
      answers.push(
        res.json().then((body) => ({
          status: res.status(),
          paths: [...(body.validation_errors ?? []), ...(body.errors ?? [])]
            .map((entry: { path: string }) => entry.path)
            .filter((path: string) => path.startsWith("tuning")),
        })),
      );
    });
    const unusedToasts: string[] = [];
    await page.exposeFunction("recordUnusedToast", (message: string) => {
      unusedToasts.push(message);
    });
    await page.evaluate(() => {
      const observer = new MutationObserver(() => {
        for (const toast of document.querySelectorAll("[data-sonner-toast]")) {
          if (toast.textContent?.includes("Not used:")) {
            void (
              window as unknown as {
                recordUnusedToast: (message: string) => Promise<void>;
              }
            ).recordUnusedToast(toast.textContent);
          }
        }
      });
      observer.observe(document.body, {
        childList: true,
        subtree: true,
        characterData: true,
      });
    });

    // Drain the writes and the debounced validation after each edit. Wait
    // for a stable server view and request counts, including validations.
    async function settle() {
      let last = "";
      let stableSince = Date.now();
      await expect
        .poll(
          async () => {
            const current = `${writes.length}|${answers.length}|${await (await request.get(`${API}/workspace/config`)).text()}`;
            if (current !== last || writes.length !== answers.length) {
              last = current;
              stableSince = Date.now();
            }
            return (
              writes.length === answers.length &&
              Date.now() - stableSince >= 1500
            );
          },
          { timeout: 15_000 },
        )
        .toBe(true);
      for (const answer of await Promise.all(answers)) {
        expect(answer.status).toBe(200);
        expect(answer.paths).toEqual([]);
      }
      expect(unusedToasts).toEqual([]);
    }

    await selectTuneTrialPreset(page, 10);
    await settle();
    const row = page
      .locator("span.font-mono", { hasText: /^learning_rate(?:\s*Modified)?$/ })
      .locator("xpath=ancestor::div[contains(@class, 'border-b')][1]");
    await expect(row.getByRole("radio", { name: "Range" })).toBeChecked();
    const fixedPut = page.waitForResponse(
      (res) =>
        new URL(res.url()).pathname === "/api/workspace/config" &&
        res.request().method() === "PUT" &&
        res.request().postDataJSON()?.tuning?.optuna?.space?.learning_rate
          ?.type === "fixed",
    );
    await row.getByRole("radio", { name: "Fixed" }).click();
    const fixedResponse = await fixedPut;
    expect(fixedResponse.status()).toBe(200);
    expect(
      fixedResponse.request().postDataJSON().tuning.optuna.space.learning_rate,
    ).toEqual({ type: "fixed" });
    await settle();

    await page.getByRole("button", { name: "Save Preset" }).click();
    const dialog = page.getByRole("dialog");
    await dialog.getByLabel("Name").fill("usable-tune");
    await dialog.getByRole("button", { name: /^save$/i }).click();
    await expect(
      page.getByText('Preset "usable-tune" saved', { exact: true }),
    ).toBeVisible();
    const preset = await page.evaluate(
      () =>
        JSON.parse(
          localStorage.getItem("lizystudio-config-presets") ?? "[]",
        ).find((entry: { name: string }) => entry.name === "usable-tune")
          .config,
    );
    expect(preset.tuning.optuna.params.n_trials).toBe(10);
    expect(preset.tuning.optuna.space.learning_rate).toEqual({ type: "fixed" });
    await selectTuneTrialPreset(page, 100);
    await settle();

    const loaded = page.waitForResponse(
      (res) =>
        new URL(res.url()).pathname === "/api/workspace/config" &&
        res.request().method() === "PUT" &&
        res.request().postDataJSON()?.tuning?.optuna?.params?.n_trials === 10,
    );
    await page.getByRole("button", { name: "Load preset" }).click();
    await page
      .getByRole("menuitem", { name: "usable-tune", exact: true })
      .click();
    expect((await loaded).status()).toBe(200);
    await expect(
      page.getByText('Preset "usable-tune" loaded', { exact: true }),
    ).toBeVisible();
    await settle();
    const jobId = await startTune(page);
    const job = await request.get(`${API}/jobs/${jobId}/config`);
    expect((await job.json()).tuning.optuna.params.n_trials).toBe(10);
    expect((await pollJobUntilTerminal(request, jobId)).status).toBe(
      "completed",
    );
    await settle();

    const applied = page.waitForResponse(
      (res) =>
        new URL(res.url()).pathname === "/api/workspace/config" &&
        res.request().method() === "PUT",
    );
    await page.getByRole("button", { name: "Apply to Fit" }).click();
    expect((await applied).status()).toBe(200);
    await settle();
    expect(
      writes.filter(
        (req) =>
          new URL(req.url()).pathname === "/api/workspace/config/validate",
      ).length,
    ).toBeGreaterThan(0);
  });
});
