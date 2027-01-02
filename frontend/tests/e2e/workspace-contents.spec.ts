import { execFileSync } from "node:child_process";
import { constants, unlinkSync, writeFileSync } from "node:fs";
import { open, readFile, rm } from "node:fs/promises";
import {
  type APIRequestContext,
  expect,
  type Page,
  type Response,
  type Route,
  test,
} from "@playwright/test";
import { API, setupAndFit, waitForJobDone } from "./helpers/api";
import { deepGet, readSavedConfig } from "./helpers/config-reflection";
import { dismissOnboarding } from "./helpers/onboarding";
import { e2eTmpPath } from "./helpers/temp-root";
import { seedUiWorkspace } from "./helpers/workspace-ui";

const FIRST = e2eTmpPath("contents-first.csv");
const SECOND = e2eTmpPath("contents-second.csv");
const FIRST_CELL = "12001";
const SECOND_CELL = "29001";
const STATUS_URL = "**/api/workspace/status";
const NOTICE =
  "The Workspace has changed. Showing its current data and settings.";

function writeCsv(path: string, first: string) {
  const rows = Array.from({ length: 100 }, (_, i) =>
    `${Number(first) + i},${20 + (i % 30)},${i % 2}`,
  );
  writeFileSync(path, ["value,age,target", ...rows].join("\n"));
}

const pathInput = (page: Page) => page.getByPlaceholder("/path/to/data.csv");
const fit = (page: Page) =>
  page.getByRole("button", { name: "Fit", exact: true });
const rate = (page: Page) =>
  page.getByRole("textbox", { name: "Learning Rate", exact: true });
const cell = (page: Page, value: string) =>
  page.getByRole("cell", { name: value, exact: true });

async function loadData(request: APIRequestContext, path: string) {
  const answer = await request.post(`${API}/workspace/data/path`, {
    data: { path },
  });
  expect(answer.ok()).toBe(true);
  return (await answer.json()).contents_id as string;
}

async function saveConfigForData(
  request: APIRequestContext,
  config: Record<string, unknown>,
  path: string,
  learningRate: number,
) {
  const next = {
    ...config,
    data: { ...(config.data as object), path },
    model: {
      ...(config.model as object),
      params: {
        ...(config.model as { params: object }).params,
        learning_rate: learningRate,
      },
    },
  };
  const saved = await request.put(`${API}/workspace/config`, { data: next });
  expect(saved.ok()).toBe(true);
  return readSavedConfig(request);
}

async function replace(request: APIRequestContext) {
  const prior = await readSavedConfig(request);
  const contentsId = await loadData(request, SECOND);
  const config = await saveConfigForData(request, prior, SECOND, 0.145);
  return { contentsId, config };
}

async function collectToasts(page: Page) {
  const recorded = await page.evaluateHandle(() => {
    const selector = "[data-sonner-toast]";
    const seen = new WeakSet(document.querySelectorAll(selector));
    const texts: string[] = [];
    const scan = (element: Element) => {
      const toasts = element.matches(selector)
        ? [element]
        : Array.from(element.querySelectorAll(selector));
      for (const toast of toasts) {
        if (seen.has(toast)) continue;
        seen.add(toast);
        texts.push(toast.textContent ?? "");
      }
    };
    const observer = new MutationObserver((records) => {
      for (const record of records) {
        for (const node of record.addedNodes) {
          if (node instanceof Element) scan(node);
        }
      }
    });
    observer.observe(document.body, { childList: true, subtree: true });
    return texts;
  });
  return () => recorded.jsonValue();
}

function trackWrites(page: Page) {
  const responses: Response[] = [];
  page.on("response", (answer) => {
    const path = new URL(answer.url()).pathname;
    const method = answer.request().method();
    const edit = method === "PUT" && path === "/api/workspace/config";
    const action =
      method === "POST" && /\/workspace\/(fit|tune|config\/upload)$/.test(path);
    if (edit || action) {
      responses.push(answer);
    }
  });
  return responses;
}

function trackWriteRequests(page: Page) {
  const writes: string[] = [];
  page.on("request", (sent) => {
    const path = new URL(sent.url()).pathname;
    const method = sent.method();
    if (
      path.startsWith("/api/workspace/") &&
      /^(POST|PUT|PATCH|DELETE)$/.test(method)
    ) {
      writes.push(`${method} ${path}`);
    }
  });
  return writes;
}

async function expectOtherData(page: Page, path = SECOND) {
  await expect(pathInput(page)).toHaveValue(path);
  await expect(cell(page, SECOND_CELL)).toBeVisible();
  await expect(cell(page, FIRST_CELL)).toHaveCount(0);
  await expect(fit(page)).toBeEnabled();
}

test.describe("Workspace contents (P-0143)", () => {
  test.beforeAll(() => {
    writeCsv(FIRST, FIRST_CELL);
    writeCsv(SECOND, SECOND_CELL);
  });

  test.afterAll(() => {
    unlinkSync(FIRST);
    unlinkSync(SECOND);
  });

  test.beforeEach(async ({ request }, testInfo) => {
    test.skip(
      testInfo.project.name !== "chromium",
      "Desktop Workspace coverage (Issue #918)",
    );
    test.setTimeout(60_000);
    const reset = await request.post(`${API}/workspace/reset`);
    expect(reset.ok()).toBe(true);
  });

  for (const replacement of ["data and config", "data only"] as const) {
    for (const action of ["edit", "Fit", "Tune", "import"] as const) {
      test(`refuses a stale ${action} after replacing ${replacement}`, async ({
        page,
        request,
      }, testInfo) => {
        await seedUiWorkspace(page, testInfo, { csvPath: FIRST });
        await expect(cell(page, FIRST_CELL)).toBeVisible();
        await expect(fit(page)).toBeEnabled();
        if (action === "Tune") {
          await page.getByRole("tab", { name: "Tune", exact: true }).click();
          await expect(
            page.getByRole("button", { name: "Tune", exact: true }),
          ).toBeEnabled();
          await expect
            .poll(async () =>
              deepGet(await readSavedConfig(request), "model.params.inner_valid"),
            )
            .toBeDefined();
        }
        const prior = await readSavedConfig(request);
        const before = await request.get(`${API}/jobs/`);
        expect(before.ok()).toBe(true);
        const existing = await before.json();
        const { contentsId, config } =
          replacement === "data only"
            ? { contentsId: await loadData(request, SECOND), config: prior }
            : await replace(request);
        const writes = trackWrites(page);
        const toasts = await collectToasts(page);

        if (action === "edit") {
          await rate(page).fill("0.11");
        } else if (action === "import") {
          await page.locator('input[type="file"][accept*="yaml"]').setInputFiles({
            name: "old.json",
            mimeType: "application/json",
            buffer: Buffer.from(JSON.stringify(prior)),
          });
        } else {
          await page.getByRole("button", { name: action, exact: true }).click();
        }

        await expectOtherData(page);
        if (replacement === "data and config") {
          await expect(rate(page)).toHaveValue("0.145");
        }
        await expect.poll(toasts).toEqual([NOTICE]);
        expect(writes.map((answer) => answer.status())).toEqual([409]);
        expect((await writes[0].json()).code).toBe("WORKSPACE_REPLACED");
        expect(await readSavedConfig(request)).toEqual(config);
        const after = await request.get(`${API}/jobs/`);
        expect(after.ok()).toBe(true);
        expect(await after.json()).toEqual(existing);

        if (replacement === "data only") {
          await fit(page).click();
          await expect.poll(() => writes.length).toBe(2);
          const answer = writes[1];
          expect(answer.ok()).toBe(true);
          expect(await answer.request().headerValue("x-workspace-contents"))
            .toBe(contentsId);
          expect(answer.request().postDataJSON()).toMatchObject({
            config: { data: { path: SECOND, target: "target" } },
          });
          const { job_id } = (await answer.json()) as { job_id: string };
          expect((await waitForJobDone(request, job_id, 30_000)).status)
            .toBe("completed");
        } else {
          await rate(page).fill("0.16");
          await expect.poll(() => readSavedConfig(request)).toMatchObject({
            data: { path: SECOND, target: "target" },
            model: { params: { learning_rate: 0.16 } },
          });
          await expect.poll(() => writes.length).toBe(2);
          expect(await writes[1].request().headerValue("x-workspace-contents"))
            .toBe(contentsId);
          expect(await toasts()).toEqual([NOTICE]);
        }
      });
    }
  }

  test("a visibility change alone opens the current contents", async ({
    page,
    request,
  }, testInfo) => {
    await seedUiWorkspace(page, testInfo, { csvPath: FIRST });
    const toasts = await collectToasts(page);
    const writes = trackWrites(page);
    await replace(request);
    await page.evaluate(() =>
      document.dispatchEvent(new Event("visibilitychange", { bubbles: true })),
    );
    await expectOtherData(page);
    await expect.poll(toasts).toEqual([NOTICE]);
    expect(writes).toHaveLength(0);
  });

  test("one return by both events needs only its first status", async ({
    page,
    request,
  }, testInfo) => {
    await seedUiWorkspace(page, testInfo, { csvPath: FIRST });
    await expect(cell(page, FIRST_CELL)).toBeVisible();
    await expect(fit(page)).toBeEnabled();
    await page.evaluate(() => window.dispatchEvent(new Event("blur")));
    await replace(request);
    const toasts = await collectToasts(page);
    const writes = trackWriteRequests(page);
    let reads = 0;
    const held: Route[] = [];
    await page.route(STATUS_URL, async (route) => {
      reads += 1;
      if (reads === 1 || (await cell(page, FIRST_CELL).count()) === 0) {
        await route.continue();
      } else {
        held.push(route);
      }
    });

    try {
      await page.evaluate(() => {
        document.dispatchEvent(new Event("visibilitychange"));
        window.dispatchEvent(new Event("focus"));
      });
      await expectOtherData(page);
      await expect.poll(toasts).toEqual([NOTICE]);
      expect(writes).toEqual([]);
    } finally {
      await page.unroute(STATUS_URL);
      await Promise.all(held.map((route) => route.abort().catch(() => {})));
    }
  });

  for (const interruption of ["aborted", "unanswered"] as const) {
    test(`a return retries when its first status is ${interruption}`, async ({
      page,
      request,
    }, testInfo) => {
      await seedUiWorkspace(page, testInfo, { csvPath: FIRST });
      await expect(cell(page, FIRST_CELL)).toBeVisible();
      await expect(fit(page)).toBeEnabled();
      await replace(request);
      const toasts = await collectToasts(page);
      const writes = trackWriteRequests(page);
      let reads = 0;
      let held: Route | undefined;
      await page.route(STATUS_URL, async (route) => {
        reads += 1;
        if (reads > 1) {
          await route.continue();
        } else if (interruption === "aborted") {
          await route.abort();
        } else {
          held = route;
        }
      });

      try {
        await page.evaluate(() => window.dispatchEvent(new Event("focus")));
        await expectOtherData(page);
        expect(reads).toBeGreaterThan(1);
        await expect.poll(toasts).toEqual([NOTICE]);
        expect(writes).toEqual([]);
      } finally {
        await held?.abort().catch(() => {});
        await page.unroute(STATUS_URL);
      }
    });
  }

  test("holds the controls through its own load", async ({
    page,
    request,
  }, testInfo) => {
    await seedUiWorkspace(page, testInfo, { csvPath: FIRST });
    await expect(fit(page)).toBeEnabled();
    const toasts = await collectToasts(page);
    const writes = trackWrites(page);
    let release = () => {};
    const answerGate = new Promise<void>((resolve) => {
      release = resolve;
    });
    let arrived = false;
    await page.route("**/api/workspace/data/path", async (route) => {
      const answer = await route.fetch();
      arrived = true;
      await answerGate;
      await route.fulfill({ response: answer });
    });

    try {
      await pathInput(page).fill(SECOND);
      await page.getByRole("button", { name: "Load", exact: true }).click();
      await expect.poll(() => arrived).toBe(true);
      await expect(pathInput(page)).toBeDisabled();
      await expect(rate(page)).toBeDisabled();
      await expect(fit(page)).toBeDisabled();
      await expect(page.getByRole("button", { name: "Undo" })).toBeDisabled();
      await expect(page.getByRole("button", { name: "Load", exact: true }))
        .toBeDisabled();
      await page.getByRole("tab", { name: "Tune", exact: true }).click();
      await expect(
        page.getByRole("button", { name: "Tune", exact: true }),
      ).toBeDisabled();
      await page.getByRole("tab", { name: "Fit", exact: true }).click();
      const region = page.getByRole("region", { name: "Data region" });
      await region.focus();
      await page.keyboard.press("Control+Enter");
      await page.keyboard.press("Control+Shift+Enter");
      // A status can already name the data accepted by the server.
      const status = page.waitForResponse("**/api/workspace/status");
      await page.evaluate(() =>
        document.dispatchEvent(new Event("visibilitychange", { bubbles: true })),
      );
      await status;
    } finally {
      release();
    }

    await expect(cell(page, SECOND_CELL)).toBeVisible();
    await expect(pathInput(page)).toHaveValue(SECOND);
    await expect(pathInput(page)).toBeEnabled();
    const target = page.getByRole("combobox", { name: "Target column" });
    await expect(target).not.toHaveText("target");
    await expect.poll(toasts).toEqual(["Data loaded: 100 rows x 3 columns"]);
    expect(writes).toHaveLength(0);
    expect(await readSavedConfig(request)).toMatchObject({
      data: { path: FIRST },
    });
  });

  for (const outcome of ["succeeds", "is refused"] as const) {
    test(`waits on reload until Re-fit ${outcome}`, async ({ page, request }) => {
      const jobFile = e2eTmpPath("contents-refit-job.csv");
      try {
        writeCsv(jobFile, SECOND_CELL);
        const jobId = await setupAndFit(
          request,
          jobFile,
          "target",
          "binary",
          (defaults) => {
            const config = defaults as typeof defaults & {
              evaluation: { metrics: string[] };
            };
            config.model.params.n_estimators = 8;
            config.model.params.learning_rate = 0.145;
            // Complete the config so the page has nothing to fill in and save during Re-fit.
            config.model.params.objective = "binary";
            config.model.params.metric = ["auc", "binary_logloss"];
            config.evaluation.metrics = [
              "auc",
              "accuracy",
              "auc_pr",
              "brier",
              "ece",
              "f1",
              "logloss",
              "precision_at_k",
            ];
          },
        );
        expect((await waitForJobDone(request, jobId, 30_000)).status).toBe(
          "completed",
        );
        const jobConfig = await readSavedConfig(request);
        await loadData(request, FIRST);
        await saveConfigForData(request, jobConfig, FIRST, 0.075);

        await dismissOnboarding(page);
        await page.goto("/");
        await expect(pathInput(page)).toHaveValue(FIRST);
        await expect(cell(page, FIRST_CELL)).toBeVisible();
        await expect(rate(page)).toHaveValue("0.075");
        await expect(fit(page)).toBeEnabled();

        const jobBytes = await readFile(jobFile);
        unlinkSync(jobFile);
        execFileSync("mkfifo", [jobFile]);

        let interruptStatuses = false;
        let waitingStatuses = 0;
        let aborted = false;
        let held: Route | undefined;
        page.on("response", (response) => {
          if (
            new URL(response.url()).pathname === "/api/workspace/status" &&
            response.ok()
          ) {
            waitingStatuses += 1;
          }
        });
        await page.route(STATUS_URL, async (route) => {
          if (interruptStatuses && !aborted) {
            aborted = true;
            await route.abort();
            return;
          }
          if (interruptStatuses && !held) {
            held = route;
            return;
          }
          await route.continue();
        });
        const expectLoading = async () => {
          await expect(page.getByRole("status")).toHaveText(
            "Loading the Workspace...",
          );
          await expect(
            page.getByRole("region", { name: "Data region" }),
          ).toHaveCount(0);
          await expect(page.getByRole("main").locator("input")).toHaveCount(0);
        };

        const openWriter = () =>
          open(jobFile, constants.O_WRONLY | constants.O_NONBLOCK);
        let refitPending = true;
        const refit = request
          .post(`${API}/workspace/config/from-job`, {
            data: { job_id: jobId, replace: true },
            timeout: 30_000,
          })
          .finally(() => {
            refitPending = false;
          });
        void refit.catch(() => {});

        try {
          await expect
            .poll(async () => {
              const status = await request.get(`${API}/workspace/status`);
              expect(status.ok()).toBe(true);
              return (await status.json()).refit_running;
            })
            .toBe(true);

          await page.reload();
          const toasts = await collectToasts(page);
          expect(await page.locator("[data-sonner-toast]").count()).toBe(0);
          await expect.poll(() => waitingStatuses).toBeGreaterThanOrEqual(1);
          await expectLoading();

          interruptStatuses = true;
          await expect
            .poll(() => aborted && held !== undefined, { timeout: 10_000 })
            .toBe(true);
          await expect.poll(() => waitingStatuses).toBeGreaterThanOrEqual(2);
          await expectLoading();

          const writer = await openWriter();
          try {
            if (outcome === "succeeds") await writer.writeFile(jobBytes);
          } finally {
            await writer.close();
          }
          const answer = await refit;
          if (outcome === "succeeds") {
            expect(answer.status()).toBe(200);
          } else {
            expect(answer.status()).toBeGreaterThanOrEqual(400);
            expect(answer.status()).toBeLessThan(500);
          }

          if (outcome === "succeeds") {
            await expectOtherData(page, jobFile);
            await expect(rate(page)).toHaveValue("0.145");
          } else {
            await expect(pathInput(page)).toHaveValue(FIRST);
            await expect(cell(page, FIRST_CELL)).toBeVisible();
            await expect(cell(page, SECOND_CELL)).toHaveCount(0);
            await expect(rate(page)).toHaveValue("0.075");
            await expect(fit(page)).toBeEnabled();
          }
          expect(await toasts()).toEqual([]);
        } finally {
          const releasePipe = async () => {
            try {
              const writer = await openWriter();
              await writer.close();
              return true;
            } catch (error) {
              if ((error as NodeJS.ErrnoException).code !== "ENXIO") throw error;
              return !refitPending;
            }
          };
          try {
            // An early failure can reach cleanup before the server opens the pipe.
            if (!(await releasePipe())) {
              await expect.poll(releasePipe, { timeout: 30_000 }).toBe(true);
            }
          } finally {
            await refit.catch(() => {});
            await held?.abort().catch(() => {});
            await page.unroute(STATUS_URL);
          }
        }
      } finally {
        await rm(jobFile, { force: true });
      }
    });
  }
});
