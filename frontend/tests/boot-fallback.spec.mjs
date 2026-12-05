import { expect, test } from "@playwright/test";

// A blank page when a script file failed to load (2026-11-29): the page now says so and offers Reload.
test("a script that fails to load shows why and a Reload button instead of a blank page", async ({ page }) => {
  await page.route("**/frontend/js/job/summary.js", (route) => route.abort());
  await page.goto("/#/jobs");
  const failed = page.locator("[data-boot-failed]");
  await expect(failed).toContainText("Archie couldn't load");
  await expect(failed).toContainText("A part of the app didn't load");
  await expect(failed.getByRole("button", { name: "Reload" })).toBeVisible();
});

test("a normal start shows the app, not the fallback", async ({ page }) => {
  await page.route("**/api/projects", (route) => route.fulfill({ json: [] }));
  await page.goto("/#/jobs");
  await expect(page.getByRole("heading", { name: "Jobs", level: 1 })).toBeVisible();
  await expect(page.locator("[data-boot-failed]")).toHaveCount(0);
  expect(await page.evaluate(() => window.archieStarted)).toBe(true);
});
