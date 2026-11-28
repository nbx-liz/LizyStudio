import { expect, test } from "@playwright/test";
import {
  fastClick,
  getConfig,
  quiesce,
  seed,
  setupHistoryAndPreset,
} from "./helpers/issue-783";
import { isMobileProject } from "./helpers/mobile";

/**
 * Issue #783 case 1 regression: the target-select window.
 *
 * Before the fix, picking a target and at once loading a preset or
 * clicking Undo showed a success toast, but the target-select
 * whole-config replace (queued after the column / defaults fetches)
 * overwrote it on the server (measured 21/50 and 22/50, no injected delay).
 *
 * Here the column fetch for the new target is held with `page.route`, so
 * the window is always open. While it is open, Undo and preset load must
 * be disabled and inert: no toast, no PUT. After the target change settles
 * the server holds the new target and the untouched config.
 */
test.describe("Target-select window blocks preset load and Undo (Issue #783)", () => {
  test("Undo and preset load are inert until the target change settles", async ({
    page,
    request,
  }, testInfo) => {
    // On the mobile layout the Target combobox (Data tab) and Undo / Load
    // preset (Model tab) are never on screen together, and leaving the Data
    // tab unmounts the pick and cancels it, so this window cannot be hit.
    test.skip(
      isMobileProject(testInfo),
      "Data and Model are separate tabs on mobile; a tab switch cancels the pick",
    );
    test.setTimeout(120_000);
    await seed(page, request, testInfo);
    await setupHistoryAndPreset(page, request);

    const puts: string[] = [];
    page.on("request", (req) => {
      if (req.method() === "PUT" && req.url().endsWith("/api/workspace/config")) {
        puts.push(req.url());
      }
    });

    let openGate: () => void = () => {};
    const gate = new Promise<void>((resolve) => {
      openGate = resolve;
    });
    await page.route("**/api/workspace/data/columns?*target=age*", async (route) => {
      await gate;
      await route.continue();
    });

    const combo = page.getByRole("combobox", { name: /target column/i });
    await combo.click();
    await page.getByRole("option", { name: "age", exact: true }).click();

    const undo = page.getByRole("button", { name: "Undo" });
    const loadPreset = page.getByRole("button", { name: "Load preset" });
    await expect(undo).toBeDisabled();
    await expect(loadPreset).toBeDisabled();

    // A call that bypasses the disabled controls is refused as well.
    await fastClick(undo);
    await fastClick(loadPreset);
    await page.waitForTimeout(400);
    await expect(page.getByText(/Config undone/)).toHaveCount(0);
    await expect(page.getByText(/Preset "P" loaded/)).toHaveCount(0);
    expect(puts).toHaveLength(0);

    openGate();
    await expect(undo).toBeEnabled({ timeout: 15_000 });
    await quiesce(page, request, 800);

    const after = await getConfig(request);
    expect(after.data?.target).toBe("age");
    // Nothing was written before the release (asserted above), and neither
    // Undo nor the preset reported success afterwards.
    await expect(page.getByText(/Config undone/)).toHaveCount(0);
    await expect(page.getByText(/Preset "P" loaded/)).toHaveCount(0);
  });
});
