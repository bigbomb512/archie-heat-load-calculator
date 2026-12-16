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
async function read(page, { stages = {}, done = false, currentPlan = plan } = {}) {
  await mockDesk(page, { currentPlan: { ...currentPlan, status: { ...currentPlan.status, stage: "drawings", phase1_complete: done } },
    data: summary({ todos: [], counts: { total: 2, by_step: {} } }) });
  const live = Object.assign(stages, { ...DONE, ...stages });
  const posts = [];
  for (const endpoint of Object.keys(DONE)) {
    await page.route(`**/api/${endpoint}**`, (route) => {
      if (route.request().method() === "POST") {
        posts.push({ endpoint, body: route.request().postDataJSON() });
        return route.fulfill({ json: { ...live[endpoint], step_state: "stopping" } });
      }
      return route.fulfill({ json: live[endpoint] });
    });
  }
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
  await expect(facts).toContainText("2to check");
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

test("running job shows the current step spinning and Stop", async ({ page }) => {
  // Ground floor traced; the first floor's rooms have no outline yet.
  const running = { ...plan, rooms: plan.rooms.map((room) => room.level === "First" ? { ...room, has_outline: false } : room),
    outlines: plan.outlines.filter((outline) => outline.page === 1) };
  const { posts } = await read(page, { currentPlan: running, stages: {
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
  const stop = page.getByRole("button", { name: "Stop and restart" });
  await expect(stop).toBeVisible();
  await stop.click();
  await expect.poll(() => posts.length).toBe(1);
  expect(posts[0]).toEqual({ endpoint: "drawing-tasks", body: { project_id: projectId, action: "restart", expected_run_id: "run-7" } });
  // While the old work ends, the button stays in place, disabled, and says what is happening.
  await expect(page.getByRole("button", { name: "Restarting…" }).first()).toBeDisabled();
  await expect(page.locator("[data-read-stop-slot]")).toContainText("Restart requested.");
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
  expect(posts[0]).toEqual({ endpoint: "drawing-tasks", body: { project_id: projectId, action: "retry" } });
  await expect(page.getByRole("button", { name: /Stop/ })).toHaveCount(0);
});

test("a stopped calculation's Try again posts the Phase 1 retry", async ({ page }) => {
  const { posts } = await read(page, { stages: {
    "job-calculation": { status: "failed", step_state: "failed", readiness: { ready: true }, recovery: { label: "Try again" } },
  } });
  await page.locator('[data-read-step="load"]').getByRole("button", { name: "Try again" }).click();
  await expect.poll(() => posts.length).toBe(1);
  expect(posts[0]).toEqual({ endpoint: "job-calculation", body: { project_id: projectId, action: "retry", phase: "phase1_base_room", reviewer: "Job workspace" } });
});

test("a started job with no preparation run offers to carry on", async ({ page }) => {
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
  await pages.getByRole("button", { name: "Carry on" }).click();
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
