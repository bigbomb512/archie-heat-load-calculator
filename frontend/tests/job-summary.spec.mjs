import { expect, test } from "@playwright/test";

// The answer card and the one to-do list at the top of every job step (js/job/summary.js).
const projectId = "summary-job";

const plan = {
  project_id: projectId,
  status: { id: projectId, name: "Summary job", results_ready: true, result_stale: false, phase1_complete: true, phase2_complete: true, needs_you: {} },
  pages: [],
  outlines: [],
  rooms: [],
  final_report: {},
};

function todo(id, kind, severity, title, extra = {}) {
  return { id, kind, severity, title, detail: `${title} detail.`, step: "rooms", room: null, impact: null, actions: [], ...extra };
}

const summary = (overrides = {}) => ({
  project_id: projectId,
  answer: { state: "current", headline: "Cooling load", total_kw: 21.6568, sensible_kw: 18.2, latent_kw: 3.4, month: "January", hour: 17,
            suggested_system: "1 × 22 kW ducted", rooms_counted: 16, rooms_found: 21, note: "" },
  completeness: { level: "partial", text: "Partial: 5 cooled rooms aren't counted yet (2 need an area, 3 have walls still being worked out)." },
  todos: [
    todo("area:bed", "room_area", "blocks", "Type the area of Bedroom 1", {
      room: { room_id: "room-use:unassigned-level:bedroom-1", name: "Bedroom 1", level: "", area_m2: null, use_id: "house_bedroom", cooled: true },
      actions: [{ type: "area", label: "Save area" }, { type: "cooled", value: false, label: "Not a cooled room" }],
    }),
    todo("outdoor:bal", "outdoor_cooled", "changes_number", "Balcony is counted as a cooled room", {
      room: { room_id: "room-use:ground-floor:balcony", name: "Balcony", level: "Ground Floor", area_m2: 16.7, use_id: "house_living", cooled: true },
      impact: { kw: 2.3, text: "Adds 2.3 kW to the total now" },
      actions: [{ type: "cooled", value: false, label: "Not cooled" }],
    }),
    todo("size:master", "room_size", "check", "Master bedroom is only 3.6 m²", {
      room: { room_id: "room-use:first-floor:master-bedroom", name: "Master bedroom", level: "First Floor", area_m2: 3.6, use_id: "house_bedroom", cooled: true },
      actions: [{ type: "rename", label: "Rename" }, { type: "use", label: "Change use" }],
    }),
    todo("tasks", "drawing_task", "check", "Couldn't trace the outline of Dining and Corridor", {
      step: "drawings", actions: [{ type: "retry", endpoint: "/api/drawing-tasks", body: { action: "resume" }, label: "Try again" }],
    }),
    todo("equipment", "equipment", "changes_number", "1 piece of equipment has no room", { step: "operating", actions: [{ type: "link", step: "operating", label: "See the equipment" }] }),
    todo("site", "site", "check", "Confirm the site address", { step: "details", actions: [{ type: "link", step: "details", label: "Job details" }] }),
  ],
  counts: { total: 6, blocks: 1, changes_number: 2, check: 3, by_step: { rooms: 3, drawings: 1, operating: 1 } },
  uses: { house_bedroom: "House bedroom", house_living: "House living area", outdoor: "Outdoor area" },
  ...overrides,
});

async function open(page, data = summary(), step = "results") {
  const posts = [];
  await page.route("**/api/projects", (route) => route.fulfill({ json: [{ id: projectId, name: "Summary job", phase1_complete: true, phase2_complete: true, results_ready: true }] }));
  await page.route("**/api/job-plan?**", (route) => route.fulfill({ json: plan }));
  await page.route("**/api/result-status?**", (route) => route.fulfill({ json: {} }));
  await page.route("**/api/job-summary?**", (route) => route.fulfill({ json: typeof data === "function" ? data() : data }));
  await page.route("**/api/quick-fix", (route) => {
    posts.push({ url: "/api/quick-fix", body: route.request().postDataJSON() });
    return route.fulfill({ json: { applied: ["Balcony: not cooled."] } });
  });
  // Apply changes updates the load once (19 Dec 2026).
  await page.route("**/api/job-status?**", (route) => route.fulfill({ json: plan.status }));
  await page.route("**/api/job-calculation**", (route) => {
    if (route.request().method() === "POST") posts.push({ url: "/api/job-calculation", body: route.request().postDataJSON() });
    return route.fulfill({ json: { status: "done", phase: "full" } });
  });
  await page.route("**/api/drawing-tasks", (route) => {
    posts.push({ url: "/api/drawing-tasks", body: route.request().postDataJSON() });
    return route.fulfill({ json: { status: "running" } });
  });
  await page.goto(`/?preview=1#/job/${projectId}/${step}`);
  await expect(page.locator("[data-answer-total]")).toBeVisible();
  return posts;
}

test("the answer card shows the saved total, where it peaks, the suggestion and how complete it is", async ({ page }) => {
  await open(page);
  const card = page.locator(".job-answer");
  await expect(card.locator("[data-answer-total]")).toHaveText("21.7 kW");
  await expect(card).toContainText("Peak January 17:00");
  await expect(card).toContainText("Suggested system: 1 × 22 kW ducted");
  await expect(card).toContainText("16 of 21 cooled rooms counted");
  await expect(card.locator("[data-answer-badge]")).toHaveText("Current");
  await expect(card.locator("[data-completeness]")).toHaveText("Partial");
  await expect(card).toContainText("5 cooled rooms aren't counted yet (2 need an area, 3 have walls still being worked out)");
  // The three-stage bar marks problems; Review no longer has sub-tabs.
  await expect(page.locator('[data-stage="review"].job-step')).toHaveClass(/problem/);
  await expect(page.locator('[data-stage="read"].job-step')).toHaveClass(/problem/);
  await expect(page.locator(".job-subtabs")).toHaveCount(0);
});

test("the card is on every step", async ({ page }) => {
  await open(page, summary(), "drawings");
  await expect(page.locator("[data-job-summary] [data-answer-total]")).toHaveText("21.7 kW");
});

test("no result shows Not calculated, never a number", async ({ page }) => {
  await open(page, summary({ answer: { state: "none", headline: "Cooling load", total_kw: null, rooms_counted: 0, rooms_found: 0, note: "Not calculated yet: the drawings are still being read." },
                             completeness: { level: "none", text: "" }, todos: [], counts: { total: 0, by_step: {} } }));
  await expect(page.locator("[data-answer-total]")).toHaveText("Not calculated");
  await expect(page.locator("[data-answer-note]")).toContainText("the drawings are still being read");
  await expect(page.locator("[data-todo-none]")).toHaveText("Nothing left to check");
  await expect(page.locator(".job-answer")).not.toContainText("kW");
});

const reading = (note, failed = false) => summary({
  answer: { state: "none", headline: "Cooling load", total_kw: null, rooms_counted: 0, rooms_found: 0, note },
  completeness: { level: "none", text: "No load has been calculated yet." }, todos: [], counts: { total: 0, by_step: {} },
  coverage: [{ key: "rooms", label: "Rooms", tone: "todo", text: "No cooled rooms yet" }], reading: true, read_failed: failed,
});

test("a job still being read says so and never claims the checking is done or shows an error", async ({ page }) => {
  await open(page, reading("Archie is still reading the drawings."));
  const card = page.locator(".job-answer");
  await expect(card.locator("[data-answer-note]")).toHaveText("Archie is still reading the drawings.");
  await expect(card).not.toContainText("Nothing left to check");
  await expect(card).not.toContainText("No cooled rooms yet");
  await expect(page.locator("[data-todo-none]")).toHaveCount(0);
  await expect(page.locator("[data-job-summary]")).not.toContainText("couldn't load");
});

test("a first read that stopped says so in one plain sentence", async ({ page }) => {
  await open(page, reading("Reading the PDF stopped.", true));
  await expect(page.locator(".job-answer [data-answer-note]")).toHaveText("Reading the PDF stopped.");
  await expect(page.locator(".job-answer")).not.toContainText("Nothing left to check");
});

test("an out-of-date load offers to update it from the card", async ({ page }) => {
  const stale = summary({
    answer: { ...summary().answer, state: "stale", note: "Out of date: rooms were changed after it was calculated." },
    todos: [todo("stale", "update_load", "blocks", "The load is out of date", { actions: [{ type: "recalculate", phase: "full", label: "Update the load" }] }), ...summary().todos],
  });
  await open(page, stale);
  await expect(page.locator("[data-answer-badge]")).toHaveText("Out of date");
  await expect(page.locator('.job-answer [data-action="recalculate"]')).toHaveText("Update the load");
  // The update isn't repeated as a row in the list.
  await page.locator("[data-todo-toggle]").click();
  await expect(page.locator('[data-todo="stale"]')).toHaveCount(0);
});

test("a card whose only to-do is the update shows nothing left to check, not an empty list", async ({ page }) => {
  // Codex review, 9 Dec 2026: "1 thing to check" opened nothing and threw, because the update is the card's button.
  const errors = [];
  page.on("pageerror", (error) => errors.push(error.message));
  await open(page, summary({
    answer: { ...summary().answer, state: "building_only" },
    todos: [todo("full_load", "update_load", "blocks", "People, lights and appliances aren't included yet",
                 { actions: [{ type: "recalculate", phase: "full", label: "Work out the full load" }] })],
  }));
  await expect(page.locator('.job-answer [data-action="recalculate"]')).toHaveText("Work out the full load");
  await expect(page.locator("[data-todo-toggle]")).toHaveCount(0);
  await expect(page.locator("[data-todo-none]")).toHaveText("Nothing left to check");
  expect(errors).toEqual([]);
});

test("the list opens, is ordered as given, and shows four before Show more", async ({ page }) => {
  await open(page);
  const list = page.locator("[data-todo-list]");
  await expect(list).toBeHidden();
  await page.locator("[data-todo-toggle]").click();
  await expect(list).toBeVisible();
  await expect(page.locator("[data-todo-toggle]")).toHaveAttribute("aria-expanded", "true");
  await expect(list.locator("[data-todo]:visible")).toHaveCount(4);
  await expect(list.locator("[data-todo]").first()).toContainText("Type the area of Bedroom 1");
  await expect(list.locator('[data-todo="area:bed"] .job-todo-severity')).toHaveText("Not in the total");
  await expect(list.locator('[data-todo="outdoor:bal"] [data-todo-impact]')).toHaveText("Adds 2.3 kW to the total now");
  await expect(list.locator('[data-todo="size:master"] [data-todo-impact]')).toHaveCount(0);
  await list.locator("[data-todo-more]").click();
  await expect(list.locator("[data-todo]:visible")).toHaveCount(6);
  await expect(list.locator('[data-todo="equipment"] a')).toHaveAttribute("href", `#/job/${projectId}/operating`);
});

test("fixes save through the quick-fix endpoint with the room's id", async ({ page }) => {
  const posts = await open(page);
  await page.locator("[data-todo-toggle]").click();
  const area = page.locator('[data-todo="area:bed"]');
  await area.locator('[data-action="area"]').click();
  await expect(area.locator("[data-todo-message]")).toHaveText("Type the area in m² first.");
  await area.locator('[data-input="area"]').fill("12.5");
  await area.locator('[data-action="area"]').click();
  await page.getByRole("button", { name: "Apply changes" }).click();
  await expect(page.locator("[data-summary-flash]")).toContainText("Saved, and the load is up to date.");
  expect(posts[0]).toEqual({ url: "/api/quick-fix", body: { project_id: projectId, rooms: [{ room_id: "room-use:unassigned-level:bedroom-1", area_m2: 12.5 }], reviewer: "To-do list" } });
});

test("not cooled, rename and retry send the right requests", async ({ page }) => {
  // Since 19 Dec 2026 answers are kept until Apply changes, which sends them in one request; Try again isn't an answer
  // and still goes at once.
  const posts = await open(page);
  await page.locator("[data-todo-toggle]").click();
  await page.locator('[data-todo="outdoor:bal"] [data-action="cooled"]').click();
  const master = page.locator('[data-todo="size:master"]');
  await master.locator("summary", { hasText: "Rename" }).click();
  await master.locator('[data-input="name"]').fill("Ensuite");
  await master.locator('[data-action="rename"]').click();
  expect(posts).toEqual([]);
  await page.getByRole("button", { name: "Apply changes" }).click();
  await expect.poll(() => posts.length).toBe(2);
  expect(posts[0].body.rooms).toEqual([{ room_id: "room-use:ground-floor:balcony", cooled: false }, { room_id: "room-use:first-floor:master-bedroom", name: "Ensuite" }]);
  expect(posts[1].url).toBe("/api/job-calculation");
  // After a save the step is drawn again with what was saved (the list stays open).
  await expect(page.locator("[data-summary-flash]")).toContainText("Balcony: not cooled.");
  await expect(page.locator("[data-todo-list]")).toBeVisible();
  await expect(page.locator('[data-todo="size:master"] details[open]')).toHaveCount(0);
  await page.locator('[data-todo="tasks"] [data-action="retry"]').click();
  await expect.poll(() => posts.length).toBe(3);
  expect(posts[2]).toEqual({ url: "/api/drawing-tasks", body: { project_id: projectId, action: "resume" } });
});

test("split pieces join from the list through the join endpoint", async ({ page }) => {
  const posts = [];
  const data = summary({
    todos: [todo("split:ff:ensuite", "split_room", "check", "Ensuite was read as 5 pieces (11.4 m² together)", {
      actions: [{ type: "join", room_ids: ["e", "e1", "e2"], name: "Ensuite", label: "Join into one room" }, { type: "link", step: "rooms", label: "Check on the plan" }],
    })],
    counts: { total: 1, check: 1, by_step: { rooms: 1 } },
  });
  await page.route("**/api/room-join", (route) => {
    posts.push(route.request().postDataJSON());
    return route.fulfill({ json: { applied: ["Ensuite (3 pieces) is one room."] } });
  });
  await open(page, data);
  await page.locator("[data-todo-toggle]").click();
  await page.locator('[data-action="join"]').click();
  await page.getByRole("button", { name: "Apply changes" }).click();
  await expect(page.locator("[data-summary-flash]")).toContainText("Ensuite (3 pieces) is one room.");
  expect(posts[0]).toEqual({ project_id: projectId, action: "join", room_ids: ["e", "e1", "e2"], name: "Ensuite", reviewer: "To-do list" });
});

test("a summary that fails to load says so without breaking the step", async ({ page }) => {
  await page.route("**/api/projects", (route) => route.fulfill({ json: [{ id: projectId, name: "Summary job", phase1_complete: true }] }));
  await page.route("**/api/job-plan?**", (route) => route.fulfill({ json: plan }));
  await page.route("**/api/job-summary?**", (route) => route.fulfill({ status: 400, json: { error: "Project was not found." } }));
  await page.goto(`/?preview=1#/job/${projectId}/rooms`);
  await expect(page.locator("[data-job-summary]")).toContainText("The summary couldn't load: Project was not found.");
  await expect(page.locator(".job-steps")).toBeVisible();
});

test("a load that isn't ready for sizing is drawn hollow with one reason", async ({ page }) => {
  const reason = "This figure leaves out every window. Glass is usually the largest summer load, so the real answer will be much higher.";
  await open(page, summary({ answer: { ...summary().answer, state: "current", total_kw: 5.94, note: "The saved calculation is current.",
                                       ready_for_sizing: false, not_ready_reason: reason } }));
  const card = page.locator(".job-answer");
  await expect(card.locator("[data-answer-total]")).toHaveText("5.9 kW");
  await expect(card.locator("[data-answer-total]")).toHaveClass(/\bhollow\b/);
  await expect(card.locator("[data-answer-badge]")).toHaveText("Not ready for sizing");
  await expect(card.locator("[data-answer-note]")).toHaveText(reason);
  await expect(card.locator(".job-answer-note")).toHaveCount(1);
  await expect(card.locator("[data-completeness]")).toHaveCount(0);
  await expect(card).not.toContainText("Building only");
  await expect(card).toContainText("Peak January 17:00");
});

test("a building-only load that isn't ready says why, without a Building only badge", async ({ page }) => {
  await open(page, summary({ answer: { ...summary().answer, state: "building_only", total_kw: 4.2, ready_for_sizing: false,
                                       not_ready_reason: "People, lights and appliances aren't included yet." } }));
  await expect(page.locator("[data-answer-badge]")).toHaveText("Not ready for sizing");
  await expect(page.locator("[data-answer-total]")).toHaveClass(/\bhollow\b/);
  await expect(page.locator(".job-answer")).not.toContainText("Building only");
});

test("a load ready for sizing is solid and says so", async ({ page }) => {
  await open(page, summary({ answer: { ...summary().answer, ready_for_sizing: true, not_ready_reason: "" },
                             completeness: { level: "complete", text: "Complete: all 16 cooled rooms counted." } }));
  await expect(page.locator("[data-answer-total]")).toHaveText("21.7 kW");
  await expect(page.locator("[data-answer-total]")).not.toHaveClass(/\bhollow\b/);
  await expect(page.locator("[data-answer-badge]")).toHaveText("Ready for sizing");
  await expect(page.locator("[data-completeness]")).toHaveCount(0);
});

test("while calculating or before any result there is no hollow figure", async ({ page }) => {
  await open(page, summary({ answer: { state: "none", headline: "Cooling load", total_kw: null, rooms_counted: 0, rooms_found: 0,
                                       note: "Not calculated yet.", ready_for_sizing: false, not_ready_reason: "" },
                             completeness: { level: "none", text: "" }, todos: [], counts: { total: 0, by_step: {} } }));
  await expect(page.locator("[data-answer-total]")).toHaveText("Not calculated");
  await expect(page.locator("[data-answer-total]")).not.toHaveClass(/\bhollow\b/);
  await expect(page.locator("[data-answer-badge]")).toHaveText("Not calculated");
  await page.unrouteAll({ behavior: "ignoreErrors" });
  await open(page, summary({ answer: { ...summary().answer, state: "working", ready_for_sizing: false, not_ready_reason: "" } }));
  await expect(page.locator("[data-answer-badge]")).toHaveText("Updating");
  await expect(page.locator("[data-answer-total]")).not.toHaveClass(/\bhollow\b/);
});
