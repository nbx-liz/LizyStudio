import { expect, test } from "@playwright/test";
import {
  canon,
  chip,
  fastClick,
  installPutLog,
  quiesce,
  report,
  seed,
  setupHistoryAndPreset,
} from "./common";

// Case 3: coalesced form edits push unsaved history. Click Undo, then two
// distinct form edits (brier off, ece off) back to back while the undo PUT is
// pending. Then undo again and capture the PUT body it sends.
// Bad outcome: that body equals no PUT body the client sent earlier, i.e. the
// history holds a snapshot the server never saved.

test("case3", async ({ page, request }, testInfo) => {
  test.setTimeout(90_000);
  await seed(page, request, testInfo);
  if (!(await setupHistoryAndPreset(page, request, false))) {
      report("case3", { hit: false, setupFailed: true });
      return;
    }
  const log = installPutLog(page);
  const m = log.mark();

  await fastClick(page.getByRole("button", { name: "Undo" }));
  const a = await fastClick(chip(page, "brier"));
  const b = await fastClick(chip(page, "ece"));

  await page.waitForTimeout(300);
  await quiesce(page, request, 800);
  const window1 = log.since(m);
  const before = window1.map((p) => canon(p.body));

  const undo2 = page.getByRole("button", { name: "Undo" });
  const m2 = log.mark();
  let secondBody: unknown = null;
  let hit = false;
  let note = "";
  if (await undo2.isEnabled()) {
    await undo2.click();
    await expect.poll(() => log.since(m2).length, { timeout: 5000 }).toBeGreaterThan(0);
    secondBody = log.since(m2)[0]?.body;
    hit = !before.includes(canon(secondBody));
  } else {
    note = "undo2-disabled";
  }
  report("case3", {
    hit,
    a,
    b,
    note,
    putsInWindow: window1.length,
    // 2 PUTs = undo + coalesced edits; 3 = undo + A + B (not coalesced)
    statuses: window1.map((p) => p.status),
  });
});
