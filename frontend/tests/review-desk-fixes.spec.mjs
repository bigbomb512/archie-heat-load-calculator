import { expect, test } from "@playwright/test";
import { mockDesk, openDesk, plan, projectId, summary, updateTodo } from "./review-desk-fixtures.mjs";

// Codex review of the review-desk branch, 12 Dec 2026: each test failed before its fix.

test("a summary that fails to refresh doesn't leave Export enabled or the draft stamp off", async ({ page }) => {
  let calls = 0;
  await mockDesk(page);
  await page.route("**/api/job-summary?**", route => (++calls === 1
    ? route.fulfill({ json: summary({ answer: { ...summary().answer, ready_for_sizing: true, not_ready_reason: "" }, todos: [] }) })
    : route.fulfill({ status: 500, json: { error: "Server busy" } })));
  await openDesk(page, "results");
  await expect(page.locator("[data-job-export]")).toBeEnabled();
  await expect(page.locator("[data-report-stamp]")).toHaveCount(0);
  await page.evaluate(() => window.dispatchEvent(new HashChangeEvent("hashchange")));
  await expect.poll(() => calls).toBeGreaterThan(1);
  await expect(page.locator("[data-job-export]")).toBeDisabled();
  await expect(page.locator("[data-report-stamp]")).toBeVisible();
});

test("a room that still needs an answer stays a question while the load is out of date", async ({ page }) => {
  const currentPlan = structuredClone(plan);
  currentPlan.rooms[1].state = "needs_use";
  const notCounted = (id, name) => ({ id: `nc-${id}`, kind: "room_not_counted", severity: "blocks", title: `${name} isn't in the total yet`, detail: "", step: "rooms", room: { room_id: id, name }, actions: [] });
  await mockDesk(page, { currentPlan, data: summary({ todos: [updateTodo, notCounted("bed", "Bedroom"), notCounted("study", "Study")] }) });
  await openDesk(page);
  await expect(page.locator('[data-todo="nc-study"]')).toBeVisible();
  await expect(page.locator('[data-todo="nc-bed"]')).toHaveCount(0);
  await expect(page.locator("[data-desk-pane]")).toContainText("1 room is counted once the load is updated.");
});

test("the Results sheet says its room figures are on the design day", async ({ page }) => {
  const currentPlan = structuredClone(plan);
  currentPlan.rooms = [{ ...plan.rooms[0], final_kw: 1.2, final_w_m2: 75 }];
  currentPlan.final_report = { included_scope_peak: { final_design_total_kw: 5.94 }, room_peaks: [] };
  await mockDesk(page, { currentPlan });
  await openDesk(page, "results");
  await expect(page.locator("[data-report-rooms] thead")).toContainText("kW on the design day");
  await expect(page.locator("[data-report-rooms] thead")).not.toContainText("Peak kW");
});

test("an area typed in All rooms survives the summary arriving", async ({ page }) => {
  const currentPlan = structuredClone(plan);
  currentPlan.rooms[2].state = "needs_area";
  let release;
  const gate = new Promise(resolve => { release = resolve; });
  await mockDesk(page, { currentPlan });
  await page.route("**/api/job-summary?**", async route => { await gate; await route.fulfill({ json: summary() }); });
  await page.goto(`/?preview=1#/job/${projectId}/rooms`);
  await page.getByRole("tab", { name: "All rooms" }).click();
  const area = page.locator('.job-area-need[data-room-id="untraced"] input[name="area"]');
  await area.fill("14.5");
  release();
  await expect(page.locator("[data-answer-total]")).toBeVisible();
  await expect(area).toHaveValue("14.5");
  await expect(area).toBeFocused();
});

test("choosing a floor with the keyboard keeps focus on the floor tab", async ({ page }) => {
  await mockDesk(page);
  await openDesk(page);
  await page.getByRole("tab", { name: "First" }).focus();
  await page.keyboard.press("Enter");
  await expect(page.getByRole("tab", { name: "First" })).toHaveAttribute("aria-selected", "true");
  await expect(page.getByRole("tab", { name: "First" })).toBeFocused();
});

test("Export on a ready Report prints the sheet", async ({ page }) => {
  await mockDesk(page, { data: summary({ answer: { ...summary().answer, ready_for_sizing: true, not_ready_reason: "" }, todos: [] }) });
  await page.addInitScript(() => { window.print = () => { window.__printed = (window.__printed || 0) + 1; }; });
  await openDesk(page, "results");
  await page.locator("[data-job-export]").click();
  await expect.poll(() => page.evaluate(() => window.__printed || 0)).toBe(1);
});

test("the draft stamp repeats on every printed page", async ({ page }) => {
  await mockDesk(page);
  await openDesk(page, "results");
  await page.emulateMedia({ media: "print" });
  await expect(page.locator("[data-report-stamp]")).toHaveCSS("position", "fixed");
});
