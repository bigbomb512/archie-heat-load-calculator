import { expect, test } from "@playwright/test";

// Task 3.2: after "Work out the full load" finishes, the page shows the new figure without a reload.
const projectId = "full-load-job";

const plan = {
  project_id: projectId,
  status: { id: projectId, name: "Full load job", results_ready: true, result_stale: false, phase1_complete: true, phase2_complete: true, needs_you: {} },
  pages: [], outlines: [], rooms: [], final_report: {},
};

const fullLoadTodo = { id: "full_load", kind: "update_load", severity: "blocks", title: "People, lights and appliances aren't included yet",
  detail: "x", step: "rooms", room: null, impact: null,
  actions: [{ type: "recalculate", phase: "full", label: "Work out the full load" }] };

// What /api/job-summary says before the full load (building only) and after (current).
const before = { project_id: projectId, answer: { state: "building_only", headline: "Cooling load", total_kw: 13.9, rooms_counted: 0, rooms_found: 15, note: "" },
  completeness: { level: "partial", text: "" }, todos: [fullLoadTodo], counts: { total: 1, blocks: 1, by_step: { rooms: 1 } }, uses: {} };
const after = { project_id: projectId, answer: { state: "current", headline: "Cooling load", total_kw: 17.5, rooms_counted: 15, rooms_found: 15, note: "" },
  completeness: { level: "complete", text: "" }, todos: [], counts: { total: 0, by_step: {} }, uses: {} };

async function open(page, step, polls = ["running", "done"], updatingReads = 0) {
  // Server behaviour mirrored (backend/calculation_service.start -> job_runner.start): POST for phase "full" returns the new
  // job as "queued" (a run already going comes back "running", deduplicated); GET then reports "running" until the job
  // finishes with "done". The saved summary changes only once the job is done.
  const state = { gets: 0, posts: [], finished: false, updating: updatingReads };
  // Before the full load the job has only the building load (results_ready false); the saved flags change once it is done.
  await page.route("**/api/projects", (route) => route.fulfill({ json: [{ id: projectId, name: "Full load job", phase1_complete: true, phase2_complete: state.finished, results_ready: state.finished }] }));
  await page.route("**/api/job-plan?**", (route) => route.fulfill({ json: { ...plan, status: { ...plan.status, results_ready: state.finished, phase2_complete: state.finished } } }));
  await page.route("**/api/result-status?**", (route) => route.fulfill({ json: {} }));
  await page.route("**/api/job-summary?**", (route) => {
    // Real server (reproduced on the sample house): the calculation file says "done" while its worker process is still
    // saving the new view (ai_preliminary_service._checked_workspace_view), so for a few seconds /api/job-summary
    // serves the OLD saved view, now flagged view_updating (job_summary_service.get).
    if (state.finished && state.updating > 0) { state.updating -= 1; return route.fulfill({ json: { ...before, view_updating: true } }); }
    return route.fulfill({ json: state.finished ? after : before });
  });
  await page.route("**/api/job-calculation**", (route) => {
    if (route.request().method() === "POST") {
      state.posts.push(route.request().postDataJSON());
      return route.fulfill({ json: { status: "queued", phase: "full" } });
    }
    const next = polls[Math.min(state.gets, polls.length - 1)];
    state.gets += 1;
    // GET /api/job-calculation also reads the readiness files the run is rewriting; a poll that lands mid-write comes
    // back as a product error (HTTP 400 with {error}) and the next poll is fine.
    if (next === "error") return route.fulfill({ status: 400, json: { error: "Could not read the saved inputs." } });
    if (next === "done") state.finished = true;
    return route.fulfill({ json: { status: next, phase: "full" } });
  });
  await page.goto(`/?preview=1#/job/${projectId}/${step}`);
  await expect(page.locator("[data-answer-total]").first()).toHaveText("13.9 kW");
  return state;
}

for (const step of ["rooms", "rooms/room-a", "drawings"]) {
  test(`full load refreshes the figure when it finishes (${step})`, async ({ page }) => {
    const state = await open(page, step);
    await page.locator('[data-action="recalculate"]').first().click();
    await expect(page.locator("[data-answer-total]").first()).toHaveText("17.5 kW", { timeout: 15000 });
    expect(state.posts).toEqual([{ project_id: projectId, phase: "full", reviewer: "To-do list" }]);
    await expect(page.locator("[data-answer-badge]").first()).toHaveText("Current");
  });
}

test("one failed status check while the full load runs does not stop the refresh", async ({ page }) => {
  const state = await open(page, "rooms", ["running", "error", "running", "done"]);
  await page.locator('[data-action="recalculate"]').first().click();
  await expect(page.locator("[data-answer-total]").first()).toHaveText("17.5 kW", { timeout: 15000 });
  expect(state.posts).toHaveLength(1);
});

test("the figure still updates when the first summary after the load is the old saved view", async ({ page }) => {
  const state = await open(page, "rooms", ["running", "done"], 2);
  await page.locator('[data-action="recalculate"]').first().click();
  await expect(page.locator("[data-answer-total]").first()).toHaveText("17.5 kW", { timeout: 20000 });
  await expect(page.locator("[data-answer-badge]").first()).toHaveText("Current");
  expect(state.updating).toBe(0);
});
