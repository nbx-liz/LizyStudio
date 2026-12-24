import { expect, test } from "@playwright/test";
import * as fs from "node:fs";
import { API } from "./helpers/api";
import {
  deepGet,
  readSavedConfig,
  waitForConfigSettle,
} from "./helpers/config-reflection";
import { isMobileProject } from "./helpers/mobile";
import { e2eTmpPath } from "./helpers/temp-root";
import {
  pollJobUntilTerminal,
  seedUiWorkspace,
} from "./helpers/workspace-ui";

/**
 * Issue #727 (P-0131): a preset of another task is what Fit then runs.
 *
 * The Data Panel used to keep its own task, so its next sync and the Fit
 * request put the task from before the preset back into the config.
 *
 * Mobile is skipped as in `workspace-presets.spec.ts`; the page test
 * `WorkspacePage.replace.test.tsx` covers it.
 */

const CSV_PATH = e2eTmpPath("e2e_preset_task.csv");
const PRESET_NAME = "regression-preset";

test.describe("Workspace preset of another task (#727)", () => {
  test.beforeAll(() => {
    // Two target values for a binary task, and no zero: the default metrics
    // of a regression include MAPE, which has no value for it.
    const rows = Array.from({ length: 100 }, (_, i) =>
      [i, 20 + (i % 50), i % 2 === 0 ? "M" : "F", 1 + (i % 2)].join(","),
    );
    fs.writeFileSync(CSV_PATH, ["id,age,gender,target", ...rows].join("\n"));
  });

  test.afterAll(() => {
    if (fs.existsSync(CSV_PATH)) fs.unlinkSync(CSV_PATH);
  });

  test.beforeEach(async ({ request }) => {
    await request.post(`${API}/workspace/reset`);
  });

  test("a regression preset loaded over a binary config completes as a regression job", async ({
    page,
    request,
  }, testInfo) => {
    if (isMobileProject(testInfo)) {
      test.skip(true, "Mobile shows one panel at a time; see the page test");
    }
    test.setTimeout(150_000);

    await seedUiWorkspace(page, testInfo, {
      csvPath: CSV_PATH,
      target: "target",
      expectedRows: 100,
    });
    const task = (name: string) => page.getByRole("radio", { name, exact: true });
    const loadPreset = page.getByRole("button", { name: "Load preset" });
    const pick = async (name: string) => {
      await task(name).first().click();
      await waitForConfigSettle(
        request,
        (cfg) =>
          deepGet(cfg, "task") === name &&
          deepGet(cfg, "model.params.objective") === name,
      );
      // Import is off while any config write is still on its way.
      await expect(
        page.getByRole("button", { name: "Import YAML" }),
      ).toBeEnabled();
    };

    await pick("regression");
    await page.getByRole("button", { name: "Save Preset" }).click();
    const dialog = page.getByRole("dialog");
    await dialog.getByLabel("Name").fill(PRESET_NAME);
    await dialog.getByRole("button", { name: /^save$/i }).click();
    await expect(dialog).toBeHidden();
    await pick("binary");

    const sent: unknown[] = [];
    page.on("request", (req) => {
      if (
        req.method() === "PUT" &&
        req.url().endsWith("/api/workspace/config")
      ) {
        sent.push(req.postDataJSON());
      }
    });
    await loadPreset.click();
    await page
      .getByRole("menuitem", { name: PRESET_NAME, exact: true })
      .click();
    await expect(
      page.getByText(`Preset "${PRESET_NAME}" loaded`),
    ).toBeVisible();
    await expect(task("regression").first()).toBeChecked();

    const fitResponse = page.waitForResponse(
      (res) =>
        res.url().endsWith("/api/workspace/fit") &&
        res.request().method() === "POST",
    );
    await page.getByRole("button", { name: "Fit", exact: true }).click();
    const response = await fitResponse;
    expect(response.status()).toBe(200);
    expect(sent).toHaveLength(1);
    const { job_id } = (await response.json()) as { job_id: string };

    const job = await pollJobUntilTerminal(request, job_id);
    expect(job.status).toBe("completed");
    expect(deepGet(job, "config.task")).toBe("regression");
    expect(deepGet(await readSavedConfig(request), "task")).toBe("regression");
  });
});
