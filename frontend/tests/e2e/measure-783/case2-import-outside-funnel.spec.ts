import { test } from "@playwright/test";
import {
  fastClick,
  getConfig,
  installPutLog,
  loadPresetP,
  metricNames,
  quiesce,
  report,
  seed,
  setupHistoryAndPreset,
  toastSeen,
} from "./common";

// Case 2: config import bypasses the funnel. Import a config file (drops
// "brier"), then at once load preset P (f1 off, brier on) or click Undo (e1).
// Bad outcome: the second action reported success (toast) but the final server
// config has no "brier": the earlier upload replaced it.

for (const variant of ["P", "U"] as const) {
  test(`case2 ${variant}`, async ({ page, request }, testInfo) => {
    test.setTimeout(90_000);
    await seed(page, request, testInfo);
    if (!(await setupHistoryAndPreset(page, request, variant === "P"))) {
      report(`case2-${variant}`, { hit: false, setupFailed: true });
      return;
    }
    const current = await getConfig(request);
    const imported = JSON.parse(JSON.stringify(current));
    imported.evaluation.metrics = imported.evaluation.metrics.filter(
      (e: unknown) => (typeof e === "string" ? e : (e as any).name) !== "brier",
    );
    const log = installPutLog(page);
    const m = log.mark();

    await page.locator('input[type="file"][accept=".yaml,.yml,.json"]').setInputFiles({
      name: "imp.json",
      mimeType: "application/json",
      buffer: Buffer.from(JSON.stringify(imported)),
    });
    const acted =
      variant === "P"
        ? await loadPresetP(page)
        : await fastClick(page.getByRole("button", { name: "Undo" }));

    await page.waitForTimeout(300);
    await quiesce(page, request, 800);
    const cfg = await getConfig(request);
    const toast = await toastSeen(page, variant === "P" ? /Preset "P" loaded/ : /Config undone/);
    const importToast = await toastSeen(page, /Config imported/);
    const brierPresent = metricNames(cfg).includes("brier");
    const hit = toast && !brierPresent;
    report(`case2-${variant}`, {
      hit,
      acted,
      toast,
      importToast,
      brierPresent,
      f1Present: metricNames(cfg).includes("f1"),
      puts: log.since(m).map((p) => p.status),
    });
  });
}
