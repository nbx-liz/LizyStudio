import {
  type APIRequestContext,
  expect,
  type Page,
  type Route,
  test,
} from "@playwright/test";
import * as fs from "node:fs";
import { API } from "./helpers/api";
import { isMobileProject } from "./helpers/mobile";
import { installFetchRecorder } from "./helpers/request-budget";
import { pollJobUntilTerminal, seedUiWorkspace } from "./helpers/workspace-ui";

/**
 * P-0124 (#799 root 1) + P-0122 (#734): the cache holds the write's answer,
 * the stored view, so every write is counted here until quiescence.
 *
 * (a) A numeric field (`training.seed`) cleared while the first PUT is held
 *     open is not dropped by the equality guard, in both orders; two PUTs at
 *     most (accepted cost 1: at most one extra, same-result PUT).
 * (b) The Re-tune switch sends exactly one PUT and shows what GET holds.
 * (c) After a Tune override, Apply to Fit sends one PUT and the Tune tab
 *     still shows the override.
 * (d) An old preset with `tuning: {}` and a preset saved from the new view
 *     (no `tuning`) each send exactly one PUT per load (accepted cost 2).
 */

const CSV_PATH = "/tmp/e2e_config_answer_view.csv";
const CONFIG_URL = "/api/workspace/config";

function createBinaryCsv(): void {
  const rows = ["id,age,target"];
  for (let i = 0; i < 100; i += 1) {
    rows.push(`${i},${20 + (i % 50)},${i % 2}`);
  }
  fs.writeFileSync(CSV_PATH, rows.join("\n"));
}

async function getConfig(
  request: APIRequestContext,
): Promise<Record<string, any>> {
  const res = await request.get(`${API}/workspace/config`);
  expect(res.status()).toBe(200);
  return (await res.json()) as Record<string, any>;
}

// PUT /config requests seen per page, so quiescence also waits out a
// same-result PUT, which never moves GET.
const putCounters = new WeakMap<Page, { count: number }>();

function putCounter(page: Page): { count: number } {
  let counter = putCounters.get(page);
  if (counter === undefined) {
    const created = { count: 0 };
    page.on("request", (req) => {
      if (req.method() === "PUT" && req.url().endsWith(CONFIG_URL)) {
        created.count += 1;
      }
    });
    putCounters.set(page, created);
    counter = created;
  }
  return counter;
}

/**
 * Wait until GET /config and the number of PUT /config requests are both
 * unchanged across a window (and at least 1.5 s have passed).
 */
async function quiesce(
  page: Page,
  request: APIRequestContext,
  ms = 1000,
): Promise<void> {
  const puts = putCounter(page);
  const start = Date.now();
  let last = "";
  let stableSince = Date.now();
  const deadline = Date.now() + 15_000;
  while (Date.now() < deadline) {
    const cur = `${puts.count}|${JSON.stringify(await getConfig(request))}`;
    if (cur !== last) {
      last = cur;
      stableSince = Date.now();
    } else if (Date.now() - stableSince >= ms && Date.now() - start >= 1500) {
      return;
    }
    await page.waitForTimeout(80);
  }
  throw new Error("GET /config or the PUT count never settled");
}

/** Hold the first PUT /config response until `release()` is called. */
async function holdFirstPut(page: Page) {
  let release: () => void = () => {};
  const gate = new Promise<void>((resolve) => {
    release = resolve;
  });
  let started: () => void = () => {};
  const firstStarted = new Promise<void>((resolve) => {
    started = resolve;
  });
  let held = false;
  const handler = async (route: Route) => {
    if (route.request().method() !== "PUT" || held) {
      await route.continue();
      return;
    }
    held = true;
    started();
    await gate;
    await route.continue();
  };
  await page.route(`**${CONFIG_URL}`, handler);
  return {
    firstStarted,
    release: () => release(),
    dispose: () => page.unroute(`**${CONFIG_URL}`, handler),
  };
}

test.describe("Config write answer is the stored view (P-0124, P-0122)", () => {
  test.beforeAll(() => {
    createBinaryCsv();
  });

  test.afterAll(() => {
    if (fs.existsSync(CSV_PATH)) fs.unlinkSync(CSV_PATH);
  });

  test.beforeEach(async ({ request }, testInfo) => {
    if (isMobileProject(testInfo)) {
      test.skip(true, "Desktop layout: the Fit, Tune and preset controls share one panel");
    }
    await request.post(`${API}/workspace/reset`);
  });

  async function seed(page: Page, request: APIRequestContext, testInfo: any) {
    await seedUiWorkspace(page, testInfo, { csvPath: CSV_PATH });
    await quiesce(page, request);
  }

  // ------------------------------------------------------------------ (a)
  test("(a-i) a value entered on a seed-less config and cleared mid-PUT is saved cleared", async ({
    page,
    request,
  }, testInfo) => {
    await seed(page, request, testInfo);
    const seedBox = page.getByRole("textbox", { name: "Seed", exact: true });
    await expect(seedBox).toBeEnabled({ timeout: 10_000 });
    // Make the config seed-less through the UI first.
    await seedBox.fill("");
    await seedBox.blur();
    await quiesce(page, request);
    expect((await getConfig(request)).training?.seed).toBeUndefined();

    const recorder = installFetchRecorder(page);
    const since = recorder.snapshot({ method: "PUT", urlPattern: CONFIG_URL });
    const hold = await holdFirstPut(page);
    await seedBox.fill("7");
    await hold.firstStarted;
    await seedBox.fill("");
    hold.release();
    await quiesce(page, request);
    await hold.dispose();

    expect((await getConfig(request)).training?.seed).toBeUndefined();
    expect(since().length).toBeLessThanOrEqual(2);
  });

  test("(a-ii) clearing a set seed then blurring mid-PUT, or after it settled, saves it cleared", async ({
    page,
    request,
  }, testInfo) => {
    await seed(page, request, testInfo);
    const seedBox = page.getByRole("textbox", { name: "Seed", exact: true });
    await expect(seedBox).toBeEnabled({ timeout: 10_000 });
    expect((await getConfig(request)).training?.seed).toBe(1120);

    const recorder = installFetchRecorder(page);
    // Blur while the clear's PUT is held open.
    let since = recorder.snapshot({ method: "PUT", urlPattern: CONFIG_URL });
    const hold = await holdFirstPut(page);
    await seedBox.fill("");
    await hold.firstStarted;
    await seedBox.blur();
    hold.release();
    await quiesce(page, request);
    await hold.dispose();
    expect((await getConfig(request)).training?.seed).toBeUndefined();
    expect(since().length).toBeLessThanOrEqual(2);

    // Same, but the blur comes after the clear's PUT settled.
    await seedBox.fill("5");
    await seedBox.blur();
    await quiesce(page, request);
    expect((await getConfig(request)).training?.seed).toBe(5);
    since = recorder.snapshot({ method: "PUT", urlPattern: CONFIG_URL });
    await seedBox.fill("");
    await quiesce(page, request);
    await seedBox.blur();
    await quiesce(page, request);
    expect((await getConfig(request)).training?.seed).toBeUndefined();
    expect(since().length).toBeLessThanOrEqual(2);
  });

  // ------------------------------------------------------------------ (b)
  test("(b) the Re-tune switch sends one PUT and shows what GET holds", async ({
    page,
    request,
  }, testInfo) => {
    await seed(page, request, testInfo);
    await page.getByRole("tab", { name: "Tune", exact: true }).click();
    const toggle = page.getByRole("switch", {
      name: "Enable Re-tune (multi-round)",
    });
    await expect(toggle).toBeEnabled({ timeout: 15_000 });
    await quiesce(page, request);

    const recorder = installFetchRecorder(page);
    const since = recorder.snapshot({ method: "PUT", urlPattern: CONFIG_URL });
    await toggle.click();
    await quiesce(page, request);

    expect(since().length).toBe(1);
    const view = await getConfig(request);
    expect(view.tuning?.re_tune?.n_rounds).toBe(3);
    await expect(toggle).toHaveAttribute("aria-checked", "true");
    // Open the accordion only if the toggle did not already expand it.
    const trigger = page.getByRole("button", {
      name: "Re-tune (multi-round)",
      exact: true,
    });
    if ((await trigger.getAttribute("aria-expanded")) !== "true") {
      await trigger.click();
    }
    await expect(trigger).toHaveAttribute("aria-expanded", "true");
    await expect(page.locator("#retune-n-rounds")).toHaveValue(
      String(view.tuning.re_tune.n_rounds),
    );
  });

  // ------------------------------------------------------------------ (c)
  test("(c) Apply to Fit after a Tune override sends one PUT and keeps the override on the Tune tab", async ({
    page,
    request,
  }, testInfo) => {
    test.setTimeout(180_000);
    await seed(page, request, testInfo);
    await page.getByRole("tab", { name: "Tune", exact: true }).click();
    const tuneButton = page.getByRole("button", { name: "Tune", exact: true });
    await expect(tuneButton).toBeEnabled({ timeout: 15_000 });

    // Override: a custom Number of trials (3).
    await page.getByRole("button", { name: "Custom", exact: true }).first().click();
    const custom = page.getByPlaceholder("Value").first();
    await custom.fill("3");
    await custom.blur();
    await quiesce(page, request);
    expect((await getConfig(request)).tuning?.optuna?.params?.n_trials).toBe(3);

    const tuneResponse = page.waitForResponse(
      (res) =>
        res.url().endsWith("/api/workspace/tune") &&
        res.request().method() === "POST",
    );
    await tuneButton.click();
    const { job_id: jobId } = await (await tuneResponse).json();
    const job = await pollJobUntilTerminal(request, jobId as string);
    expect(job.status).toBe("completed");

    const applyButton = page.getByRole("button", { name: "Apply to Fit" });
    await expect(applyButton).toBeVisible({ timeout: 15_000 });
    const recorder = installFetchRecorder(page);
    const since = recorder.snapshot({ method: "PUT", urlPattern: CONFIG_URL });
    await applyButton.click();
    await expect(page.getByRole("tab", { name: "Fit" })).toHaveAttribute(
      "aria-selected",
      "true",
    );
    await page.getByRole("tab", { name: "Tune", exact: true }).click();
    await quiesce(page, request);

    expect(since().length).toBe(1);
    const applyBody = since()[0].bodyJson ?? {};
    expect("tuning" in applyBody).toBe(false);
    expect((await getConfig(request)).tuning?.optuna?.params?.n_trials).toBe(3);
    // The Tune tab shows the override straight from the cached answer.
    await expect(page.getByPlaceholder("Value").first()).toHaveValue("3");
  });

  // ------------------------------------------------------------------ (d)
  test("(d) an old tuning:{} preset and a new-view preset each send one PUT per load", async ({
    page,
    request,
  }, testInfo) => {
    await seed(page, request, testInfo);
    expect("tuning" in (await getConfig(request))).toBe(false);

    async function savePreset(name: string) {
      await page.getByRole("button", { name: "Save Preset" }).click();
      const dialog = page.getByRole("dialog");
      await dialog.getByLabel("Name").fill(name);
      await dialog.getByRole("button", { name: /^save$/i }).click();
      await expect(page.getByText(`Preset "${name}" saved`)).toBeVisible();
    }

    // New-view preset: the cached answer, which has no tuning key.
    await savePreset("new-view");

    // Old preset: a raw `tuning: {}` imported, so GET (and the cache after
    // the import's refetch) holds it, then saved.
    const old = { ...(await getConfig(request)), tuning: {} };
    await page
      .locator('input[type="file"][accept=".yaml,.yml,.json"]')
      .setInputFiles({
        name: "old.json",
        mimeType: "application/json",
        buffer: Buffer.from(JSON.stringify(old)),
      });
    await expect(page.getByText("Config imported")).toBeVisible();
    await quiesce(page, request);
    expect((await getConfig(request)).tuning).toEqual({});
    await expect
      .poll(async () =>
        page.evaluate(() => {
          const raw = localStorage.getItem("lizystudio-config-presets");
          return raw === null ? 0 : (JSON.parse(raw) as unknown[]).length;
        }),
      )
      .toBe(1);
    await savePreset("old-empty-tuning");
    const stored = await page.evaluate(
      () =>
        JSON.parse(localStorage.getItem("lizystudio-config-presets") ?? "[]") as {
          name: string;
          config: Record<string, unknown>;
        }[],
    );
    expect(stored.find((p) => p.name === "old-empty-tuning")?.config.tuning).toEqual({});
    expect("tuning" in (stored.find((p) => p.name === "new-view")?.config ?? {})).toBe(false);

    // P-0124 bound criterion "reset survives": a Tune override made in the
    // Tune tab before each load is cleared by the load.
    async function overrideTrials() {
      await page.getByRole("tab", { name: "Tune", exact: true }).click();
      await page
        .getByRole("button", { name: "Custom", exact: true })
        .first()
        .click();
      const custom = page.getByPlaceholder("Value").first();
      await custom.fill("7");
      await custom.blur();
      await quiesce(page, request);
      expect((await getConfig(request)).tuning?.optuna?.params?.n_trials).toBe(7);
      // Load from the Fit tab: on the Tune tab a preset without
      // `model.params.inner_valid` draws the Tune tab's own inner-split
      // auto-correction (two more PUTs, the same on develop), which is not
      // what this test counts.
      await page.getByRole("tab", { name: "Fit", exact: true }).click();
      await quiesce(page, request);
    }

    const recorder = installFetchRecorder(page);
    for (const name of [
      "old-empty-tuning",
      "old-empty-tuning",
      "new-view",
      "new-view",
    ]) {
      await overrideTrials();
      const since = recorder.snapshot({ method: "PUT", urlPattern: CONFIG_URL });
      await page.getByRole("button", { name: "Load preset" }).click();
      await page.getByRole("menuitem", { name, exact: true }).click();
      await expect(page.getByText(`Preset "${name}" loaded`).first()).toBeVisible();
      await quiesce(page, request);
      expect(
        since().length,
        `load of ${name}: ${JSON.stringify(
          since().map((p) => ({
            tuning: p.bodyJson?.tuning,
            training: p.bodyJson?.training,
            model: p.bodyJson?.model,
          })),
        )}`,
      ).toBe(1);
      expect("tuning" in (await getConfig(request))).toBe(false);
      const snapshot = await (
        await request.get(`${API}/workspace/config/tuning-snapshot`)
      ).json();
      expect(snapshot.tuning_effective.n_trials).toBe(50);
    }
  });
});
