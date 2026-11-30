import { test } from "@playwright/test";
import { chip, fastClick, getConfig, installPutLog, metricNames, quiesce, report, seed } from "./common";

// Case 6 (closest observable on develop): a queued Fit-tab replace replays stale
// tuning. The case as written needs a client writer of PUT /config/tuning-overrides
// ("a Fit replace queued behind an overrides write"); develop has none (PR #787,
// which added it, is closed unmerged), so the Tune tab writes tuning through
// whole-config replaces. Measured reading: on the Tune tab click trials "10", then
// switch to the Fit tab and toggle metric f1 (a ConfigForm replace built from the
// rendered config).
// Bad outcome: the final server config has n_trials != 10 (the Fit replace
// restored the old tuning) while f1 was toggled off.

test("case6", async ({ page, request }, testInfo) => {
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
  const t = await fastClick(page.getByRole("tab", { name: "Fit" }));
  const c = await fastClick(chip(page, "f1"));

  await page.waitForTimeout(300);
  await quiesce(page, request, 800);
  const cfg = await getConfig(request);
  const n = cfg.tuning?.optuna?.params?.n_trials;
  const f1Off = !metricNames(cfg).includes("f1");
  report("case6", {
    hit: f1Off && n !== 10,
    a,
    t,
    c,
    n_trials: n,
    f1Off,
    puts: log.since(m).map((p) => p.status),
  });
});
