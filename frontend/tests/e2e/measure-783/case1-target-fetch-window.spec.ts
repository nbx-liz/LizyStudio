import { test } from "@playwright/test";
import {
  chip,
  fastClick,
  getConfig,
  installPutLog,
  loadPresetP,
  metricNames,
  pickTarget,
  quiesce,
  report,
  seed,
  setupHistoryAndPreset,
  toastSeen,
} from "./common";

// Case 1: target selection's fetch window. Pick another target, then at once
// load a preset (variant P) or click Undo (variant U).
// Bad outcome: the second action reported success (toast) but the final server
// config lacks its content (f1 is back on): the target-select replace overwrote it.

for (const variant of ["P", "U"] as const) {
  test(`case1 ${variant}`, async ({ page, request }, testInfo) => {
    test.setTimeout(90_000);
    await seed(page, request, testInfo);
    if (!(await setupHistoryAndPreset(page, request, variant === "P"))) {
      report(`case1-${variant}`, { hit: false, setupFailed: true });
      return;
    }
    const log = installPutLog(page);
    const m = log.mark();

    const picked = await pickTarget(page, "age");
    const acted =
      variant === "P"
        ? await loadPresetP(page)
        : await fastClick(page.getByRole("button", { name: "Undo" }));

    await page.waitForTimeout(300);
    await quiesce(page, request, 800);
    const cfg = await getConfig(request);
    const toast = await toastSeen(page, variant === "P" ? /Preset "P" loaded/ : /Config undone/);
    const f1Present = metricNames(cfg).includes("f1");
    const hit = toast && f1Present;
    report(`case1-${variant}`, {
      hit,
      picked,
      acted,
      toast,
      f1Present,
      serverTarget: cfg.data?.target,
      puts: log.since(m).map((p) => p.status),
    });
    void chip;
  });
}
