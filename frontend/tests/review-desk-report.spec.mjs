import { expect, test } from "@playwright/test";
import { mockDesk, openDesk, plan, projectId, summary } from "./review-desk-fixtures.mjs";

async function report(page, { ready = true, total = 5.94, stale = false, step = "results" } = {}) {
  const currentPlan = structuredClone(plan);
  currentPlan.status.result_stale = stale;
  currentPlan.status.weather_location = "Sydney";
  currentPlan.rooms = [
    { ...plan.rooms[0], final_kw: 1.2, final_w_m2: 75 },
    { ...plan.rooms[1], final_kw: null, final_w_m2: null },
  ];
  currentPlan.final_report = { included_scope_peak: { final_design_total_kw: total }, room_peaks: [] };
  await mockDesk(page, { currentPlan, data: summary({ answer: { ...summary().answer, total_kw: total,
    state: stale ? "stale" : "current", ready_for_sizing: ready,
    not_ready_reason: ready ? "" : stale ? "The load is out of date. Update it before sizing." : "The windows are missing from the load.",
    suggested_system: "6 kW ducted" }, todos: [] }) });
  await page.route("**/api/result-label?**", route => route.fulfill({ json: { status: "preliminary", text: "Preliminary", count: 1,
    self_check_warnings: ["Check the load per square metre."] } }));
  await page.route("**/api/ac-design-input?**", route => route.fulfill({ json: {
    project: { name: currentPlan.status.name, address: currentPlan.status.address },
    status: { state: "current", ready: true }, totals: { peak_kw: total, suggested_system: "6 kW ducted" },
    rooms: [{ id: "bed", name: "Bedroom", area_m2: 16, cooled: true, peak: { kw: 1.2 } }],
    design_conditions: { location: "Sydney", outdoor_db_c: 32, outdoor_wb_c: 22.5 },
  } }));
  await openDesk(page, step);
}

for (const step of ["results", "system"]) {
  test(`${step}: ready report has a sheet, room rows and appendix without a stamp`, async ({ page }) => {
    await report(page, { step });
    const sheet = page.locator("[data-report-sheet]");
    await expect(sheet).toBeVisible();
    await expect(sheet).toContainText("Tran Residence");
    await expect(sheet).toContainText("27 Kurrajong Close");
    await expect(sheet.locator("[data-report-total]")).toHaveText("5.9 kW");
    await expect(sheet.locator("[data-report-stamp]")).toHaveCount(0);
    await expect(sheet).toContainText("6 kW ducted");
    await expect(sheet).toContainText("Sydney");
    await expect(sheet.locator("[data-report-rooms] tbody tr").first()).toContainText("Bedroom");
    if (step === "results") {
      await expect(sheet).toContainText("DA-101 Ground floor plan");
      await expect(sheet.locator("[data-report-rooms] tbody tr").first()).toContainText("75.0");
      await expect(sheet.locator("[data-report-rooms] tbody tr").nth(1)).toContainText("Not calculated");
    }
    await expect(sheet).toContainText("Prepared by Archie for Tran Residence");
    await expect(page.getByRole("heading", { name: "Appendix", exact: true })).toBeVisible();
    await expect(page.locator("[data-job-export]")).toHaveText("Export");
    await expect(page.locator("[data-job-export]")).toBeEnabled();
  });

  test(`${step}: not ready report has one reason and keeps Export disabled`, async ({ page }) => {
    await report(page, { step, ready: false });
    const sheet = page.locator("[data-report-sheet]");
    await expect(sheet.locator("[data-report-stamp]")).toHaveText("Draft: not for sizing");
    await expect(sheet.locator("[data-report-reason]")).toHaveText("The windows are missing from the load.");
    expect((await sheet.innerText()).split("The windows are missing from the load.")).toHaveLength(2);
    await expect(page.locator("[data-job-export]")).toHaveText("Export a draft");
    await expect(page.locator("[data-job-export]")).toBeDisabled();
    await expect(page.getByRole("heading", { name: "Appendix", exact: true })).toBeVisible();
  });
}

test("a missing saved total stays unknown on the sheet", async ({ page }) => {
  await report(page, { ready: false, total: null });
  await expect(page.locator("[data-report-total]")).toHaveText("Not calculated");
  await expect(page.getByRole("heading", { name: "Results are locked" })).toBeVisible();
});

test("an out-of-date report keeps its saved total, gives its reason once and retains Update in the appendix", async ({ page }) => {
  await report(page, { ready: false, stale: true });
  const sheet = page.locator("[data-report-sheet]");
  await expect(sheet.locator("[data-report-total]")).toHaveText("5.9 kW");
  await expect(sheet.locator("[data-report-reason]")).toHaveText("The load is out of date. Update it before sizing.");
  expect((await sheet.innerText()).split("The load is out of date.")).toHaveLength(2);
  await expect(page.locator("#job-update-final")).toBeVisible();
  await expect(page.locator("[data-job-export]")).toHaveText("Export a draft");
  await expect(page.locator("[data-job-export]")).toBeDisabled();
});

test("the preliminary explanation and self-check warning never overlap", async ({ page }) => {
  await report(page, { ready: false });
  for (const width of [1440, 760, 390]) {
    await page.setViewportSize({ width, height: 1000 });
    const why = await page.locator("[data-label-why]").boundingBox();
    const warning = await page.locator("[data-self-check-warnings]").boundingBox();
    expect(why).not.toBeNull();
    expect(warning).not.toBeNull();
    expect(why.x + why.width <= warning.x || warning.x + warning.width <= why.x ||
      why.y + why.height <= warning.y || warning.y + warning.height <= why.y).toBe(true);
  }
});

test("printing shows the sheet and hides the frame and appendix", async ({ page }) => {
  await report(page);
  await page.emulateMedia({ media: "print" });
  await expect(page.locator("[data-report-sheet]")).toBeVisible();
  await expect(page.locator(".job-header")).toBeHidden();
  await expect(page.locator("[data-job-summary]")).toBeHidden();
  await expect(page.locator(".job-result-summary")).toBeHidden();
  await expect(page.getByRole("heading", { name: "Appendix", exact: true })).toBeHidden();
});
