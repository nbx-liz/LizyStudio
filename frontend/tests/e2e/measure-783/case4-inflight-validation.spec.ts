import { expect, test } from "@playwright/test";
import { chip, fastClick, getConfig, report, seed } from "./common";

// Case 4: an in-flight / pending validation overwrites newer error state.
// The Model Panel form has no control that makes the server refuse a write (the
// numeric inputs clamp), so the refusal is an import of a config the server
// rejects with 422 (calibration.method "x"): handleImport stores its blocking
// entries through the same setErrors the debounced validation overwrites.
// edit1 = valid form edit (f1 off; schedules the 500 ms debounced validateConfig).
// Variant B: refused import immediately after edit1 (back to back).
// Variant H: refused import after a random 0-1200 ms pause (models a user acting
// at a random moment relative to the 500 ms debounce; the pause is between user
// actions, not a hold on any request).
// Bad outcome: after everything settles a refusal was shown (Fit disabled right
// after it) yet Fit is enabled at the end, i.e. the older validation cleared it.

for (const variant of ["B", "H"] as const) {
  test(`case4 ${variant}`, async ({ page, request }, testInfo) => {
    test.setTimeout(90_000);
    await seed(page, request, testInfo);
    const fit = page.getByRole("button", { name: "Fit", exact: true });
    await expect(fit).toBeEnabled();
    const bad = JSON.parse(JSON.stringify(await getConfig(request)));
    bad.calibration = { method: "x" };

    await fastClick(chip(page, "f1")); // edit1: valid
    if (variant === "H") await page.waitForTimeout(Math.floor(Math.random() * 1200));
    await page.locator('input[type="file"][accept=".yaml,.yml,.json"]').setInputFiles({
      name: "bad.json",
      mimeType: "application/json",
      buffer: Buffer.from(JSON.stringify(bad)),
    });

    let refusalShown = false;
    const dl = Date.now() + 2500;
    while (Date.now() < dl) {
      if ((await page.getByText(/Import failed/).count()) > 0 && (await fit.isDisabled())) {
        refusalShown = true;
        break;
      }
      await page.waitForTimeout(15);
    }
    await page.waitForTimeout(1800); // debounce + validation response land
    const fitEnabledEnd = await fit.isEnabled();
    report(`case4-${variant}`, {
      hit: refusalShown && fitEnabledEnd,
      refusalShown,
      fitEnabledEnd,
    });
  });
}
