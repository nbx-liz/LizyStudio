import { expect, test } from "@playwright/test";
import { chip, fastClick, getConfig, seed } from "./helpers/issue-783";

/**
 * Issue #783 case 4 regression: a stale validation clears an import refusal.
 *
 * Before the fix, a valid edit followed within 500 ms by an import the
 * server refuses (422) showed the refusal, but the edit's pending debounced
 * validation fired about 1.8 s later, replaced the errors with an empty
 * list and enabled Fit again (measured 50/50 back to back).
 */
test.describe("A refused import is not cleared by an older validation (Issue #783)", () => {
  test("Fit stays disabled after the debounce window of the earlier edit", async ({
    page,
    request,
  }, testInfo) => {
    test.setTimeout(120_000);
    await seed(page, request, testInfo);
    const fit = page.getByRole("button", { name: "Fit", exact: true });
    await expect(fit).toBeEnabled();

    const bad = JSON.parse(JSON.stringify(await getConfig(request)));
    bad.calibration = { method: "x" };

    let validateCalls = 0;
    page.on("request", (req) => {
      if (req.url().includes("/api/workspace/config/validate")) {
        validateCalls += 1;
      }
    });

    await fastClick(chip(page, "f1")); // a valid edit schedules a validation
    await page.locator('input[type="file"][accept=".yaml,.yml,.json"]').setInputFiles({
      name: "bad.json",
      mimeType: "application/json",
      buffer: Buffer.from(JSON.stringify(bad)),
    });

    await expect(page.getByText(/Import failed/)).toBeVisible();
    await expect(fit).toBeDisabled();

    // Past the 500 ms debounce plus the validation round trip.
    await page.waitForTimeout(2500);
    await expect(fit).toBeDisabled();
    expect(validateCalls).toBe(0);
  });
});
