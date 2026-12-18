import { expect, test } from "@playwright/test";
import { mockDesk, openDesk, summary, plan, projectId, areaTodo } from "./review-desk-fixtures.mjs";

// User, 19 Dec 2026: answers on the question cards are kept on the page, not sent one by one; one Apply changes saves
// them all and updates the load once.
const studyTodo = { ...areaTodo, id: "area-study", title: "Check the study area", room: { ...areaTodo.room, room_id: "study", name: "Study" } };
const coolTodo = { id: "cool-bal", kind: "outdoor_cooled", severity: "changes_number", title: "Balcony is counted as cooled", detail: "", step: "rooms",
  room: { room_id: "bal", name: "Balcony", area_m2: 9, use_id: "house_bedroom", cooled: true }, impact: null,
  actions: [{ type: "cooled", value: false, label: "Not cooled" }] };
const siteTodo = { id: "site", kind: "site", severity: "check", title: "Confirm the site", step: "details", room: null, impact: null, detail: "",
  actions: [{ type: "site", label: "Confirm the weather", phase: "full", weather: "Sydney", weather_locations: ["Melbourne", "Sydney"] }] };

async function setUp(page, { failFix = false } = {}) {
  const sent = [];
  let applied = false;
  const calculations = await mockDesk(page, { data: () => summary({ todos: applied ? [] : [areaTodo, studyTodo, coolTodo, siteTodo] }) });
  await page.route("**/api/quick-fix", route => {
    if (route.request().method() !== "POST") return route.fallback();
    sent.push({ url: "quick-fix", body: route.request().postDataJSON() });
    if (failFix) return route.fulfill({ status: 400, json: { error: "Give Study a name." } });
    return route.fulfill({ json: { applied: ["Bedroom is 12.5 m².", "Study is 9 m²."] } });
  });
  await page.route("**/api/job-setup", route => {
    sent.push({ url: "job-setup", body: route.request().postDataJSON() });
    applied = true;
    return route.fulfill({ json: {} });
  });
  return { sent, calculations };
}

const card = (page, id) => page.locator(`[data-todo="${id}"]`);

test("answers are kept on the page and sent together, with one load update, when Apply is pressed", async ({ page }) => {
  const { sent, calculations } = await setUp(page);
  await openDesk(page);
  await card(page, "area-bed").locator('[data-input="area"]').fill("12.5");
  await card(page, "area-bed").locator('[data-action="area"]').click();
  await card(page, "area-study").locator('[data-input="area"]').fill("9");
  await card(page, "area-study").locator('[data-action="area"]').click();
  await card(page, "cool-bal").locator('[data-action="cooled"]').click();
  await card(page, "site").locator('[data-input="weather"]').selectOption("Melbourne");
  await card(page, "site").getByRole("button", { name: "Confirm the weather" }).click();
  // Nothing has gone to the server yet.
  await page.waitForTimeout(300);
  expect(sent).toEqual([]);
  expect(calculations).toEqual([]);
  await expect(card(page, "area-bed").locator("[data-todo-message]")).toHaveText("Changed, not applied yet.");
  const bar = page.locator("[data-apply-bar]");
  await expect(bar.locator("[data-apply-count]")).toHaveText("4 changes not applied");
  await bar.getByRole("button", { name: "Apply changes" }).click();
  await expect.poll(() => calculations.length).toBe(1);
  expect(sent).toEqual([
    { url: "quick-fix", body: { project_id: projectId, reviewer: "To-do list", rooms: [
      { room_id: "bed", area_m2: 12.5 }, { room_id: "study", area_m2: 9 }, { room_id: "bal", cooled: false }] } },
    { url: "job-setup", body: { project_id: projectId, weather_location: "Melbourne", edited_by: "To-do list" } },
  ]);
  expect(calculations[0]).toMatchObject({ project_id: projectId, phase: "full" });
  await expect(page.locator("[data-summary-flash]")).toContainText("Saved, and the load is up to date.");
  await expect(page.locator("[data-apply-bar]")).toHaveCount(0);
});

test("two answers about one room go as one change", async ({ page }) => {
  const { sent } = await setUp(page);
  await openDesk(page);
  await card(page, "area-bed").locator('[data-input="area"]').fill("12.5");
  await card(page, "area-bed").locator('[data-action="area"]').click();
  await card(page, "area-bed").locator('[data-input="area"]').fill("13");
  await card(page, "area-bed").locator('[data-action="area"]').click();
  await expect(page.locator("[data-apply-count]")).toHaveText("1 change not applied");
  await page.getByRole("button", { name: "Apply changes" }).click();
  await expect.poll(() => sent.length).toBe(1);
  expect(sent[0].body.rooms).toEqual([{ room_id: "bed", area_m2: 13 }]);
});

test("Undo all forgets the answers and sends nothing", async ({ page }) => {
  const { sent, calculations } = await setUp(page);
  await openDesk(page);
  await card(page, "area-bed").locator('[data-input="area"]').fill("12.5");
  await card(page, "area-bed").locator('[data-action="area"]').click();
  await page.getByRole("button", { name: "Undo all" }).click();
  await expect(page.locator("[data-apply-bar]")).toHaveCount(0);
  await expect(card(page, "area-bed").locator('[data-input="area"]')).toHaveValue("");
  expect(sent).toEqual([]);
  expect(calculations).toEqual([]);
});

test("a refused answer saves nothing, starts no update and keeps every answer", async ({ page }) => {
  const { sent, calculations } = await setUp(page, { failFix: true });
  await openDesk(page);
  await card(page, "area-bed").locator('[data-input="area"]').fill("12.5");
  await card(page, "area-bed").locator('[data-action="area"]').click();
  await card(page, "site").getByRole("button", { name: "Confirm the weather" }).click();
  await page.getByRole("button", { name: "Apply changes" }).click();
  await expect(page.locator("[data-apply-note]")).toHaveText("Give Study a name.");
  expect(sent.map(row => row.url)).toEqual(["quick-fix"]);
  expect(calculations).toEqual([]);
  await expect(page.locator("[data-apply-count]")).toHaveText("2 changes not applied");
  await expect(card(page, "area-bed").locator('[data-input="area"]')).toHaveValue("12.5");
});

test("kept answers survive the page being drawn again", async ({ page }) => {
  await setUp(page);
  await openDesk(page);
  await card(page, "area-bed").locator('[data-input="area"]').fill("12.5");
  await card(page, "area-bed").locator('[data-action="area"]').click();
  await page.locator('[data-desk-view="rooms"]').click();
  await page.locator('[data-desk-view="questions"]').click();
  await expect(card(page, "area-bed").locator('[data-input="area"]')).toHaveValue("12.5");
  await expect(card(page, "area-bed").locator("[data-todo-message]")).toHaveText("Changed, not applied yet.");
  await expect(page.locator("[data-apply-count]")).toHaveText("1 change not applied");
});

test("leaving the job with answers not applied asks first", async ({ page }) => {
  await setUp(page);
  await openDesk(page);
  await card(page, "area-bed").locator('[data-input="area"]').fill("12.5");
  await card(page, "area-bed").locator('[data-action="area"]').click();
  let asked = "";
  page.once("dialog", dialog => { asked = dialog.message(); dialog.dismiss(); });
  await page.evaluate(() => {
    const link = document.createElement("a");
    link.href = "#/jobs";
    link.textContent = "Jobs";
    document.body.append(link);
    link.click();
  });
  expect(asked).toBe("Leave without applying your changes? They will be lost.");
  await expect(page).toHaveURL(new RegExp(`#/job/${projectId}/rooms`));
});
