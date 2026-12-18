import { expect, test } from "@playwright/test";
import { mockDesk, openDesk, summary, plan, projectId } from "./review-desk-fixtures.mjs";

// PR D (Phase 4): the site address and weather location are answered on the review list itself. Since 19 Dec 2026 a
// confirmed site is kept on the page with the other answers until Apply changes, which saves it and updates the load.
const siteTodo = (action) => ({ id: "site", kind: "site", severity: "check", title: "Confirm the site", step: "details", room: null, impact: null,
  detail: "Archie found these on the drawings. Change them if they're wrong, then confirm.", actions: [action] });
const both = siteTodo({ type: "site", label: "Confirm site", phase: "full", address: "27 Kurrajong Close, Pennant Hills NSW 2120", weather: "Sydney", weather_locations: ["Melbourne", "Sydney"] });
const weatherOnly = siteTodo({ type: "site", label: "Confirm the weather", phase: "full", weather: "Sydney", weather_locations: ["Melbourne", "Sydney"] });

// fullLoad: the job has a full result (job_progress results_ready); the confirm's update phase follows it.
async function mockSetup(page, todo, fullLoad = true, state = "current") {
  const setups = [];
  let saved = false;
  const currentPlan = { ...plan, status: { ...plan.status, phase2_complete: fullLoad, results_ready: fullLoad } };
  const calculations = await mockDesk(page, { currentPlan, data: () => summary({ answer: { ...summary().answer, state: saved ? state : "current" }, todos: saved ? [] : [todo] }) });
  await page.route("**/api/job-setup", route => {
    setups.push(route.request().postDataJSON());
    saved = true;
    return route.fulfill({ json: {} });
  });
  return { setups, calculations };
}

test("address confirmed from the review list", async ({ page }) => {
  const { setups, calculations } = await mockSetup(page, both);
  await openDesk(page);
  await expect(page.locator('[data-input="address"]')).toHaveValue("27 Kurrajong Close, Pennant Hills NSW 2120");
  await expect(page.locator('[data-input="weather"]')).toHaveValue("Sydney");
  await page.locator('[data-input="address"]').fill("29 Kurrajong Close, Pennant Hills NSW 2120");
  await page.getByRole("button", { name: "Confirm site", exact: true }).click();
  await page.getByRole("button", { name: "Apply changes" }).click();
  await expect.poll(() => setups.length).toBe(1);
  expect(setups[0]).toEqual({ project_id: projectId, address: "29 Kurrajong Close, Pennant Hills NSW 2120", address_confirmed: true,
                              weather_location: "Sydney", edited_by: "To-do list" });
  // Saving the site changes the weather input, so Apply updates the load straight away (one request).
  await expect.poll(() => calculations.length).toBe(1);
  expect(calculations[0]).toMatchObject({ project_id: projectId, phase: "full" });
  await expect(page.getByText("Confirm the site", { exact: true })).toHaveCount(0);
});

test("weather confirmed from the review list", async ({ page }) => {
  const { setups } = await mockSetup(page, weatherOnly);
  await openDesk(page);
  await expect(page.locator('[data-input="address"]')).toHaveCount(0);
  await page.locator('[data-input="weather"]').selectOption("Melbourne");
  await page.getByRole("button", { name: "Confirm the weather", exact: true }).click();
  await page.getByRole("button", { name: "Apply changes" }).click();
  await expect.poll(() => setups.length).toBe(1);
  expect(setups[0]).toEqual({ project_id: projectId, weather_location: "Melbourne", edited_by: "To-do list" });
});

test("a blank address is not confirmed", async ({ page }) => {
  const { setups, calculations } = await mockSetup(page, both);
  await openDesk(page);
  await page.locator('[data-input="address"]').fill("  ");
  await page.getByRole("button", { name: "Confirm site", exact: true }).click();
  await expect(page.locator("article [data-todo-message]")).toHaveText("Type the site address first.");
  expect(setups).toEqual([]);
  expect(calculations).toEqual([]);
});

test("a failed save starts no calculation and keeps the typed address", async ({ page }) => {
  const { setups, calculations } = await mockSetup(page, both);
  await page.route("**/api/job-setup", route => {
    setups.push(route.request().postDataJSON());
    return route.fulfill({ status: 400, json: { error: "Choose a weather location from the list." } });
  });
  await openDesk(page);
  await page.locator('[data-input="address"]').fill("29 Kurrajong Close");
  await page.getByRole("button", { name: "Confirm site", exact: true }).click();
  await page.getByRole("button", { name: "Apply changes" }).click();
  await expect(page.locator("[data-apply-note]")).toHaveText("Choose a weather location from the list.");
  await expect(page.locator('[data-input="address"]')).toHaveValue("29 Kurrajong Close");
  expect(calculations).toEqual([]);
});

test("a pick that isn't on the list is never saved as another location", async ({ page }) => {
  const { setups, calculations } = await mockSetup(page, siteTodo({ type: "site", label: "Confirm the weather", phase: "full", weather: "Syd", weather_locations: ["Adelaide", "Sydney"] }));
  await openDesk(page);
  await expect(page.locator('[data-input="weather"]')).toHaveValue("");
  await page.getByRole("button", { name: "Confirm the weather", exact: true }).click();
  await expect(page.locator("article [data-todo-message]")).toHaveText("Choose the weather location first.");
  expect(setups).toEqual([]);
  expect(calculations).toEqual([]);
});

test("a confirm answered with a run already going updates the load once more", async ({ page }) => {
  // The server hands back a calculation that started before the save (job_runner: deduplicated): it read the old site,
  // so the confirm runs the update again once that run is done, whatever the load's state (full or building only).
  const { calculations } = await mockSetup(page, weatherOnly);
  const replies = [];
  await page.route("**/api/job-calculation**", route => {
    if (route.request().method() !== "POST") return route.fulfill({ json: { status: "done" } });
    if (route.request().method() !== "POST") return route.fulfill({ json: { status: "done", phase: "full" } });
    calculations.push(route.request().postDataJSON());
    const reply = calculations.length === 1 ? { status: "running", deduplicated: true } : { status: "done" };
    replies.push(reply);
    return route.fulfill({ json: reply });
  });
  await openDesk(page);
  await page.locator('[data-input="weather"]').selectOption("Melbourne");
  await page.getByRole("button", { name: "Confirm the weather", exact: true }).click();
  await page.getByRole("button", { name: "Apply changes" }).click();
  await expect.poll(() => calculations.length).toBe(2);
  expect(calculations.map(row => row.phase)).toEqual(["full", "full"]);
  await expect(page.getByText("Saved, and the load is up to date.")).toBeVisible();
});

test("the update after a reused full run is a full update, even from a building-only job", async ({ page }) => {
  // A job with only a building load asks for phase1_base_room; the server hands back a full run already going (it
  // doesn't compare phases), so the update after it must be full too (Codex, PR D).
  const { calculations } = await mockSetup(page, siteTodo({ ...weatherOnly.actions[0], phase: "phase1_base_room" }), false);
  await page.route("**/api/job-calculation**", route => {
    if (route.request().method() !== "POST") return route.fulfill({ json: { status: "done", phase: "full" } });
    calculations.push(route.request().postDataJSON());
    return route.fulfill({ json: calculations.length === 1 ? { status: "running", phase: "full", deduplicated: true } : { status: "done", phase: "full" } });
  });
  await openDesk(page);
  await page.locator('[data-input="weather"]').selectOption("Melbourne");
  await page.getByRole("button", { name: "Confirm the weather", exact: true }).click();
  await page.getByRole("button", { name: "Apply changes" }).click();
  await expect.poll(() => calculations.length).toBe(2);
  expect(calculations.map(row => row.phase)).toEqual(["phase1_base_room", "full"]);
});

test("the reused run's full phase is kept even when polling then sees a building-load run", async ({ page }) => {
  // A finished full run can hand off to an automatic building-load refresh (job_runner maybe_start_phase1) before the
  // next poll, so the phase the poll sees isn't the reused run's (Codex, PR D).
  const { calculations } = await mockSetup(page, siteTodo({ ...weatherOnly.actions[0], phase: "phase1_base_room" }), false);
  await page.route("**/api/job-calculation**", route => {
    if (route.request().method() !== "POST") return route.fulfill({ json: { status: "done", phase: "phase1_base_room" } });
    calculations.push(route.request().postDataJSON());
    return route.fulfill({ json: calculations.length === 1 ? { status: "running", phase: "full", deduplicated: true } : { status: "done", phase: "full" } });
  });
  await openDesk(page);
  await page.locator('[data-input="weather"]').selectOption("Melbourne");
  await page.getByRole("button", { name: "Confirm the weather", exact: true }).click();
  await page.getByRole("button", { name: "Apply changes" }).click();
  await expect.poll(() => calculations.length, { timeout: 15000 }).toBe(2);
  expect(calculations.map(row => row.phase)).toEqual(["phase1_base_room", "full"]);
});

async function confirmWithReplies(page, phase, replies, fullLoad = phase === "full", state = "current") {
  const { calculations } = await mockSetup(page, siteTodo({ ...weatherOnly.actions[0], phase }), fullLoad, state);
  await page.route("**/api/job-calculation**", route => {
    if (route.request().method() !== "POST") return route.fulfill({ json: { status: "done", phase: "full" } });
    calculations.push(route.request().postDataJSON());
    return route.fulfill({ json: replies[Math.min(calculations.length, replies.length) - 1] });
  });
  await openDesk(page);
  await page.locator('[data-input="weather"]').selectOption("Melbourne");
  await page.getByRole("button", { name: "Confirm the weather", exact: true }).click();
  await page.getByRole("button", { name: "Apply changes" }).click();
  return calculations;
}

test("the confirm keeps asking until the server starts a run of its own", async ({ page }) => {
  // The follow-up can itself be handed a run already going (here the automatic building-load refresh): only a run the
  // server started for this request has read the saved site (Codex, PR D).
  const calculations = await confirmWithReplies(page, "full", [
    { status: "running", phase: "full", deduplicated: true },
    { status: "running", phase: "phase1_base_room", deduplicated: true },
    { status: "done", phase: "full" }]);
  await expect.poll(() => calculations.length).toBe(3);
  expect(calculations.map(row => row.phase)).toEqual(["full", "full", "full"]);
  await expect(page.getByText("Saved, and the load is up to date.")).toBeVisible();
});

test("when every request is handed another run the confirm says to update the load", async ({ page }) => {
  const calculations = await confirmWithReplies(page, "full", [{ status: "running", phase: "full", deduplicated: true }]);
  await expect(page.getByText("Saved. Another update was running, so press Update the load once it has finished.")).toBeVisible({ timeout: 15000 });
  expect(calculations).toHaveLength(3);
  await expect(page.getByText("Saved, and the load is up to date.")).toHaveCount(0);
});

test("a building load the server says is already current needs no second request", async ({ page }) => {
  // calculation_service.start answers a current building load with deduplicated and status done: nothing is running.
  const calculations = await confirmWithReplies(page, "phase1_base_room", [{ status: "done", phase: "phase1_base_room", deduplicated: true }]);
  await expect(page.getByText("Saved, and the load is up to date.")).toBeVisible();
  expect(calculations).toHaveLength(1);
});

test("the phase is read when Confirm is pressed, not when the page was drawn", async ({ page }) => {
  // The card was drawn with a building-only load; a full load has finished since, even while an automatic building
  // refresh runs and the summary has no out-of-date item (Codex, PR D).
  const calculations = await confirmWithReplies(page, "phase1_base_room", [{ status: "done", phase: "full" }], true, "working");
  await expect.poll(() => calculations.length).toBe(1);
  expect(calculations[0].phase).toBe("full");
});

test("a load made out of date again by another save is not called up to date", async ({ page }) => {
  // Another tab saves a different site while this confirm's own run is going (Codex, PR D).
  const calculations = await confirmWithReplies(page, "full", [{ status: "done", phase: "full" }], true, "stale");
  await expect.poll(() => calculations.length).toBe(1);
  await expect(page.getByText("Saved, but the job changed again while it updated: press Update the load.")).toBeVisible();
  await expect(page.getByText("Saved, and the load is up to date.")).toHaveCount(0);
});
