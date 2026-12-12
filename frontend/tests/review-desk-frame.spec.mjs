import { expect, test } from "@playwright/test";
import { mockDesk, openDesk, summary, projectId } from "./review-desk-fixtures.mjs";

for (const [route, stage] of [["drawings", "Read"], ["house", "Review"], ["rooms", "Review"], ["operating", "Review"], ["fix", "Review"], ["phase1", "Review"], ["phase2", "Review"], ["results", "Report"], ["system", "Report"]]) {
  test(`${route} keeps its route under the ${stage} stage`, async ({ page }) => {
    await mockDesk(page);
    await openDesk(page, route);
    await expect(page.locator(".job-steps .job-step")).toHaveCount(3);
    await expect(page.locator('.job-step[aria-current="step"]')).toContainText(stage);
    await expect(page.locator(".job-subtabs, .job-step-num")).toHaveCount(0);
    await expect(page.locator("main h1")).toHaveCount(1);
    await expect(page.getByRole("link", { name: "Job details", exact: true }).first()).toHaveAttribute("href", `#/job/${projectId}/details`);
  });
}
test("Export waits for sizing readiness and explains why", async ({ page }) => {
  await mockDesk(page);
  await openDesk(page);
  await expect(page.locator("[data-job-export]")).toBeDisabled();
  await expect(page.locator("[data-job-export]")).toHaveAttribute("title", "The windows are missing from the load.");
  await expect(page.locator('a[data-stage="review"]')).toHaveClass(/problem/);
});
test("a ready Export opens the Report stage", async ({ page }) => {
  const data = summary();
  data.answer.ready_for_sizing = true;
  data.answer.not_ready_reason = "";
  await mockDesk(page, { data });
  await openDesk(page);
  await expect(page.locator("[data-job-export]")).toBeEnabled();
  await page.locator("[data-job-export]").click();
  await expect(page).toHaveURL(new RegExp(`/job/${projectId}/results$`));
});
test("Job details stays in the frame", async ({ page }) => {
  await mockDesk(page);
  await openDesk(page, "details");
  await expect(page.locator(".job-steps .job-step")).toHaveCount(3);
  await expect(page.locator("main")).toHaveAttribute("data-step", "details");
});
