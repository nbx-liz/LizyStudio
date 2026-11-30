import { test } from "@playwright/test";
import { fastClick, getConfig, installPutLog, quiesce, report, seed } from "./common";

// Case 5: same-path object patches lose overlapping edits. On the Tune tab, click
// trials "10" and at once timeout "5m": each rebuilds the whole
// tuning.optuna.params object from rendered props.
// Bad outcome: the final server config lacks one of the two values
// (n_trials != 10 or timeout != 300).
// Note: on develop the Tune tab writes whole-config replaces (config-form-edit),
// not funnel patches; this measures the lost-update class on that actual path.

test("case5", async ({ page, request }, testInfo) => {
  test.setTimeout(90_000);
  await seed(page, request, testInfo);
  await page.getByRole("tab", { name: "Tune" }).click();
  await page.getByRole("button", { name: "5m", exact: true }).waitFor();
  await quiesce(page, request, 700);
  const log = installPutLog(page);
  const m = log.mark();

  const a = await fastClick(
    page.getByRole("button", { name: "10", exact: true }),
  );
  const b = await fastClick(
    page.getByRole("button", { name: "5m", exact: true }),
  );

  await page.waitForTimeout(300);
  await quiesce(page, request, 800);
  const params = (await getConfig(request)).tuning?.optuna?.params ?? {};
  report("case5", {
    hit: params.n_trials !== 10 || params.timeout !== 300,
    a,
    b,
    n_trials: params.n_trials,
    timeout: params.timeout,
    puts: log.since(m).map((p) => p.status),
  });
});
