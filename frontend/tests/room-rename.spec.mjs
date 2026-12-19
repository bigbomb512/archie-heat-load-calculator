import { expect, test } from "@playwright/test";

// Renaming the selected room on the Rooms tab: one field, one button, and the drawing's own name one click away.
const projectId = "rename-job";
const status = { id: projectId, name: "Rename job", stage: "results", drawings_confirmed: true, phase1_complete: true,
                 phase2_complete: true, results_ready: true, result_stale: false, needs_you: {} };
const square = (x, y, w, h) => [[x, y], [x + w, y], [x + w, y + h], [x, y + h]];
const room = (room_id, name, display_name = name) => ({ room_id, name, display_name, level: "First Floor", area_m2: 15.2,
  kind: "comfort", included: true, state: "done", final_kw: 1.8, phase1_kw: 1, use: { taxonomy_id: "house_bedroom" } });
const outline = (row, points) => ({ room_id: row.room_id, name: row.name, display_name: row.display_name, level: "First Floor",
  page: 1, points, label_point: [points[0][0] + 50, points[0][1] + 50], line_style: "solid", kind: "comfort", state: "done" });

function plan() {
  const bed = room("bed", "Bedroom 2");
  const rumpus = room("rum", "Bedroom 3", "Rumpus");
  return {
    project_id: projectId, status,
    pages: [{ page: 1, level_name: "First Floor", title: "First Floor Plan" }],
    rooms: [bed, rumpus],
    outlines: [outline(bed, square(0, 0, 400, 300)), outline(rumpus, square(400, 0, 300, 300))],
    joined_rooms: [], final_report: { included_scope_peak: { final_design_total_kw: 3.6 } }, phase1_report: {},
    room_use_options: { house_bedroom: "House bedroom" },
  };
}

async function open(page, roomId, change = (body) => body) {
  const posts = [];
  const shown = change(plan());
  await page.route("**/api/projects", (route) => route.fulfill({ json: [{ id: projectId, name: "Rename job", ...status }] }));
  await page.route("**/api/job-plan?**", (route) => route.fulfill({ json: shown }));
  await page.route("**/api/job-status?**", (route) => route.fulfill({ json: shown.status }));
  await page.route("**/api/result-status?**", (route) => route.fulfill({ json: {} }));
  await page.route("**/api/job-summary?**", (route) => route.fulfill({ json: { answer: { state: "current", total_kw: 3.6 }, todos: [], counts: { by_step: {} } } }));
  await page.route("**/api/quick-fix", (route) => {
    posts.push(route.request().postDataJSON());
    return route.fulfill({ json: { applied: [] } });
  });
  // A rename changes the saved quick fixes, which the load's freshness check covers: Apply changes updates the load
  // after saving, so a name alone never leaves the result "Out of date".
  page.calculations = [];
  await page.route("**/api/job-calculation", (route) => {
    if (route.request().method() === "POST") page.calculations.push(route.request().postDataJSON());
    return route.fulfill({ json: { status: "done" } });
  });
  await page.goto(`/?preview=1#/job/${projectId}/rooms/${roomId}`);
  await expect(page.locator(".job-room-detail")).toBeVisible();
  return posts;
}

// Rooms-step changes are kept until Apply changes (user, 19 Dec 2026): one quick-fix request and one load update for
// every change, instead of a request and an update per change.
async function apply(page) {
  await page.getByRole("button", { name: "Apply changes" }).click();
}

test("the selected room has a name field that saves through quick fixes", async ({ page }) => {
  const posts = await open(page, "bed");
  const detail = page.locator(".job-room-detail");
  const field = detail.locator("[data-room-name]");
  await expect(field).toHaveValue("Bedroom 2");
  await field.fill("Rumpus");
  await detail.getByRole("button", { name: "Change name" }).click();
  await expect(page.locator("[data-room-name-message]")).toHaveText("Changed, not applied yet.");
  await expect(page.locator("[data-room-name]")).toHaveValue("Rumpus");
  expect(posts).toEqual([]);
  expect(page.calculations).toEqual([]);
  await apply(page);
  await expect.poll(() => posts.length).toBe(1);
  expect(posts[0]).toEqual({ project_id: projectId, rooms: [{ room_id: "bed", name: "Rumpus" }], reviewer: "Job workspace" });
  await expect.poll(() => page.calculations.map((body) => body.phase)).toEqual(["full"]);
});

test("an empty name is refused before anything is sent", async ({ page }) => {
  const posts = await open(page, "bed");
  const detail = page.locator(".job-room-detail");
  await detail.locator("[data-room-name]").fill("   ");
  await detail.getByRole("button", { name: "Change name" }).click();
  await expect(page.locator("[data-room-name-message]")).toHaveText("Type a name first.");
  expect(posts).toEqual([]);
});

test("a renamed room offers the drawing's name in one click", async ({ page }) => {
  const posts = await open(page, "rum");
  const detail = page.locator(".job-room-detail");
  await expect(detail.locator("[data-room-name]")).toHaveValue("Rumpus");
  await detail.getByRole("button", { name: "Use the drawing's name: Bedroom 3" }).click();
  await apply(page);
  await expect.poll(() => posts.length).toBe(1);
  expect(posts[0]).toEqual({ project_id: projectId, rooms: [{ room_id: "rum", name: "Bedroom 3" }], reviewer: "Job workspace" });
});

test("a room still called by the drawing's name has no such button", async ({ page }) => {
  await open(page, "bed");
  await expect(page.getByRole("button", { name: /Use the drawing's name/ })).toHaveCount(0);
});

test("a room shown with its level is not offered its bare label", async ({ page }) => {
  const posts = await open(page, "bed", (body) => {
    body.rooms[0] = { ...body.rooms[0], name: "Storage", display_name: "Storage (Basement)", default_name: "Storage (Basement)" };
    return body;
  });
  await expect(page.locator("[data-room-name]")).toHaveValue("Storage (Basement)");
  await expect(page.getByRole("button", { name: /Use the drawing's name/ })).toHaveCount(0);
  expect(posts).toEqual([]);
});

test("a renamed room shown with its level goes back to its drawing name, not a frozen copy", async ({ page }) => {
  const posts = await open(page, "bed", (body) => {
    body.rooms[0] = { ...body.rooms[0], name: "Storage", display_name: "Wine cellar", default_name: "Storage (Basement)" };
    return body;
  });
  await page.getByRole("button", { name: "Use the drawing's name: Storage (Basement)" }).click();
  await apply(page);
  await expect.poll(() => posts.length).toBe(1);
  // The bare label clears the rename on the server, so the level is added again only while the label repeats.
  expect(posts[0].rooms).toEqual([{ room_id: "bed", name: "Storage" }]);
});

test("a name saved but a load that fails to update says so and keeps the name", async ({ page }) => {
  const posts = await open(page, "bed");
  await page.unroute("**/api/job-calculation");
  await page.route("**/api/job-calculation", (route) => route.fulfill({ json: { status: "failed", error: "No rooms to count." } }));
  await page.locator("[data-room-name]").fill("Study");
  await page.getByRole("button", { name: "Change name" }).click();
  await apply(page);
  await expect(page.locator("[data-summary-flash]"))
    .toHaveText("Saved, but the load didn't update: No rooms to count. Press Update the load to try again.");
  expect(posts.length).toBe(1);
});

test("a job with no load yet only says the name is saved", async ({ page }) => {
  await open(page, "bed", (body) => ({ ...body, status: { ...body.status, stage: "rooms", phase1_complete: false,
    phase2_complete: false, results_ready: false, result_exists: false } }));
  await page.locator("[data-room-name]").fill("Study");
  await page.getByRole("button", { name: "Change name" }).click();
  await apply(page);
  await expect(page.locator("[data-summary-flash]")).toHaveText("Saved.");
  expect(page.calculations).toEqual([]);
});

test("Apply pressed while the last Apply is still updating the load says so", async ({ page }) => {
  // The page is drawn again after each change, so a fresh Apply button can be pressed while the last one is still
  // updating the load. It used to do nothing at all.
  const posts = await open(page, "bed");
  await page.unroute("**/api/job-calculation");
  await page.route("**/api/job-calculation", () => {});   // the first update never finishes
  await page.locator("[data-room-name]").fill("Study");
  await page.getByRole("button", { name: "Change name" }).click();
  await apply(page);
  await expect.poll(() => posts.length).toBe(1);
  await page.goto(`/?preview=1#/job/${projectId}/rooms/rum`);
  await page.locator("[data-room-name]").fill("Games");
  await page.getByRole("button", { name: "Change name" }).click();
  await apply(page);
  await expect(page.locator("[data-apply-note]")).toHaveText("Still applying your last changes. Apply these once the load has updated.");
  expect(posts.length).toBe(1);
});
