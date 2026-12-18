import { expect, test } from "@playwright/test";
import { mockDesk, openDesk, plan } from "./review-desk-fixtures.mjs";

// First-run plan, Task 5.2: the architect's drawing sits faintly under the traced rooms, and can be hidden.
const PIXEL = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==";
const withDrawing = { ...plan, pages: plan.pages.map((page) => ({ ...page, preview_url: `/api/artifact?project_id=x&artifact=page_${page.page}.png`, preview_width_px: 400, preview_height_px: 400, preview_matches_vector_coordinates: true })) };

test("toggle hides the drawing and the choice is remembered", async ({ page }) => {
  await mockDesk(page, { currentPlan: withDrawing });
  await page.route("**/api/artifact?**", (route) => route.fulfill({ contentType: "image/png", body: Buffer.from(PIXEL, "base64") }));
  await openDesk(page);
  const drawing = page.locator(".job-desk-drawing .job-plan-drawing").first();
  const toggle = page.locator(".job-desk-drawing [data-plan-drawing-toggle]").first();
  await expect(drawing).toBeVisible();
  await expect(toggle).toBeChecked();
  await toggle.uncheck();
  await expect(drawing).toBeHidden();
  await page.reload();
  await page.locator("[data-answer-total]").waitFor();
  await expect(page.locator(".job-desk-drawing .job-plan-drawing").first()).toBeHidden();
  await expect(page.locator(".job-desk-drawing [data-plan-drawing-toggle]").first()).not.toBeChecked();
  await page.locator(".job-desk-drawing [data-plan-drawing-toggle]").first().check();
  await expect(page.locator(".job-desk-drawing .job-plan-drawing").first()).toBeVisible();
});

test("the Read page shows the toggle for its drawing", async ({ page }) => {
  await mockDesk(page, { currentPlan: withDrawing });
  await page.route("**/api/artifact?**", (route) => route.fulfill({ contentType: "image/png", body: Buffer.from(PIXEL, "base64") }));
  await openDesk(page, "drawings");
  const shown = page.locator(".job-read-drawing .job-plan-page:not([hidden])").first();
  await expect(shown.locator(".job-plan-drawing")).toBeVisible();
  await expect(shown.locator("[data-plan-drawing-toggle]")).toBeVisible();
  await expect(shown.locator(".job-plan-level")).toBeHidden();
});
