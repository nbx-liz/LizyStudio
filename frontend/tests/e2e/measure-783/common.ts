import { expect, type APIRequestContext, type Locator, type Page, type TestInfo } from "@playwright/test";
import * as fs from "node:fs";
import { API } from "../helpers/api";
import { seedUiWorkspace } from "../helpers/workspace-ui";

// Measurement apparatus for Issue #783 (not a regression test).
// Every case prints one `M783 {json}` line so a runner can aggregate hits.

export const CSV_PATH = "/tmp/m783_data.csv";

export function writeCsv(): void {
  const rows = ["id,age,income,target"];
  for (let i = 0; i < 100; i += 1) {
    rows.push(`${i},${20 + (i % 50)},${(i * 7) % 13},${i % 2}`);
  }
  fs.writeFileSync(CSV_PATH, rows.join("\n"));
}

export interface PutRecord {
  t: number;
  body: unknown;
  status: number | null;
}

export interface PutLog {
  puts: PutRecord[];
  /** Index marker: records appended after `mark()` belong to the measured window. */
  mark: () => number;
  since: (mark: number) => PutRecord[];
}

export function installPutLog(page: Page): PutLog {
  const puts: PutRecord[] = [];
  const byReq = new Map<unknown, PutRecord>();
  page.on("request", (req) => {
    if (req.method() !== "PUT" || !req.url().endsWith("/api/workspace/config")) return;
    let body: unknown = null;
    try {
      body = req.postDataJSON();
    } catch {
      body = null;
    }
    const rec: PutRecord = { t: Date.now(), body, status: null };
    puts.push(rec);
    byReq.set(req, rec);
  });
  page.on("response", (res) => {
    const rec = byReq.get(res.request());
    if (rec) rec.status = res.status();
  });
  return {
    puts,
    mark: () => puts.length,
    since: (m) => puts.slice(m),
  };
}

export async function getConfig(request: APIRequestContext): Promise<Record<string, any>> {
  const res = await request.get(`${API}/workspace/config`);
  expect(res.status()).toBe(200);
  return (await res.json()) as Record<string, any>;
}

export function metricNames(cfg: Record<string, any>): string[] {
  const m = (cfg.evaluation?.metrics ?? []) as unknown[];
  return m.map((e) => (typeof e === "string" ? e : String((e as any)?.name ?? "")));
}

/** Click without Playwright's actionability waits (a disabled control stays inert, like for a user). */
export async function fastClick(loc: Locator, timeout = 1500): Promise<boolean> {
  try {
    await loc.click({ force: true, timeout });
    return true;
  } catch {
    return false;
  }
}

export function chip(page: Page, name: string): Locator {
  return page
    .getByRole("region", { name: "Evaluation" })
    .getByRole("button", { name, exact: true });
}

export async function seed(page: Page, request: APIRequestContext, testInfo: TestInfo): Promise<void> {
  writeCsv();
  await request.post(`${API}/workspace/reset`);
  await seedUiWorkspace(page, testInfo, { csvPath: CSV_PATH, target: "target", expectedRows: 100 });
  await quiesce(page, request, 700);
}

/** Wait until the server config is unchanged across a window (setup / settle, not between measured actions). */
export async function quiesce(page: Page, request: APIRequestContext, ms = 600): Promise<void> {
  let last = "";
  let stableSince = Date.now();
  const deadline = Date.now() + 10_000;
  while (Date.now() < deadline) {
    const cur = JSON.stringify(await getConfig(request));
    if (cur !== last) {
      last = cur;
      stableSince = Date.now();
    } else if (Date.now() - stableSince >= ms) return;
    await page.waitForTimeout(60);
  }
}

/** Setup edits shared by cases 1-3: history gets [e1], preset "P" holds e1 (f1 off). */
/** Returns false when the apparatus setup did not reach its precondition (Undo enabled). */
export async function setupHistoryAndPreset(page: Page, request: APIRequestContext, withPreset: boolean): Promise<boolean> {
  const undo = page.getByRole("button", { name: "Undo" });
  let presetSaved = false;
  for (let attempt = 0; attempt < 3; attempt += 1) {
    // e1: f1 off (retry the click until the server shows it)
    for (let i = 0; i < 3 && metricNames(await getConfig(request)).includes("f1"); i += 1) {
      await fastClick(chip(page, "f1"), 3000);
      await quiesce(page, request, 700);
    }
    if (metricNames(await getConfig(request)).includes("f1")) continue;
    if (withPreset && !presetSaved) {
      await page.getByRole("button", { name: "Save Preset" }).click();
      await page.getByPlaceholder("e.g. lgbm-tuned").fill("P");
      await page.getByRole("button", { name: /^save$/i }).click();
      await page.waitForTimeout(200);
      presetSaved = true;
    }
    // e2: f1 on
    await fastClick(chip(page, "f1"), 3000);
    await quiesce(page, request, 700);
    if (metricNames(await getConfig(request)).includes("f1") && (await undo.isEnabled())) return true;
  }
  return false;
}

export async function pickTarget(page: Page, name: string): Promise<boolean> {
  const combo = page.getByRole("combobox", { name: /target column/i });
  await combo.click();
  return fastClick(page.getByRole("option", { name, exact: true }));
}

export async function loadPresetP(page: Page): Promise<boolean> {
  if (!(await fastClick(page.getByRole("button", { name: "Load preset" })))) return false;
  return fastClick(page.getByRole("menuitem", { name: "P", exact: true }), 600);
}

export async function toastSeen(page: Page, re: RegExp): Promise<boolean> {
  return (await page.getByText(re).count()) > 0;
}

export function report(tag: string, data: Record<string, unknown>): void {
  // eslint-disable-next-line no-console
  console.log(`M783 ${JSON.stringify({ tag, ...data })}`);
}

export function canon(v: unknown): string {
  const sort = (x: any): any =>
    Array.isArray(x)
      ? x.map(sort)
      : x && typeof x === "object"
        ? Object.fromEntries(Object.keys(x).sort().map((k) => [k, sort(x[k])]))
        : x;
  return JSON.stringify(sort(v));
}
