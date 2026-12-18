import { expect, test } from "@playwright/test";
import { mockDesk, plan, projectId } from "./review-desk-fixtures.mjs";

// PR D (Phase 4): a house's building type never changes its house verdict (8 Dec 2026), so Job details doesn't ask it.
async function openDetails(page, status) {
  await mockDesk(page, { currentPlan: { ...plan, status: { ...plan.status, ...status } } });
  const setups = [];
  await page.route("**/api/job-setup", route => {
    setups.push(route.request().postDataJSON());
    return route.fulfill({ json: {} });
  });
  await page.goto(`/?preview=1#/job/${projectId}/details`);
  await expect(page.getByRole("heading", { name: "Job details", exact: true })).toBeVisible();
  return setups;
}

test("house job details have no building type field", async ({ page }) => {
  const setups = await openDetails(page, { dwelling: true, building_type: "" });
  await expect(page.getByLabel("Building type")).toHaveCount(0);
  await page.getByRole("button", { name: "Save details", exact: true }).click();
  await expect.poll(() => setups.length).toBe(1);
  expect(setups[0]).not.toHaveProperty("building_type");
});

test("other buildings keep the building type field", async ({ page }) => {
  const setups = await openDetails(page, { dwelling: false, building_type: "food_tenancy" });
  await expect(page.getByLabel("Building type")).toHaveValue("food_tenancy");
  await page.getByRole("button", { name: "Save details", exact: true }).click();
  await expect.poll(() => setups.length).toBe(1);
  expect(setups[0].building_type).toBe("food_tenancy");
});
