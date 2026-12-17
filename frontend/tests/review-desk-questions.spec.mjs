import { expect, test } from "@playwright/test";
import { mockDesk, openDesk, summary, projectId } from "./review-desk-fixtures.mjs";

// PR D (Phase 4): the site address and weather location are answered on the review list itself.
const siteTodo = (action) => ({ id: "site", kind: "site", severity: "check", title: "Confirm the site", step: "details", room: null, impact: null,
  detail: "Archie found these on the drawings. Change them if they're wrong, then confirm.", actions: [action] });
const both = siteTodo({ type: "site", label: "Confirm site", phase: "full", address: "27 Kurrajong Close, Pennant Hills NSW 2120", weather: "Sydney", weather_locations: ["Melbourne", "Sydney"] });
const weatherOnly = siteTodo({ type: "site", label: "Confirm the weather", phase: "full", weather: "Sydney", weather_locations: ["Melbourne", "Sydney"] });

async function mockSetup(page, todo) {
  const setups = [];
  let saved = false;
  const calculations = await mockDesk(page, { data: () => summary({ todos: saved ? [] : [todo] }) });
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
  await expect.poll(() => setups.length).toBe(1);
  expect(setups[0]).toEqual({ project_id: projectId, address: "29 Kurrajong Close, Pennant Hills NSW 2120", address_confirmed: true,
                              weather_location: "Sydney", edited_by: "To-do list" });
  // Saving the site changes the weather input, so the confirm updates the load straight away (one request).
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
  await expect(page.locator("article [data-todo-message]")).toHaveText("Choose a weather location from the list.");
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

test("a confirm that joined a run already going says the load still needs updating", async ({ page }) => {
  // The server hands back a calculation that started before the save (job_runner: deduplicated), so the load it
  // finishes is out of date again: no "up to date" claim.
  let saved = false;
  await mockDesk(page, { data: () => saved
    ? summary({ answer: { ...summary().answer, state: "stale" }, todos: [{ id: "stale", kind: "update_load", severity: "blocks", title: "The load is out of date", detail: "", room: null, actions: [{ type: "recalculate", phase: "full", label: "Update the load" }] }] })
    : summary({ todos: [weatherOnly] }) });
  await page.route("**/api/job-setup", route => { saved = true; return route.fulfill({ json: {} }); });
  await page.route("**/api/job-calculation", route => route.fulfill({ json: { status: "done", deduplicated: true } }));
  await openDesk(page);
  await page.locator('[data-input="weather"]').selectOption("Melbourne");
  await page.getByRole("button", { name: "Confirm the weather", exact: true }).click();
  await expect(page.getByText("Saved. The load still needs updating to include it: press Update the load.")).toBeVisible();
  await expect(page.getByText("Saved, and the load is up to date.")).toHaveCount(0);
});
