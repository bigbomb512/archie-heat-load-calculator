import { expect, test } from "@playwright/test";
import { mockDesk, plan, projectId, summary } from "./review-desk-fixtures.mjs";

// Task 3.2, fix round 1: every path that starts the full load waits for the calculation, then for the saved view the
// calculation produces, before it refreshes the page.
//
// Server behaviour mirrored (reproduced on the sample house with the real server):
//  - POST /api/job-calculation {phase:"full"} answers "running"; GET answers "running" and then "done"
//    (backend/calculation_service.start, job_runner.start).
//  - Once the job file says "done" its worker process is still saving the new view for about ten seconds, and
//    GET /api/job-summary meanwhile answers the OLD saved view with view_updating: true
//    (calculation_service.view_updating, ai_preliminary_service._checked_workspace_view).
//  - A GET /api/job-calculation can also fail once while the run rewrites its files (HTTP 400 {error}).
const cooled = { rooms_found: 4, rooms_counted: 3, ready_for_sizing: true, not_ready_reason: "", month: "January", hour: 17 };
const old = () => summary({ answer: { ...summary().answer, ...cooled, state: "stale", total_kw: 13.9 }, todos: [] });
const fresh = () => summary({ answer: { ...summary().answer, ...cooled, state: "current", total_kw: 17.5 }, todos: [] });

async function setup(page, { updatingReads = 0 } = {}) {
  const state = { finished: false, updating: updatingReads, posts: [], summaryReads: 0 };
  const rooms = [{ ...plan.rooms[0], final_kw: 1.2, final_w_m2: 75 }, { ...plan.rooms[1], final_kw: null, final_w_m2: null }];
  const currentPlan = () => ({ ...plan, rooms, final_report: { included_scope_peak: { final_design_total_kw: 13.9 }, room_peaks: [] }, status: { ...plan.status, result_stale: !state.finished, phase1_complete: true, phase2_complete: true, results_ready: true,
    result_exists: true, dwelling: false } });
  await mockDesk(page, { currentPlan: currentPlan() });
  await page.route("**/api/projects", (route) => route.fulfill({ json: [{ ...currentPlan().status, id: projectId, name: "Tran Residence" }] }));
  await page.route("**/api/job-plan?**", (route) => route.fulfill({ json: currentPlan() }));
  await page.route("**/api/job-status?**", (route) => route.fulfill({ json: currentPlan().status }));
  await page.route("**/api/job-summary?**", (route) => {
    state.summaryReads += 1;
    if (!state.finished) return route.fulfill({ json: old() });
    if (state.updating > 0) { state.updating -= 1; return route.fulfill({ json: { ...old(), view_updating: true } }); }
    return route.fulfill({ json: fresh() });
  });
  await page.route("**/api/job-calculation**", (route) => {
    if (route.request().method() === "POST") {
      state.posts.push(route.request().postDataJSON());
      return route.fulfill({ json: { status: "running", phase: "full" } });
    }
    state.finished = true;
    return route.fulfill({ json: { status: "done", phase: "full" } });
  });
  return state;
}
// Shortens the wait so the "still saving" cases don't take 40 s (the page's own module instance).
const shortWait = (page) => page.evaluate(async () => {
  const module = await import("/frontend/js/job/calculation.js");
  module.FRESH_WAIT.tries = 2;
  module.FRESH_WAIT.ms = 50;
});
const STILL_SAVING = "Archie is still saving the new figures. Refresh the page in a moment.";

const paths = {
  summary: { step: "rooms", button: '[data-action="recalculate"]', line: "[data-summary-flash]", total: "[data-answer-total]", stays: true },
  results: { step: "results", button: "#job-update-final", line: "#job-update-status", total: "[data-answer-total]", stays: true },
  operating: { step: "operating", button: "#job-update-equipment-result", line: "#job-full-calculation", total: "[data-answer-total]", stays: true },
};

for (const [name, path] of Object.entries(paths)) {
  test(`${name}: the figure is the new one after the full load, though the first summary is the old saved view`, async ({ page }) => {
    const state = await setup(page, { updatingReads: 2 });
    if (name === "summary") {
      // The card's button exists only while the saved load is out of date.
      await page.route("**/api/job-summary?**", (route) => {
        if (!state.finished) return route.fulfill({ json: summary({ answer: { ...summary().answer, ...cooled, state: "stale", total_kw: 13.9 },
          todos: [{ id: "stale", kind: "update_load", severity: "blocks", title: "The load is out of date", detail: "", step: "results", room: null, impact: null,
                    actions: [{ type: "recalculate", phase: "full", label: "Update the load" }] }] }) });
        if (state.updating > 0) { state.updating -= 1; return route.fulfill({ json: { ...old(), view_updating: true } }); }
        return route.fulfill({ json: fresh() });
      });
    }
    await page.goto(`/?preview=1#/job/${projectId}/${path.step}`);
    await expect(page.locator(path.button).first()).toBeVisible();
    await expect(page.locator(path.total).first()).toHaveText("13.9 kW");
    await page.locator(path.button).first().click();
    await expect(page.locator("[data-answer-total]").first()).toHaveText("17.5 kW", { timeout: 20000 });
    expect(state.updating).toBe(0);
    expect(state.posts).toHaveLength(1);
    await expect(page.getByText(STILL_SAVING)).toHaveCount(0);
  });

  test(`${name}: when the new figures are still not saved it says so in one plain line`, async ({ page }) => {
    const state = await setup(page, { updatingReads: 1000 });
    if (name === "summary") {
      await page.route("**/api/job-summary?**", (route) => route.fulfill({ json: state.finished ? { ...old(), view_updating: true,
        todos: [] } : summary({ answer: { ...summary().answer, ...cooled, state: "stale", total_kw: 13.9 },
          todos: [{ id: "stale", kind: "update_load", severity: "blocks", title: "The load is out of date", detail: "", step: "results", room: null, impact: null,
                    actions: [{ type: "recalculate", phase: "full", label: "Update the load" }] }] }) }));
    }
    await page.goto(`/?preview=1#/job/${projectId}/${path.step}`);
    await expect(page.locator(path.button).first()).toBeVisible();
    await shortWait(page);
    await page.locator(path.button).first().click();
    await expect(page.getByText(STILL_SAVING)).toHaveCount(1, { timeout: 10000 });
  });
}

// The Fix tab (and, through the same updateLoadAfterFixes, the room page's rename) updates the building load, then the
// final load. Server behaviour as above, for both phases.
async function openFix(page, state) {
  const fixStatus = { id: projectId, name: "Tran Residence", stage: "results", drawings_confirmed: true, phase1_complete: true, phase2_complete: true,
                      results_ready: true, result_stale: false, result_exists: true, needs_you: {} };
  await page.route("**/api/quick-fix?**", (route) => route.fulfill({ json: {
    rooms: [{ room_id: "r-living", label: "Living", name: "Living", level: "Ground Floor", area_m2: 30, area_label: "", use_id: "living", people: 4,
              kind: "comfort", can_cool: true, cooled: true, windows: { count: 0, area_m2: 0, glass: [], blinds: [], shade: [] }, window_fix: {} }],
    uses: { living: "Living room" }, blinds: [], shade_kinds: [], glass_presets: [], every_window: {}, status: fixStatus } }));
  await page.route("**/api/quick-fix", (route) => route.fulfill({ json: { applied: ["Living is shown as Lounge."] } }));
  await page.goto(`/?preview=1#/job/${projectId}/fix`);
  await expect(page.locator("#job-fix-form")).toBeVisible();
  await page.locator('tr[data-room="r-living"] [data-field="name"]').fill("Lounge");
}

test("fix: the page it opens shows the new figure, though the first summary is the old saved view", async ({ page }) => {
  const state = await setup(page, { updatingReads: 2 });
  await openFix(page, state);
  await page.locator("#job-fix-save").click();
  await expect(page).toHaveURL(new RegExp(`#/job/${projectId}/results$`), { timeout: 20000 });
  await expect(page.locator("[data-answer-total]").first()).toHaveText("17.5 kW", { timeout: 20000 });
  expect(state.updating).toBe(0);
});

test("fix: when the new figures are still not saved it says so and stays on the tab", async ({ page }) => {
  const state = await setup(page, { updatingReads: 1000 });
  await openFix(page, state);
  await shortWait(page);
  await page.locator("#job-fix-save").click();
  await expect(page.locator("#job-fix-status")).toHaveText(STILL_SAVING, { timeout: 10000 });
  await expect(page).toHaveURL(new RegExp(`#/job/${projectId}/fix$`));
});

// Fix wave C, finding F: a summary check that fails (HTTP 400 while the files are rewritten) says nothing about whether
// the new figures are saved. It is "not known yet": the wait goes on (it counts toward the limit), never "fresh".
test("results: a failed summary check after the load is not taken as the new figures", async ({ page }) => {
  const state = await setup(page, { updatingReads: 2 });
  let failures = 0;
  await page.route("**/api/job-summary?**", (route) => {
    state.summaryReads += 1;
    if (!state.finished) return route.fulfill({ json: old() });
    if (failures < 1) { failures += 1; return route.fulfill({ status: 400, json: { error: "The file changed while it was read." } }); }
    if (state.updating > 0) { state.updating -= 1; return route.fulfill({ json: { ...old(), view_updating: true } }); }
    return route.fulfill({ json: fresh() });
  });
  await page.goto(`/?preview=1#/job/${projectId}/results`);
  await expect(page.locator("#job-update-final")).toBeVisible();
  await page.locator("#job-update-final").click();
  await expect(page.locator("[data-answer-total]").first()).toHaveText("17.5 kW", { timeout: 20000 });
  expect(failures).toBe(1);
  expect(state.updating).toBe(0);
});

test("results: summary checks that keep failing end in the still-saving line, not the old figures as new", async ({ page }) => {
  const state = await setup(page);
  await page.route("**/api/job-summary?**", (route) => {
    if (!state.finished) return route.fulfill({ json: old() });
    return route.fulfill({ status: 400, json: { error: "The file changed while it was read." } });
  });
  await page.goto(`/?preview=1#/job/${projectId}/results`);
  await expect(page.locator("#job-update-final")).toBeVisible();
  await shortWait(page);
  await page.locator("#job-update-final").click();
  await expect(page.locator("#job-update-status")).toHaveText(STILL_SAVING, { timeout: 10000 });
});

// Fix wave C, minor M3: whenever the summary says the saved view is still being updated, the card says so in one short
// line, and not again beside the still-saving line after a wait ran out.
test("the card says the new figures are being saved while the summary says so", async ({ page }) => {
  await setup(page);
  await page.route("**/api/job-summary?**", (route) => route.fulfill({ json: { ...old(), view_updating: true } }));
  await page.goto(`/?preview=1#/job/${projectId}/rooms`);
  await expect(page.locator("[data-view-updating]")).toHaveText("Saving the new figures…");
  await expect(page.getByText("Saving the new figures…")).toHaveCount(1);
});

test("summary: after the wait runs out the card's saving line isn't repeated beside the still-saving line", async ({ page }) => {
  const state = await setup(page, { updatingReads: 1000 });
  await page.route("**/api/job-summary?**", (route) => route.fulfill({ json: state.finished ? { ...old(), view_updating: true,
    todos: [] } : summary({ answer: { ...summary().answer, ...cooled, state: "stale", total_kw: 13.9 },
      todos: [{ id: "stale", kind: "update_load", severity: "blocks", title: "The load is out of date", detail: "", step: "results", room: null, impact: null,
                actions: [{ type: "recalculate", phase: "full", label: "Update the load" }] }] }) }));
  await page.goto(`/?preview=1#/job/${projectId}/rooms`);
  await expect(page.locator('[data-action="recalculate"]').first()).toBeVisible();
  await shortWait(page);
  await page.locator('[data-action="recalculate"]').first().click();
  await expect(page.getByText(STILL_SAVING)).toHaveCount(1, { timeout: 10000 });
  await expect(page.locator("[data-view-updating]")).toHaveCount(0);
});
