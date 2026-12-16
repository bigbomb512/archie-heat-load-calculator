import { expect, test } from "@playwright/test";
import { mockDesk, openDesk, plan, projectId, summary } from "./review-desk-fixtures.mjs";

// Read page layout A (mockup read-page-plan.png): four plain steps on the left, the plan on the right, the AI detail
// behind one "What the AI is doing" disclosure. All API responses are local fixtures; POSTs are recorded, never sent.
const DONE = {
  "new-job": { state: "done", step_state: "done", drawings_ready: true, pages: 2 },
  "page-reading": { status: "done", step_state: "done", pages_read: 2, page_count: 2 },
  "page-extraction": { status: "done", step_state: "done", findings: [] },
  "drawing-tasks": { status: "done", step_state: "done", answered: 3 },
  "skill-workflow": { status: "done", step_state: "done", subskills: [] },
  "phase1-supervisor": { status: "done", step_state: "done", exceptions: [] },
  "job-calculation": { status: "done", step_state: "done" },
};

// stages: an object whose values may change during the test (each GET reads the current value).
async function read(page, { stages = {}, done = false, currentPlan = plan, data = summary({ todos: [], counts: { total: 2, by_step: {} } }), clock = false, hold = null } = {}) {
  await mockDesk(page, { currentPlan: { ...currentPlan, status: { ...currentPlan.status, stage: "drawings", phase1_complete: done } }, data });
  const live = Object.assign(stages, { ...DONE, ...stages });
  const posts = [];
  for (const endpoint of Object.keys(DONE)) {
    await page.route(`**/api/${endpoint}**`, async (route) => {
      if (route.request().method() === "POST") {
        posts.push({ endpoint, body: route.request().postDataJSON() });
        if (hold) await hold.promise;
        return route.fulfill({ json: { ...live[endpoint], step_state: "stopping" } });
      }
      return route.fulfill({ json: live[endpoint] });
    });
  }
  if (clock) await page.clock.install();
  await openDesk(page, "drawings");
  return { posts, live };
}

const intersects = (a, b) => a.x < b.x + b.width && b.x < a.x + a.width && a.y < b.y + b.height && b.y < a.y + a.height;

test("finished job shows one status and one Go to Review", async ({ page }) => {
  await read(page, { done: true });
  await expect(page.getByText("The drawings are read", { exact: true })).toHaveCount(1);
  await expect(page.getByText("The building loads are worked out.")).toHaveCount(0);
  const go = page.getByRole("link", { name: "Go to Review" });
  await expect(go).toHaveCount(1);
  await expect(go).toHaveAttribute("href", `#/job/${projectId}/rooms`);
  const facts = page.locator("[data-read-facts]");
  await expect(facts).toContainText("3rooms");
  await expect(facts).toContainText("1 of 3windows on walls");
  await expect(facts).toContainText("0to check");   // the checklist's own count (no to-dos listed), not counts.total (Phase B, F)
  await expect(page.locator("[data-read-step]")).toHaveCount(4);
  await expect(page.locator("[data-read-step].done")).toHaveCount(4);
  await expect(page.getByRole("heading", { name: "What Archie found" })).toBeVisible();
  await expect(page.locator("[data-read-bar]")).toHaveCount(0);
  await expect(page.getByRole("button", { name: /Stop/ })).toHaveCount(0);
});

test("room list appears once", async ({ page }) => {
  await read(page, { done: true });
  const named = page.getByText("Rooms named on the drawings");
  await expect(named).toHaveCount(1);
  const detail = page.locator("[data-read-detail]");
  await expect(detail).toHaveJSProperty("tagName", "DETAILS");
  await expect(detail).toHaveJSProperty("open", false);
  await expect(detail.getByText("Rooms named on the drawings")).toHaveCount(1);
  await expect(detail.locator(":scope > summary")).toHaveText("What the AI is doing");
  await expect(named).toBeHidden();
  await expect(page.locator(".job-room-list")).toHaveCount(0);
});

test("plan key doesn't overlap the site block", async ({ page }) => {
  await read(page, { done: true });
  await page.locator("[data-read-detail] > summary").click();
  const key = page.locator(".job-plan-key");
  await expect(key).toHaveCount(1);
  await expect(key).toBeVisible();
  const keyBox = await key.boundingBox();
  const siteBox = await page.locator("[data-read-detail] .job-facts").boundingBox();
  const planBox = await page.locator(".job-read-plan .job-plan-page:not([hidden])").boundingBox();
  expect(siteBox).not.toBeNull();
  expect(intersects(keyBox, siteBox)).toBe(false);
  expect(intersects(keyBox, planBox)).toBe(false);
  expect(keyBox.y).toBeGreaterThanOrEqual(planBox.y + planBox.height);
  // One row under the plan: every key item on the same line.
  const tops = await key.locator(".job-legend > span").evaluateAll((items) => items.map((item) => Math.round(item.getBoundingClientRect().top)));
  expect(new Set(tops).size).toBe(1);
});

// Ruling, fix round 1: no Stop button (the server has no stop; its restart re-runs paid work).
test("running job shows the current step spinning and no Stop", async ({ page }) => {
  // Ground floor traced; the first floor's rooms have no outline yet.
  const running = { ...plan, rooms: plan.rooms.map((room) => room.level === "First" ? { ...room, has_outline: false } : room),
    outlines: plan.outlines.filter((outline) => outline.page === 1) };
  await read(page, { currentPlan: running, stages: {
    "drawing-tasks": { status: "running", step_state: "active", job_id: "run-7", current_task_label: "Trace Living",
      task_number: 1, tasks_in_round: 3, rounds: 1, recovery: { action: "restart", label: "Restart this step", reason: "" } },
    "skill-workflow": { status: "none", step_state: "waiting" },
    "phase1-supervisor": { status: "none", step_state: "waiting" },
    "job-calculation": { status: "none", step_state: "waiting", readiness: { ready: false } },
  } });
  await expect(page.locator("[data-read-status] h1")).toHaveText("Archie is reading the drawings");
  await expect(page.locator("[data-read-status]")).toContainText("You can close this page; it keeps going.");
  const trace = page.locator('[data-read-step="trace"]');
  await expect(trace).toHaveClass(/\bnow\b/);
  await expect(trace).toContainText("Ground floor: 2 rooms · First floor: tracing now");
  const spinner = trace.locator(".job-read-icon");
  await expect(spinner).toBeVisible();
  expect(await spinner.evaluate((node) => getComputedStyle(node).animationName)).toBe("job-spin");
  await expect(page.locator('[data-read-step="pages"]')).toHaveClass(/\bdone\b/);
  await expect(page.locator('[data-read-step="check"]')).toHaveClass(/\bwait\b/);
  await expect(page.locator("[data-read-bar]")).toHaveAttribute("aria-valuenow", "1");
  await expect(page.getByRole("heading", { name: "Found so far" })).toBeVisible();
  await expect(page.getByRole("tab", { name: "Ground" })).toHaveAttribute("aria-selected", "true");
  await expect(page.getByRole("tab", { name: "First · tracing…" })).toBeDisabled();
  await expect(page.getByRole("link", { name: "Go to Review" })).toHaveCount(0);
  await expect(page.getByRole("button", { name: /Stop/ })).toHaveCount(0);
  await expect(page.locator("[data-read-stop-slot], .job-read-stop")).toHaveCount(0);
});

test("stopped step shows Try again that posts the retry", async ({ page }) => {
  const { posts } = await read(page, { stages: {
    "drawing-tasks": { status: "failed", step_state: "failed", problem: "timeout", recovery: { action: "resume", label: "Try again", reason: "" } },
    "skill-workflow": { status: "none", step_state: "waiting" },
    "phase1-supervisor": { status: "none", step_state: "waiting" },
    "job-calculation": { status: "none", step_state: "waiting", readiness: { ready: false } },
  } });
  await expect(page.locator("[data-read-status] h1")).toHaveText("Archie stopped");
  const trace = page.locator('[data-read-step="trace"]');
  await expect(trace).toHaveClass(/\bstopped\b/);
  await expect(trace.locator(".job-read-icon")).toHaveText("!");
  await expect(trace.locator(".job-read-note")).toHaveText("Tracing the rooms stopped before it finished. Nothing is lost; Archie carries on from where it stopped.");
  // The reason is said once on the screen.
  await expect(page.getByText("Nothing is lost; Archie carries on from where it stopped.")).toHaveCount(1);
  await trace.getByRole("button", { name: "Try again" }).click();
  await expect.poll(() => posts.length).toBe(1);
  expect(posts[0]).toEqual({ endpoint: "drawing-tasks", body: { project_id: projectId, action: "resume" } });   // the stage's own action (Phase B, A)
  await expect(page.getByRole("button", { name: /Stop/ })).toHaveCount(0);
});

test("a stopped calculation's Try again posts the stage list's Phase 1 request", async ({ page }) => {
  const { posts } = await read(page, { stages: {
    "job-calculation": { status: "failed", step_state: "failed", readiness: { ready: true }, recovery: { label: "Try again" } },
  } });
  await page.locator('[data-read-step="load"]').getByRole("button", { name: "Try again" }).click();
  await expect.poll(() => posts.length).toBe(1);
  expect(posts[0]).toEqual({ endpoint: "job-calculation", body: { project_id: projectId, phase: "phase1_base_room", reviewer: "Job workspace" } });
});

test("a started job with no preparation run offers its Check and resume", async ({ page }) => {
  const { posts } = await read(page, { stages: {
    "new-job": { awaiting_start: false, state: "not_started", step_state: "waiting", drawings_ready: false, job: {}, preparation: {},
      recovery: { action: "resume", label: "Check and resume", reason: "" } },
    "page-reading": { status: "none", step_state: "waiting" },
    "page-extraction": { status: "none", step_state: "waiting" },
    "drawing-tasks": { status: "none", step_state: "waiting" },
    "skill-workflow": { status: "none", step_state: "waiting" },
    "phase1-supervisor": { status: "none", step_state: "waiting" },
    "job-calculation": { status: "none", step_state: "waiting", readiness: { ready: false } },
  } });
  await expect(page.locator("[data-read-status] h1")).toHaveText("Waiting to read the drawings");
  const pages = page.locator('[data-read-step="pages"]');
  await expect(pages).toContainText("Getting ready to read the pages");
  await pages.getByRole("button", { name: "Check and resume" }).click();
  await expect.poll(() => posts.length).toBe(1);
  expect(posts[0]).toEqual({ endpoint: "new-job", body: { project_id: projectId, action: "resume" } });
});

test("page does not navigate on finish", async ({ page }) => {
  const stages = { "job-calculation": { status: "running", step_state: "active", step_label: "Working out the load" } };
  const { live } = await read(page, { stages });
  await expect(page.locator("[data-read-status] h1")).toHaveText("Archie is reading the drawings");
  await expect(page.locator('[data-read-step="load"]')).toHaveClass(/\bnow\b/);
  live["job-calculation"] = { status: "done", step_state: "done" };
  await expect(page.locator("[data-read-status] h1")).toHaveText("The drawings are read", { timeout: 15_000 });
  await page.waitForTimeout(1000);
  expect(page.url()).toMatch(/#\/job\/[^/]+\/drawings$/);
  await expect(page.getByRole("link", { name: "Go to Review" })).toHaveCount(1);
});

test("the done step lines and facts share the summary's numbers, one per concept", async ({ page }) => {
  const data = summary({ todos: [], counts: { total: 2, by_step: {} } });
  data.coverage = data.coverage.map((cell) => cell.key === "names" ? { ...cell, text: "2 to confirm" } : cell);
  await read(page, { done: true, data, currentPlan: { ...plan, status: { ...plan.status, weather_location: "Sydney" } } });
  await expect(page.locator('[data-read-step="trace"]')).toContainText("3 rooms on 2 floors · 1 of 3 windows placed");
  await expect(page.locator('[data-read-step="check"]')).toContainText("Site: Sydney weather · 2 names to confirm");
  await expect(page.locator("[data-read-facts]")).toContainText("1 of 3windows on walls");
  await expect(page.getByText(/items to confirm/)).toHaveCount(0);
});

test("the title sits close under the summary, with no empty space between", async ({ page }) => {
  await read(page, { done: true, data: summary() });   // one to-do: the hidden list fills the to-do slot
  const strip = await page.locator("[data-job-summary]").boundingBox();
  const title = await page.locator("[data-read-status]").boundingBox();
  expect(title.y - (strip.y + strip.height)).toBeLessThanOrEqual(40);
});

test("a saved Phase 1 load with silent stage files reads as finished", async ({ page }) => {
  const empty = Object.fromEntries(Object.keys(DONE).map((key) => [key, {}]));
  await read(page, { done: true, stages: empty });
  await expect(page.locator("[data-read-status] h1")).toHaveText("The drawings are read");
  await expect(page.locator("[data-read-step].done")).toHaveCount(4);
  await expect(page.getByRole("link", { name: "Go to Review" })).toHaveCount(1);
});

// Steps that need the person: not a tick, not waiting; the step shows its note and the stage list's own control.
async function needsYou(page, key) {
  await expect(page.locator("[data-read-status] h1")).toHaveText("Archie needs you");
  await expect(page.locator("[data-read-status]")).not.toContainText("hasn't started");
  const step = page.locator(`[data-read-step="${key}"]`);
  await expect(step).toHaveClass(/\baction\b/);
  await expect(step.locator(".job-read-icon")).not.toHaveText("✓");
  await expect(step.locator(".job-read-note")).toBeVisible();
  await expect(page.getByRole("link", { name: "Go to Review" })).toHaveCount(0);
  return step;
}

test("Calculate now offered: the load step needs you and posts the Calculate now request", async ({ page }) => {
  const { posts } = await read(page, { stages: {
    "job-calculation": { status: "none", step_state: "waiting", readiness: { ready: true }, offer_start: true } } });
  const step = await needsYou(page, "load");
  await expect(step).toContainText("The building load hasn't started.");
  await step.getByRole("button", { name: "Calculate now" }).click();
  await expect.poll(() => posts.length).toBe(1);
  expect(posts[0]).toEqual({ endpoint: "job-calculation", body: { project_id: projectId, phase: "phase1_base_room", reviewer: "Job workspace" } });
});

test("a stale room and site check needs you, even with a saved load, and posts its Try again", async ({ page }) => {
  const { posts } = await read(page, { done: true, stages: {
    "skill-workflow": { status: "stale", step_state: "waiting", recovery: { action: "resume", label: "Try again", reason: "" } } } });
  const step = await needsYou(page, "check");
  await step.getByRole("button", { name: "Try again" }).click();
  await expect.poll(() => posts.length).toBe(1);
  expect(posts[0]).toEqual({ endpoint: "skill-workflow", body: { project_id: projectId, action: "resume", scope: "phase1_envelope" } });
});

// Phase B (I): a queued question or a model check at its limit leaves the load worked out: done header, Go to Review,
// one line naming the thing; the step keeps its control.
async function softAsk(page, key, next) {
  await expect(page.locator("[data-read-status] h1")).toHaveText("The drawings are read");
  await expect(page.locator("[data-read-status] [data-read-line]")).toContainText(next);
  await expect(page.getByRole("link", { name: "Go to Review" })).toHaveCount(1);
  const step = page.locator(`[data-read-step="${key}"]`);
  await expect(step).toHaveClass(/\baction\b/);
  await expect(step.locator(".job-read-icon")).not.toHaveText("✓");
  await expect(step.locator(".job-read-note")).toBeVisible();
  return step;
}

test("a queued drawing question needs you and posts Check and resume", async ({ page }) => {
  const { posts } = await read(page, { stages: {
    "drawing-tasks": { status: "done", step_state: "done", answered: 45, waiting_tasks: 1,
      recovery: { action: "resume", label: "Check and resume", reason: "1 drawing question added after the last run is waiting to be sent." } } } });
  const step = await softAsk(page, "trace", "Next, send the drawing question that is waiting.");
  await expect(step.locator(".job-read-note")).toHaveText("1 drawing question added after the last run is waiting to be sent.");
  await step.getByRole("button", { name: "Check and resume" }).click();
  await expect.poll(() => posts.length).toBe(1);
  expect(posts[0]).toEqual({ endpoint: "drawing-tasks", body: { project_id: projectId, action: "resume" } });
});

test("a model check stopped at its limit needs you and links to Fix the remaining rooms", async ({ page }) => {
  await read(page, { stages: {
    "phase1-supervisor": { status: "done", step_state: "done", stopped_at_limit: true, stop_reason: "cycle_limit", gaps_remaining: 4, exceptions: [] } } });
  const step = await softAsk(page, "check", "Next, fix the rooms the model check left open.");
  await expect(step).toContainText("4 gaps still open");
  await expect(step.getByRole("link", { name: "Fix the remaining rooms" })).toHaveAttribute("href", `#/job/${projectId}/fix`);
});

// --- Phase B fix wave ---
const held = () => { let release; const promise = new Promise((resolve) => { release = resolve; }); return { promise, release }; };

test("B: Calculate now shows over a done calculation whose start failed", async ({ page }) => {
  const { posts } = await read(page, { stages: {
    "job-calculation": { status: "done", step_state: "done", readiness: { ready: true }, offer_start: true } } });
  const step = page.locator('[data-read-step="load"]');
  await expect(step).toHaveClass(/\baction\b/);
  await step.getByRole("button", { name: "Calculate now" }).click();
  await expect.poll(() => posts.length).toBe(1);
  expect(posts[0].body).toEqual({ project_id: projectId, phase: "phase1_base_room", reviewer: "Job workspace" });
});

test("C: a waiting queued question shows its control, even with a saved load", async ({ page }) => {
  const { posts } = await read(page, { done: true, stages: {
    "drawing-tasks": { status: "none", step_state: "waiting", waiting_tasks: 1, recovery: { action: "resume", label: "Check and resume", reason: "" } } } });
  await expect(page.locator("body")).not.toContainText("Nothing needs you now");
  const step = page.locator('[data-read-step="trace"]');
  await expect(step.locator(".job-read-icon")).not.toHaveText("✓");
  await step.getByRole("button", { name: "Check and resume" }).click();
  await expect.poll(() => posts.length).toBe(1);
  expect(posts[0]).toEqual({ endpoint: "drawing-tasks", body: { project_id: projectId, action: "resume" } });
});

test("C: the next waiting step after done steps shows its line and its own control", async ({ page }) => {
  await read(page, { stages: {
    "phase1-supervisor": { status: "none", step_state: "waiting", recovery: { action: "resume", label: "Check and resume", reason: "" } },
    "job-calculation": { status: "none", step_state: "waiting", readiness: { ready: false } } } });
  await expect(page.locator("body")).not.toContainText("Nothing needs you now");
  const step = page.locator('[data-read-step="check"]');
  await expect(step.locator(".job-read-line")).toBeVisible();
  await expect(step.getByRole("button", { name: "Check and resume" })).toBeVisible();
});

test("D: one request at a time per endpoint, across the step, the stage list and redraws", async ({ page }) => {
  const hold = held();
  const { posts } = await read(page, { hold, stages: {
    "skill-workflow": { status: "failed", step_state: "failed", recovery: { action: "resume", label: "Try again" } } } });
  await page.locator('[data-read-step="check"]').getByRole("button", { name: "Try again" }).click();
  await expect.poll(() => posts.length).toBe(1);
  await page.locator("[data-read-detail] > summary").click();
  await page.locator('[data-recover="/api/skill-workflow"]').click({ force: true });
  // A redraw while the request is out keeps every control for it disabled.
  await page.evaluate(() => window.dispatchEvent(new HashChangeEvent("hashchange")));
  await expect(page.locator('[data-read-step="check"] [data-step-retry]')).toBeDisabled();
  await expect(page.locator('[data-recover="/api/skill-workflow"]')).toBeDisabled();
  await page.waitForTimeout(500);
  expect(posts.length).toBe(1);
  hold.release();
});

test("D: the step's Calculate now and the stage list's share one lock", async ({ page }) => {
  const hold = held();
  const { posts } = await read(page, { hold, stages: {
    "job-calculation": { status: "none", step_state: "waiting", readiness: { ready: true }, offer_start: true } } });
  await page.locator('[data-read-step="load"]').getByRole("button", { name: "Calculate now" }).click();
  await expect.poll(() => posts.length).toBe(1);
  await page.locator("[data-read-detail] > summary").click();
  await page.locator("[data-calculate-now]").click({ force: true });
  await page.waitForTimeout(500);
  expect(posts.length).toBe(1);
  hold.release();
});

test("F: to check is the number the summary's checklist shows", async ({ page }) => {
  const { areaTodo, updateTodo } = await import("./review-desk-fixtures.mjs");
  await read(page, { done: true, data: summary({ todos: [areaTodo, updateTodo], counts: { total: 2, by_step: {} } }) });
  await expect(page.getByRole("button", { name: "1 thing to check" })).toBeVisible();
  await expect(page.locator("[data-read-to-check]")).toHaveText("1to check");
});

test("H: while tracing, the plan and the trace line follow new rooms, keeping the chosen floor", async ({ page }) => {
  const first = { ...plan, rooms: plan.rooms.map((room) => room.level === "First" ? { ...room, has_outline: false } : room),
    outlines: plan.outlines.filter((outline) => outline.page === 1) };
  let plans = 0;
  await read(page, { clock: true, currentPlan: first, stages: {
    "drawing-tasks": { status: "running", step_state: "active", job_id: "r", current_task_label: "Trace Study", task_number: 1, tasks_in_round: 3, rounds: 1 },
    "skill-workflow": { status: "none", step_state: "waiting" }, "phase1-supervisor": { status: "none", step_state: "waiting" },
    "job-calculation": { status: "none", step_state: "waiting", readiness: { ready: false } } } });
  await page.unroute("**/api/job-plan?**");
  await page.route("**/api/job-plan?**", (route) => {
    plans += 1;
    return route.fulfill({ json: { ...plan, status: { ...plan.status, stage: "drawings", phase1_complete: false } } });
  });
  await expect(page.getByRole("tab", { name: "First · tracing…" })).toBeDisabled();
  // Each tick waits for its own reads before the next is scheduled: advance until the re-read plan shows.
  await expect.poll(async () => {
    await page.clock.runFor(5000);
    return page.getByRole("tab", { name: "First", exact: true }).count();
  }, { timeout: 20_000 }).toBe(1);
  await expect(page.getByRole("tab", { name: "First", exact: true })).toBeEnabled();
  await expect(page.getByRole("tab", { name: "Ground" })).toHaveAttribute("aria-selected", "true");
  await expect(page.locator('[data-read-step="trace"] .job-read-line')).toHaveText("Ground floor: 2 rooms · First floor: 1 room");
  expect(plans).toBeGreaterThanOrEqual(1);
});

test("a refused Calculate now keeps its error through redraws, and a later success clears it", async ({ page }) => {
  await read(page, { stages: {
    "job-calculation": { status: "done", step_state: "done", readiness: { ready: true }, offer_start: true, recovery: { action: null, label: "" } } } });
  let refuse = true;
  const posts = [];
  await page.route("**/api/job-calculation", (route) => {
    if (route.request().method() !== "POST") return route.fallback();
    posts.push(route.request().postDataJSON());
    return refuse ? route.fulfill({ status: 403, json: { error: "Editor access is required." } }) : route.fulfill({ json: { status: "queued" } });
  });
  const step = page.locator('[data-read-step="load"]');
  await step.getByRole("button", { name: "Calculate now" }).click();
  await expect.poll(() => posts.length).toBe(1);
  await expect(step.locator(".job-note")).toHaveText("Editor access is required.");
  // Redraws (a fresh render reads every stage again) keep it.
  await page.evaluate(() => window.dispatchEvent(new HashChangeEvent("hashchange")));
  await expect(step.getByRole("button", { name: "Calculate now" })).toBeEnabled();
  await expect(step.locator(".job-note")).toHaveText("Editor access is required.");
  refuse = false;
  await step.getByRole("button", { name: "Calculate now" }).click();
  await expect.poll(() => posts.length).toBe(2);
  await expect(step.locator(".job-note")).toHaveText("");
});
