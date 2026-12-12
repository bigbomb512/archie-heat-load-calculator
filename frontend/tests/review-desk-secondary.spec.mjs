import { expect, test } from "@playwright/test";
import { mockDesk, openDesk, projectId } from "./review-desk-fixtures.mjs";

for (const step of ["details", "operating", "fix"]) {
  test(`${step} keeps the job frame and uses ruled panels`, async ({ page }) => {
    await mockDesk(page);
    await openDesk(page, step);
    await expect(page.locator(".job-header .job-steps .job-step")).toHaveCount(3);
    if (step !== "details") {
      await expect(page.getByRole("link", { name: "Back to the desk", exact: true })).toHaveAttribute("href", `#/job/${projectId}/rooms`);
      await expect(page.locator('.job-step[aria-current="step"]')).toContainText("Review");
    } else {
      await expect(page.getByRole("heading", { name: "Job details", exact: true })).toBeVisible();
    }
    await expect(page.locator(".job-panel").first()).toHaveCSS("box-shadow", "none");
    await expect(page.locator(".job-panel").first()).toHaveCSS("border-radius", "0px");
  });
}

test("Jobs has the shared bar without job stages", async ({ page }) => {
  await mockDesk(page);
  await page.goto("/?preview=1#/jobs");
  await expect(page.locator(".job-header .job-wordmark")).toBeVisible();
  await expect(page.locator(".job-header .job-crumbs")).toHaveText("Jobs");
  await expect(page.locator(".job-header .job-steps")).toHaveCount(0);
});
