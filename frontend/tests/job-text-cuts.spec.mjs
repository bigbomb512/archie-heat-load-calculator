import { expect, test } from "@playwright/test";

// Copy and disclosure regressions across Rooms, Fix and Drawings. All API responses are local fixtures.
const projectId = "text-cuts-job";
const status = {
  id: projectId, name: "Text cuts job", stage: "results", drawings_confirmed: true,
  phase1_complete: true, phase2_complete: true, results_ready: true, result_stale: false, needs_you: {},
};
const room = (room_id, name, extra = {}) => ({
  room_id, name, display_name: name, level: "Ground Floor", area_m2: 12,
  kind: "comfort", included: true, state: "done", phase1_kw: 1, final_kw: 1,
  use: { taxonomy_id: "house_bedroom", taxonomy_label: "House bedroom" }, ...extra,
});
const doneRooms = [room("living", "Living"), room("bedroom", "Bedroom"), room("study", "Study")];
const plan = {
  project_id: projectId, status, pages: [], outlines: [], rooms: doneRooms,
  final_report: {}, phase1_report: {}, room_use_options: { house_bedroom: "House bedroom" },
};
const summary = (overrides = {}) => ({
  project_id: projectId,
  answer: { state: "current", headline: "Cooling load", total_kw: 3, rooms_found: 3, rooms_counted: 3,
    rooms_not_counted: [], note: "" },
  completeness: { level: "complete", text: "" }, todos: [], counts: { total: 0, by_step: {} },
  ...overrides,
});
const drawingStages = {
  reading: { status: "done", step_state: "done", pages_read: 2, page_count: 2 },
  equipment: { status: "done", step_state: "done", findings: [] },
  rooms: { status: "done", step_state: "done", answered: 3 },
  envelope: { status: "done", step_state: "done", subskills: [] },
  supervisor: { status: "done", step_state: "done", exceptions: [] },
  calculation: { status: "done", step_state: "done" },
  newJob: { state: "done", step_state: "done", drawings_ready: true, pages: 2 },
};

// Task 2.2 (Read page layout A): the full stage list sits behind "What the AI is doing"; open it to see it.
async function openReadDetail(page) {
  const detail = page.locator("[data-read-detail]");
  await detail.locator(":scope > summary").click();
  await expect(detail).toHaveJSProperty("open", true);
}

async function open(page, { step = "rooms", currentPlan = plan, data = summary(), stages = {} } = {}) {
  // An unexpected API call must never reach a real backend.
  await page.route("**/api/**", (route) => route.abort());
  await page.route("**/api/projects", (route) => route.fulfill({ json: [{ ...currentPlan.status, id: projectId }] }));
  await page.route("**/api/job-plan?**", (route) => route.fulfill({ json: currentPlan }));
  await page.route("**/api/job-status?**", (route) => route.fulfill({ json: currentPlan.status }));
  await page.route("**/api/result-status?**", (route) => route.fulfill({ json: {} }));
  await page.route("**/api/job-summary?**", (route) => route.fulfill({ json: data }));
  await page.route("**/api/ai-preliminary-model?**", (route) => route.fulfill({ json: { phase2_room_inputs: [] } }));
  await page.route("**/api/quick-fix?**", (route) => route.fulfill({ json: {
    status: currentPlan.status,
    rooms: currentPlan.rooms.map((item) => ({
      room_id: item.room_id, label: item.name, name: item.name, level: item.level,
      area_m2: item.area_m2, use_id: "house_bedroom", people: 2, kind: "comfort", can_cool: true, cooled: true,
      windows: { count: 0, area_m2: 0, glass: [], blinds: [], shade: [] }, window_fix: {},
    })),
    uses: { house_bedroom: "House bedroom" }, glass_presets: [], blinds: [], shade_kinds: [], every_window: {},
  } }));
  await page.route("**/api/quick-fix", (route) => route.fulfill({ json: { applied: [] } }));
  for (const [key, endpoint] of [
    ["reading", "page-reading"], ["equipment", "page-extraction"], ["rooms", "drawing-tasks"],
    ["envelope", "skill-workflow"], ["supervisor", "phase1-supervisor"],
    ["calculation", "job-calculation"], ["newJob", "new-job"],
  ]) {
    await page.route(`**/api/${endpoint}**`, (route) => route.fulfill({ json: stages[key] || drawingStages[key] }));
  }
  await page.goto(`/?preview=1#/job/${projectId}/${step}`);
  await expect(page.locator("[data-answer-total]")).toBeVisible();
}

test("Rooms groups uncounted rooms by reason, largest first, with the room links closed away", async ({ page }) => {
  const wallsReason = "walls and windows still being worked out";
  const areaReason = "needs an area typed in";
  const walls = Array.from({ length: 15 }, (_, i) => ({
    room_id: `walls-${i + 1}`, name: `Walls room ${i + 1}`, why: "finding_surfaces", reason: wallsReason,
  }));
  const areas = Array.from({ length: 2 }, (_, i) => ({
    room_id: `area-${i + 1}`, name: `Area room ${i + 1}`, why: "needs_area", reason: areaReason,
  }));
  // Supply the smaller group first so the display must order by group size.
  const missing = [...areas, ...walls];
  await open(page, {
    currentPlan: { ...plan, rooms: [...doneRooms, ...missing.map((item) => room(item.room_id, item.name, {
      state: item.why, area_m2: item.why === "needs_area" ? null : 12, phase1_kw: null, final_kw: null,
    }))] },
    data: summary({ answer: { ...summary().answer, rooms_found: 20, rooms_counted: 3, rooms_not_counted: missing },
      completeness: { level: "partial", text: "17 cooled rooms aren't counted yet." } }),
  });
  const panel = page.locator("[data-uncounted]");
  const groups = panel.locator("[data-uncounted-group]");
  await expect(panel).toBeVisible();
  await expect(groups).toHaveCount(2);
  await expect(groups.nth(0).locator("[data-uncounted-line]")).toHaveText("15 rooms aren't counted: walls and windows still being worked out");
  await expect(groups.nth(1).locator("[data-uncounted-line]")).toHaveText("2 rooms aren't counted: needs an area typed in");
  for (const [index, rooms] of [[0, walls], [1, areas]]) {
    const details = groups.nth(index).locator("details");
    await expect(details).toHaveCount(1);
    await expect(details).toHaveJSProperty("open", false);
    await expect(details.locator("summary")).toHaveText("Show the rooms");
    await expect(details.locator("a")).toHaveCount(rooms.length);
    for (const item of rooms) {
      await expect(details.getByRole("link", { name: item.name, exact: true, includeHidden: true }))
        .toHaveAttribute("href", `#/job/${projectId}/rooms/${item.room_id}`);
    }
  }
  // innerText excludes the room lists inside the closed details.
  expect((await panel.innerText()).split(wallsReason).length - 1).toBe(1);
  const firstDetails = groups.first().locator("details");
  await expect(firstDetails.locator("a:visible")).toHaveCount(0);
  await firstDetails.locator("summary").click();
  await expect(firstDetails.locator("a:visible")).toHaveCount(15);
});

test("Rooms uses singular wording for one uncounted room", async ({ page }) => {
  await open(page, {
    currentPlan: { ...plan, rooms: [...doneRooms, room("store", "Store", { state: "needs_area", area_m2: null, phase1_kw: null, final_kw: null })] },
    data: summary({ answer: { ...summary().answer, rooms_found: 4, rooms_counted: 3,
      rooms_not_counted: [{ room_id: "store", name: "Store", why: "needs_area", reason: "needs an area typed in" }] } }),
  });
  const groups = page.locator("[data-uncounted] [data-uncounted-group]");
  await expect(groups).toHaveCount(1);
  await expect(groups.locator("[data-uncounted-line]")).toHaveText("1 room isn't counted: needs an area typed in");
});

test("Rooms says a room needs an area once, in the needs card without a status sentence", async ({ page }) => {
  await open(page, { currentPlan: {
    ...plan, status: { ...status, stage: "phase1", phase1_complete: false, phase2_complete: false, results_ready: false },
    rooms: [room("store", "Store", { state: "needs_area", area_m2: null, phase1_kw: null, final_kw: null }), ...doneRooms],
  } });
  await page.getByRole("tab", { name: "All rooms" }).click(); // review desk: the needs card is under All rooms
  await expect(page.locator("#needs-title")).toBeVisible();
  await expect(page.locator("#needs-title")).toHaveText("1 room needs an area");
  await expect(page.locator(".job-status")).toHaveCount(0);
});

test("Fix gives the read-again reassurance once, immediately after Save", async ({ page }) => {
  await open(page, { step: "fix" });
  await expect(page.locator("#fix-title")).toBeVisible();
  await expect(page.locator("#fix-title")).toHaveText("Fix rooms and windows");
  const note = page.locator("[data-fix-save-note]");
  await expect(note).toHaveCount(1);
  await expect(page.locator("#job-fix-save + [data-fix-save-note]")).toBeVisible();
  await expect(note).toHaveText("Saving updates the load in a few seconds; the drawings aren't read again.");
  expect((await page.locator("body").innerText()).match(/read again/g) || []).toHaveLength(1);
  await expect(page.locator(".job-status")).toHaveCount(0);
  await expect(page.locator("body")).not.toContainText("Correct what the drawings got wrong.");
});

test("Drawings puts a stopped step and Try again above the stages without promising it keeps going", async ({ page }) => {
  await open(page, { step: "drawings",
    currentPlan: { ...plan, status: { ...status, stage: "drawings", phase1_complete: false, phase2_complete: false, results_ready: false } },
    stages: {
      envelope: { status: "failed", step_state: "failed", recovery: { action: "resume", label: "Try again" } },
      calculation: { status: "waiting", step_state: "waiting", readiness: { ready: false, reasons: ["Waiting for drawing review."] } },
    },
  });
  await openReadDetail(page);
  await expect(page.locator(".job-stage-list")).toBeVisible();
  await expect(page.locator("body")).not.toContainText("keeps going");
  const stopped = page.locator(".job-progress-panel [data-stopped]");
  await expect(stopped).toHaveCount(1);
  await expect(stopped).toBeVisible();
  await expect(stopped).toContainText(/\bstopped\b/i);
  await expect(stopped.getByRole("button", { name: "Try again", exact: true })).toBeVisible();
  const stoppedBox = await stopped.boundingBox();
  const stagesBox = await page.locator(".job-stage-list").boundingBox();
  expect(stoppedBox).not.toBeNull();
  expect(stagesBox).not.toBeNull();
  expect(stoppedBox.y).toBeLessThan(stagesBox.y);
});

test("Drawings says it keeps going while a stage is working and has no stopped notice", async ({ page }) => {
  await open(page, { step: "drawings",
    currentPlan: { ...plan, status: { ...status, stage: "drawings", phase1_complete: false, phase2_complete: false, results_ready: false } },
    stages: {
      rooms: { status: "running", step_state: "active", current_task_label: "Trace Living", task_number: 1, tasks_in_round: 3, rounds: 1 },
      envelope: { status: "waiting", step_state: "waiting" },
      supervisor: { status: "waiting", step_state: "waiting" },
      calculation: { status: "waiting", step_state: "waiting", readiness: { ready: false } },
    },
  });
  await expect(page.locator('[data-stage="rooms"]')).toHaveClass(/active/);
  await expect(page.locator("body")).toContainText("keeps going");
  await expect(page.locator("[data-stopped]")).toHaveCount(0);
});

test("Drawings keeps investigation cycles, spend and AI activity in How this was worked out", async ({ page }) => {
  await open(page, { step: "drawings",
    currentPlan: { ...plan, status: { ...status, stage: "drawings", phase1_complete: false, phase2_complete: false, results_ready: false } },
    stages: {
      supervisor: { status: "running", step_state: "active", step_label: "Checking the building model",
        cycle: 2, max_cycles: 3, gaps_found: 3, gaps_fixed: 1, spend: { cost_usd: 0.1234 } },
      calculation: { status: "waiting", step_state: "waiting", readiness: { ready: false } },
    },
  });
  await openReadDetail(page);
  const stages = page.locator(".job-stage-list");
  await expect(stages).toBeVisible();
  await expect(stages).not.toContainText("US$");
  await expect(stages).not.toContainText("Investigation cycle");
  const details = page.locator("[data-how-worked-out]");
  await expect(details).toHaveJSProperty("tagName", "DETAILS");
  await expect(details).toHaveJSProperty("open", false);
  await expect(details.locator(":scope > summary")).toHaveText("How this was worked out");
  await expect(details.locator("[data-ai-activity]")).toHaveCount(1);
  await expect(details.locator("[data-ai-activity]")).toBeHidden();
  await details.locator(":scope > summary").click();
  await expect(details).toHaveJSProperty("open", true);
  await expect(details).toContainText("Investigation cycle 2 of 3");
  await expect(details).toContainText("US$0.1234");
  await expect(details.locator("[data-ai-activity]")).toBeVisible();
});

test("Rooms puts its questions in the desk without strip toggles or sub-tabs", async ({ page }) => {
  const todos = ["Check Living's windows", "Confirm Bedroom's use", "Check Study's area"].map((title, index) => ({
    id: `check-${index}`, kind: "room_size", severity: "check", title, detail: `${title} detail.`,
    step: "rooms", room: null, impact: null, actions: [],
  }));
  await page.setViewportSize({ width: 1280, height: 1200 });
  await open(page, { data: summary({ todos, counts: { total: 3, check: 3, by_step: { rooms: 3 } } }) });
  await expect(page.locator(".job-subtabs, [data-todo-toggle], [data-todo-list]")).toHaveCount(0);
  await expect(page.getByRole("tab", { name: "Questions", exact: true })).toHaveAttribute("aria-selected", "true");
  const pane = page.locator("[data-desk-pane]");
  await expect(pane.getByRole("heading", { name: "3 things to check" })).toBeVisible();
  await expect(pane.locator("article[data-todo] h2")).toHaveText(todos.map(todo => todo.title));
});

test("Try again in the stopped step and in the stage list sends one request", async ({ page }) => {
  await open(page, { step: "drawings",
    currentPlan: { ...plan, status: { ...status, stage: "drawings", phase1_complete: false, phase2_complete: false, results_ready: false } },
    stages: { calculation: { status: "failed", step_state: "failed", error: "The building load calculation stopped.",
                             readiness: { ready: true }, recovery: { label: "Try again" } } },
  });
  let posts = 0;
  await page.route("**/api/job-calculation**", async (route) => {
    if (route.request().method() !== "POST") return route.fallback();
    posts += 1;
    await new Promise((resolve) => setTimeout(resolve, 500));
    return route.fulfill({ json: { status: "queued" } });
  });
  // Task 2.2: the stopped step's Try again (data-step-retry) replaced the stopped notice's copy of the stage button.
  await openReadDetail(page);
  const buttons = page.locator('[data-step-retry="/api/job-calculation"], [data-retry="/api/job-calculation"]');
  await expect(buttons).toHaveCount(2);
  await buttons.first().click();
  await expect(buttons.nth(1)).toBeDisabled();
  await buttons.nth(1).click({ force: true });
  await page.waitForTimeout(700);
  expect(posts).toBe(1);
});
