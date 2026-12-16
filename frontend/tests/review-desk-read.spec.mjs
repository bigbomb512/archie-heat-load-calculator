import { expect, test } from "@playwright/test";
import { mockDesk, openDesk, plan, projectId, summary } from "./review-desk-fixtures.mjs";

// Step-state shapes match job-text-cuts.spec.mjs and the live drawings specs.
async function read(page, overrides = {}, done = false) {
  await mockDesk(page, { currentPlan: { ...plan, status: { ...plan.status, stage: "drawings", phase1_complete: done } },
    data: summary({ todos: [], counts: { total: 0, by_step: {} } }) });
  const stages = {
    "new-job": { state: "done", step_state: "done", drawings_ready: true, pages: 2 },
    "page-reading": { status: "done", step_state: "done", pages_read: 2, page_count: 2 },
    "page-extraction": { status: "done", step_state: "done", findings: [] },
    "drawing-tasks": { status: "done", step_state: "done", answered: 3 },
    "skill-workflow": { status: "done", step_state: "done", subskills: [] },
    "phase1-supervisor": { status: "done", step_state: "done", exceptions: [] },
    "job-calculation": { status: "done", step_state: "done" },
    ...overrides,
  };
  const posts = [];
  for (const [endpoint, value] of Object.entries(stages)) {
    await page.route(`**/api/${endpoint}**`, route => {
      if (route.request().method() === "POST") posts.push({ endpoint, body: route.request().postDataJSON() });
      return route.fulfill({ json: value });
    });
  }
  await openDesk(page, "drawings");
  return posts;
}

// Task 2.2 (Read page layout A): the header is a title and one line; the stage list and its controls moved behind
// "What the AI is doing"; a stopped step shows its own Try again in place of the stopped notice in the header.
async function openReadDetail(page) {
  const detail = page.locator("[data-read-detail]");
  await detail.locator(":scope > summary").click();
  await expect(detail).toHaveJSProperty("open", true);
}

test("running Read has a calm header and one saved progress line", async ({ page }) => {
  await read(page, { "drawing-tasks": { status: "running", step_state: "active", current_task_label: "Trace Living", task_number: 1, tasks_in_round: 3, rounds: 1 } });
  const header = page.locator("[data-read-status]");
  await expect(header.getByRole("heading")).toHaveText("Archie is reading the drawings");
  await expect(header.locator("[data-read-line]")).toHaveCount(1);
  await expect(header.locator("[data-read-line]")).toContainText("You can close this page; it keeps going.");
  await expect(page.locator('[data-stage="pages"]')).toContainText("2 of 2 pages read");
  await expect(page.locator('[data-stage="rooms"]')).toContainText("Trace Living");
  // What the contractor sees: the four steps' own progress lines (fix round 1).
  await expect(page.locator('[data-read-step="pages"]')).toHaveClass(/\bdone\b/);
  await expect(page.locator('[data-read-step="pages"] .job-read-line')).toHaveText("2 pages read");
  await expect(page.locator('[data-read-step="trace"]')).toHaveClass(/\bnow\b/);
  await expect(page.locator('[data-read-step="trace"] .job-read-line')).toBeVisible();
  await expect(page.locator('[data-read-step="trace"] .job-read-line')).toHaveText("Ground floor: 2 rooms · First floor: 1 room");
  await expect(page.locator("[data-how-worked-out] > summary")).toHaveText("How this was worked out");
  await expect(page.locator("[data-ai-activity]")).toBeHidden();
});

test("stopped Read puts the existing retry first in its main content and keeps its handler", async ({ page }) => {
  const posts = await read(page, { "skill-workflow": { status: "failed", step_state: "failed", recovery: { action: "resume", label: "Try again" } } });
  const header = page.locator("main [data-read-status]");
  await expect(header.getByRole("heading")).toHaveText("Archie stopped");
  const stoppedStep = page.locator("[data-stopped]");
  await expect(stoppedStep).toHaveCount(1);
  // The original assertion (on the header notice before Task 2.2), now on the stopped step, plus its exact reason.
  await expect(stoppedStep).toContainText("stopped part-way");
  await expect(stoppedStep.locator(".job-read-note")).toHaveText("The room and site review stopped part-way. Nothing is lost; Archie carries on from where it stopped.");
  expect(await stoppedStep.evaluate(element => Boolean(element.compareDocumentPosition(document.querySelector(".job-stage-list")) & Node.DOCUMENT_POSITION_FOLLOWING))).toBe(true);
  const firstContentButton = page.locator(".job-progress-panel button").first();
  await expect(firstContentButton).toHaveAttribute("data-step-retry", "/api/skill-workflow");
  // Original request restored on the visible control: the stage's own recovery action and the envelope scope.
  await firstContentButton.click();
  await expect.poll(() => posts.length).toBe(1);
  expect(posts[0]).toEqual({ endpoint: "skill-workflow", body: { project_id: projectId, action: "resume", scope: "phase1_envelope" } });
  // The stage list keeps its own control and the same request.
  await openReadDetail(page);
  const retry = page.locator('[data-recover="/api/skill-workflow"]');
  await expect(retry).toHaveCount(1);
  await expect(retry).toBeEnabled();
  await retry.click();
  await expect.poll(() => posts.length).toBe(2);
  expect(posts[1]).toEqual({ endpoint: "skill-workflow", body: { project_id: projectId, action: "resume", scope: "phase1_envelope" } });
});

test("done Read links to Review", async ({ page }) => {
  await read(page, {}, true);
  const header = page.locator("[data-read-status]");
  await expect(header.getByRole("heading")).toHaveText("The drawings are read");
  await expect(header.getByRole("link", { name: "Go to Review" })).toHaveAttribute("href", `#/job/${projectId}/rooms`);
  await expect(page.locator("[data-stopped]")).toHaveCount(0);
});
