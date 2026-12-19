import { expect, test } from "@playwright/test";
import { readFileSync } from "node:fs";

const doneFixture = JSON.parse(
  readFileSync(
    new URL("./fixtures/job-plan-bb-phase1-done.json", import.meta.url),
  ),
);
const needsAreaFixture = JSON.parse(
  readFileSync(
    new URL("./fixtures/job-plan-bb-bar-without-area.json", import.meta.url),
  ),
);

const project = {
  id: "job-1",
  name: "Corner cafe",
  site: "1 Main Street",
  pages: 2,
  analysed: true,
  phase1_complete: true,
  phase2_complete: false,
  results_ready: false,
};
const plan = {
  project_id: "job-1",
  status: {
    drawings_confirmed: true,
    phase1_complete: false,
    phase2_complete: false,
    results_ready: false,
    address: "1 Main Street",
    weather_ai_pick: "Sydney",
    weather_ai_why: "Melrose Park site text",
    above: "floor",
    phase1_base_room_load_report_stale: false,
    needs_you: { phase1: 0 },
    subtabs: {
      rooms: {
        measurements: {
          state: "working",
          detail: "Finding the area of 1 room.",
        },
      },
    },
    room_heights: {
      shop: { ceiling_height_mm: 2700, origin: "preliminary_fallback" },
    },
    envelope: {
      shop: {
        traces: [{ trace_id: "trace-shop" }],
        edges: [
          { trace_id: "trace-shop", page: 1, index: 0, boundary: "external" },
          { trace_id: "trace-shop", page: 1, index: 1, boundary: "internal" },
        ],
        roof: "unknown",
      },
    },
  },
  pages: [
    {
      page: 1,
      title: "Ground floor plan",
      image_width_px: 200,
      image_height_px: 120,
      preview_url: "",
    },
  ],
  rooms: [
    {
      room_id: "shop",
      name: "Shop",
      level: "Ground",
      area_m2: 50,
      area_source: "printed_area",
      phase1_kw: null,
      w_m2: null,
      kind: "comfort",
      included: true,
      has_outline: true,
      state: "finding_surfaces",
      source_pages: [1],
    },
  ],
  outlines: [
    {
      room_id: "shop",
      name: "Shop",
      level: "Ground",
      page: 1,
      points: [
        [10, 10],
        [190, 10],
        [190, 110],
        [10, 110],
        [10, 10],
      ],
      label_point: [100, 60],
      line_style: "solid",
      kind: "comfort",
      state: "finding_surfaces",
      source: "reviewer",
    },
  ],
  rooms_without_outline: [],
  rooms_named_not_traced: [],
  phase1_report: {
    room_peaks: [{ room_id: "shop", name: "Shop", design_total_kw: 2.5 }],
    phase1_surface_audit: [
      {
        room_id: "shop",
        room_name: "Shop",
        surface_type: "opaque_wall",
        area_m2: 20,
        u_value_w_m2k: 0.6,
        boundary_temperature_c: 35,
        boundary_source: "Outside air",
        boundary_condition: "external",
        label: "Shop wall 1 to outside",
        total_kw: 0.8,
      },
    ],
    phase1_assumptions: [
      {
        room_id: "shop",
        room_name: "Shop",
        component: "Floor slab",
        reason: "Assumed ground slab from the drawing.",
      },
    ],
  },
};

async function preview(page, overrides = {}) {
  const currentPlan = structuredClone(plan);
  currentPlan.status = { ...currentPlan.status, ...(overrides.status || {}) };
  if (overrides.final_report) currentPlan.final_report = overrides.final_report;
  if (overrides.phase1_report) currentPlan.phase1_report = overrides.phase1_report;
  if (overrides.rooms) currentPlan.rooms = overrides.rooms;
  if (overrides.pages) currentPlan.pages = overrides.pages;
  if (overrides.outlines) currentPlan.outlines = overrides.outlines;
  if (overrides.room_use_options) currentPlan.room_use_options = overrides.room_use_options;
  const currentProject = {
    ...project,
    phase1_complete:
      overrides.status?.phase1_complete ?? project.phase1_complete,
    phase2_complete:
      overrides.status?.phase2_complete ?? project.phase2_complete,
    results_ready: overrides.status?.results_ready ?? project.results_ready,
  };
  await page.route("**/api/projects", (route) =>
    route.fulfill({ json: [currentProject] }),
  );
  await page.route("**/api/new-job**", route => route.fulfill({ json: { state: "done", step_state: "done", drawings_ready: true, pages: 38 } }));
  await page.route("**/api/job-plan**", (route) =>
    route.fulfill({ json: currentPlan }),
  );
  await page.route("**/api/page-reading**", (route) =>
    route.fulfill({
      json: { status: "working", step_state: "active", enabled: true, read: 1, page_count: 2 },
    }),
  );
  await page.route("**/api/page-extraction**", (route) =>
    route.fulfill({ json: { status: "done", step_state: "done", findings: [] } }),
  );
  await page.route("**/api/drawing-tasks**", (route) =>
    route.fulfill({ json: { status: "running", step_state: "active", tasks_done: 1 } }),
  );
  await page.route("**/api/skill-workflow**", (route) =>
    route.fulfill({ json: { status: "running", step_state: "active" } }),
  );
  await page.route("**/api/phase1-supervisor**", route => route.fulfill({ json: { status: "none", step_state: "waiting", spend: { cost_usd: 0 } } }));
  await page.route("**/api/job-calculation**", (route) =>
    route.fulfill({ json: { status: "none", step_state: "waiting" } }),
  );
  await page.route("**/api/job-status**", (route) =>
    route.fulfill({
      json: {
        ...plan.status,
        id: project.id,
        name: project.name,
        stage: "drawings",
      },
    }),
  );
  await page.route("**/api/ai-preliminary-model**", (route) =>
    route.fulfill({
      json: {
        phase2_room_inputs: [
          {
            room_id: "shop",
            name: "Shop",
            people: {
              count: {
                value: 4,
                unit: "people",
                origin: "controlled_preliminary_profile",
                rationale: "Typical room use",
              },
            },
            lights: {
              load: {
                value: 400,
                unit: "W",
                origin: "unresolved",
                rationale: "No fixture schedule",
              },
            },
            equipment: [],
          },
        ],
        hourly_ai_preliminary_load_report: {
          included_scope_peak: { design_total_kw: 4.2, safety_factor: 1.1 },
          room_peaks: [
            {
              room_id: "shop",
              name: "Shop",
              area_m2: 50,
              design_total_kw: 4.2,
              components: { people: 0.6, lighting: 0.4, envelope: 3.2 },
            },
          ],
        },
      },
    }),
  );
  await page.route("**/api/result-status**", (route) =>
    route.fulfill({
      json: {
        report_url: "/report.html",
        assumptions: ["Window shading is not resolved"],
      },
    }),
  );
}

// Task 2.2 (Read page layout A): the full stage list and its controls sit behind "What the AI is doing". Tests that use
// a stage's own controls open it first; it stays open through redraws, not through a reload.
async function openReadDetail(page) {
  const detail = page.locator("[data-read-detail]");
  await detail.locator(":scope > summary").click();
  await expect(detail).toHaveJSProperty("open", true);
}

function copy(value) {
  return structuredClone(value);
}

async function realContractPreview(page, source = doneFixture) {
  const plan = copy(source);
  const projectId = plan.status.id;
  plan.project_id = projectId;
  await page.route("**/api/projects", (route) =>
    route.fulfill({
      json: [
        {
          id: projectId,
          name: "Butcher Buffet original filename.pdf",
          display_name: "Butcher Buffet at Melrose Park",
          site: "Melrose Central shopping centre",
          address: plan.status.address,
          found_site: plan.status.found_site,
          created_at: "2026-10-12T09:00:00+11:00",
          updated_at: "2026-10-16T12:00:00+11:00",
          stage: "drawings",
          phase1_complete: plan.status.phase1_complete,
          phase2_complete: plan.status.phase2_complete,
          results_ready: plan.status.results_ready,
          needs_you: plan.status.needs_you,
          drawings_confirmed: plan.status.drawings_confirmed,
        },
      ],
    }),
  );
  await page.route("**/api/new-job**", route => route.fulfill({ json: { state: "done", step_state: "done", drawings_ready: true, pages: 38 } }));
  await page.route("**/api/job-plan**", (route) =>
    route.fulfill({ json: plan }),
  );
  await page.route("**/api/page-reading**", (route) =>
    route.fulfill({ json: { status: "done", step_state: "done", pages_read: 29, page_count: 29 } }),
  );
  await page.route("**/api/page-extraction**", (route) =>
    route.fulfill({ json: { status: "done", step_state: "done", findings: [] } }),
  );
  await page.route("**/api/drawing-tasks**", (route) =>
    route.fulfill({ json: { status: "done", step_state: "done", tasks_done: 1 } }),
  );
  await page.route("**/api/skill-workflow**", (route) =>
    route.fulfill({ json: { status: "done", step_state: "done", findings: [], answers: {} } }),
  );
  await page.route("**/api/job-calculation**", (route) =>
    route.fulfill({ json: { status: "done", step_state: "done", phase: "phase1_base_room" } }),
  );
  await page.route("**/api/result-status**", (route) =>
    route.fulfill({ json: { report_url: "/report.html", assumptions: [] } }),
  );
  await page.route("**/api/ai-preliminary-model**", (route) =>
    route.fulfill({
      json: { room_scope: { uses: {} }, phase2_room_inputs: [] },
    }),
  );
}

test("the job workspace is the only interface; old addresses open it too", async ({ page }) => {
  await page.route("**/api/projects", (route) => route.fulfill({ json: [] }));
  for (const address of ["/", "/?classic=1", "/?engineer=1", "/?operator=1"]) {
    await page.goto(address);
    await expect(page.getByRole("heading", { name: "Jobs", exact: true })).toBeVisible();
  }
  await expect(page.locator(".shell")).toHaveCount(0);
});

test("preview renders the Drawings frame and current room outline", async ({
  page,
}) => {
  await preview(page, { status: { stage: "rooms" } });
  await page.goto("/?preview=1#/job/job-1/drawings");
  // Task 2.2: "What the AI is doing" is the disclosure under the four steps, no longer a heading.
  await expect(page.locator("[data-read-detail] > summary")).toHaveText("What the AI is doing");
  await expect(page.locator("[data-read-detail] > summary")).toBeVisible();
  await openReadDetail(page);
  await expect(
    page.getByRole("heading", { name: "Found so far" }),
  ).toBeVisible();
  await expect(page.getByRole("link", { name: "Review", exact: true })).toHaveAttribute(
    "href",
    /#\/job\/job-1\/rooms/,
  );
  await expect(
    page.locator(".job-plan polygon[data-room-id=shop]"),
  ).toBeVisible();
  await expect(page.getByText("Sydney", { exact: false })).toBeVisible();
  await expect(page.locator(".shell")).toBeHidden();
});

test("questions refused twice show as not answered without holding the stage", async ({ page }) => {
  const errors = [];
  page.on("pageerror", error => errors.push(error.message));
  await preview(page);
  await page.route("**/api/drawing-tasks**", route => route.fulfill({ json: {
    status: "done", step_state: "done", answered: 30,
    not_answered_tasks: [{ task: "P0_outline_corners", target: "room-bar-page-7", label: "Snapping a room to the drawn corners",
      reason: "The listed corners leave no floor for Bar inside the tenancy and outside the other rooms." }],
  } }));
  await page.goto("/?preview=1#/job/job-1/drawings");
  await openReadDetail(page);
  const stage = page.locator('[data-stage="rooms"]');
  await expect(stage).toHaveClass(/done/);
  await expect(stage.locator("[data-task-not-answered]")).toContainText("Not answered.");
  await expect(stage.locator("[data-task-not-answered]")).toContainText("leave no floor for Bar");
  await expect(stage.locator("[data-task-not-answered]")).toContainText("keeps the area its other steps found");
  await page.setViewportSize({ width: 390, height: 844 });
  await expect(stage.locator("[data-task-not-answered]")).toBeVisible();
  await page.screenshot({ path: "test-results/not-answered-mobile.png", fullPage: true });
  expect(errors).toEqual([]);
});

test("withdrawn tenancy questions show as not needed without a retry", async ({ page }) => {
  const errors = [];
  page.on("pageerror", error => errors.push(error.message));
  await preview(page);
  await page.route("**/api/drawing-tasks**", route => route.fulfill({ json: {
    status: "done", step_state: "done", answered: 40,
    not_needed_tasks: [{ task: "P0_tenancy_outline", target: "page-20", label: "Outlining the tenancy",
      reason: "Every room on this plan already has an outline from the walls the drawing encloses (or the operators), so the tenancy outline isn't needed to trim AI-drawn rooms." }],
  } }));
  await page.goto("/?preview=1#/job/job-1/drawings");
  await openReadDetail(page);
  const stage = page.locator('[data-stage="rooms"]');
  await expect(stage).toHaveClass(/done/);
  await expect(stage.locator("[data-task-not-needed]")).toContainText("Outlining the tenancy: Not needed.");
  await expect(stage.locator("[data-task-not-needed]")).toContainText("isn't needed to trim AI-drawn rooms");
  await expect(stage.getByRole("button")).toHaveCount(0);
  await page.screenshot({ path: "test-results/tenancy-not-needed-desktop.png", fullPage: true });
  await page.setViewportSize({ width: 390, height: 844 });
  await expect(stage.locator("[data-task-not-needed]")).toBeVisible();
  await page.screenshot({ path: "test-results/tenancy-not-needed-mobile.png", fullPage: true });
  expect(errors).toEqual([]);
});

// Drawing tasks running after every page was read: the progress the server saves before and after each AI call.
function runningDrawingTasks(overrides = {}) {
  return {
    status: "running", step_state: "active", step: "answer", step_label: "The AI is answering 12 drawing tasks (round 2)",
    answered: 31, refused: 2, rounds: 2, calls: 33,
    current_task: "P0_room_outlines", current_task_label: "Tracing the room outlines", current_target: "page-33",
    task_number: 3, tasks_in_round: 12, tasks_done: 2, tasks_remaining: 10,
    request_seconds: 130, seconds_since_progress: 130, request_limit_s: 300, last_problem: "",
    ...overrides,
  };
}

async function liveDrawings(page, sequence) {
  await preview(page, { status: { stage: "drawings" } });
  const counts = { plan: 0, tasks: 0 };
  await page.route("**/api/job-plan**", async (route) => {
    counts.plan += 1;
    await route.fallback();
  });
  await page.route("**/api/page-reading**", (route) =>
    route.fulfill({ json: { status: "done", step_state: "done", pages_read: 73, page_count: 73, read: 73 } }),
  );
  await page.route("**/api/drawing-tasks**", (route) => {
    const reply = sequence[Math.min(counts.tasks, sequence.length - 1)];
    counts.tasks += 1;
    return route.fulfill({ json: reply });
  });
  await page.clock.install();
  await page.goto("/?preview=1#/job/job-1/drawings");
  return counts;
}

test("once every page is read, the working stage is the drawing tasks with the current task and wait", async ({
  page,
}) => {
  await liveDrawings(page, [runningDrawingTasks()]);
  const reading = page.locator('[data-stage="pages"]');
  await expect(reading).toHaveClass(/done/);
  await expect(reading).toContainText("73 of 73 pages read.");
  const tracing = page.locator('[data-stage="rooms"]');
  await expect(tracing).toHaveClass(/active/);
  await expect(tracing).toContainText(
    "Tracing the room outlines on page 33: task 3 of 12 in round 2. Waiting for the AI for 2 min 10 s (it stops waiting at 5 min). 31 tasks answered so far.",
  );
  await expect(page.locator(".job-status")).toContainText("Tracing the room outlines on page 33");
});

test("the stage list refreshes in place while drawing tasks run, without re-reading the plan", async ({
  page,
}) => {
  const counts = await liveDrawings(page, [
    runningDrawingTasks(),
    runningDrawingTasks({ task_number: 4, tasks_done: 3, answered: 32, request_seconds: 5,
                          current_task_label: "Finding north", current_task: "P2_north", current_target: "page-1" }),
  ]);
  const tracing = page.locator('[data-stage="rooms"]');
  await expect(tracing).toContainText("task 3 of 12");
  await page.clock.runFor(5000);
  await expect(tracing).toContainText("Finding north on page 1: task 4 of 12 in round 2. Waiting for the AI for 5 s. 32 tasks answered so far.");
  expect(counts.plan).toBe(1);
});

test("a timed-out drawing call is explained, and finishing redraws the screen once", async ({ page }) => {
  const problem = "Tracing the room outlines (page 33) got no reply within 300 seconds; it will be tried once more.";
  const counts = await liveDrawings(page, [
    runningDrawingTasks({ last_problem: problem }),
    { status: "done", step_state: "done", step: "skills", answered: 41, refused: 8, rounds: 5, last_problem: problem },
  ]);
  await expect(page.locator("[data-stage-problem]")).toHaveText(problem);
  const originalList = await page.locator(".job-stage-list").elementHandle();
  await page.clock.runFor(5000);
  await expect(page.locator('[data-stage="rooms"]')).toHaveClass(/done/);
  await expect.poll(() => counts.plan).toBe(2);
  await expect.poll(() => originalList.evaluate((element) => element.isConnected)).toBe(false);
  // The redraw also reads the tasks. Wait for that asynchronous read before advancing the clock:
  // waiting stages intentionally keep polling until Phase 1 completes.
  await expect.poll(() => counts.tasks).toBe(3);
  await page.clock.runFor(5000);
  await expect.poll(() => counts.tasks).toBe(4);
  expect(counts.plan).toBe(2);
});

test("polling stops when the person leaves the Drawings screen", async ({ page }) => {
  const counts = await liveDrawings(page, [runningDrawingTasks()]);
  await expect(page.locator('[data-stage="rooms"]')).toHaveClass(/active/);
  await page.clock.runFor(5000);
  await expect.poll(() => counts.tasks).toBe(2);
  await page.evaluate(() => { location.hash = "#/job/job-1/rooms"; });
  await expect(page.getByRole("heading", { name: "What the AI is doing" })).toHaveCount(0);
  const before = counts.tasks;
  await page.clock.runFor(20000);
  expect(counts.tasks).toBe(before);
});

test("drawing tasks left unanswered by a failed connection are listed, not ticked, and can be sent again", async ({
  page,
}) => {
  await preview(page, { status: { stage: "drawings" } });
  const posts = [];
  await page.route("**/api/page-reading**", (route) =>
    route.fulfill({ json: { status: "done", step_state: "done", pages_read: 38, page_count: 38 } }),
  );
  await page.route("**/api/skill-workflow**", (route) => route.fulfill({ json: { status: "needs_review", step_state: "done" } }));
  await page.route("**/api/drawing-tasks**", async (route) => {
    if (route.request().method() === "POST") {
      posts.push(route.request().postDataJSON());
      return route.fulfill({ json: { status: "running", step_state: "active" } });
    }
    return route.fulfill({
      json: {
        status: "done", step_state: "done", recovery: { action: "resume", label: "Try again" }, answered: 0, refused: 0, rounds: 1, calls: 3, connection_stopped: true, not_tried: 9,
        unresolved: [
          { task: "P0_dimensions", target: "page-20-dimension-1", label: "Reading the scale from a printed dimension", kind: "connection" },
          { task: "P2_north", target: "page-25", label: "Finding north", kind: "connection" },
        ],
      },
    });
  });
  await page.goto("/?preview=1#/job/job-1/drawings");
  await openReadDetail(page);
  const tracing = page.locator('[data-stage="rooms"]');
  await expect(tracing).not.toHaveClass(/done/);
  await expect(tracing).toContainText(
    "2 drawing tasks got no answer because the connection to the AI service kept failing, so the calls were stopped: Reading the scale from a printed dimension on page 20; Finding north on page 25. 9 more were not tried. Nothing was concluded about the drawings.",
  );
  await expect(page.locator(".job-status")).toContainText(
    "Some drawing tasks got no answer because the connection to the AI service failed.",
  );
  await tracing.getByRole("button", { name: "Try again" }).click();
  await expect.poll(() => posts.length).toBe(1);
  expect(posts[0]).toEqual({ project_id: "job-1", action: "resume" });
});

test("a stale walls-and-roof review says why and offers Try again instead of looking like it is still working", async ({
  page,
}) => {
  await preview(page, { status: { stage: "phase1", phase1_complete: true } });
  await page.route("**/api/page-reading**", (route) =>
    route.fulfill({ json: { status: "done", step_state: "done", pages_read: 38, page_count: 38 } }),
  );
  await page.route("**/api/drawing-tasks**", (route) => route.fulfill({ json: { status: "done", step_state: "done", answered: 13 } }));
  await page.route("**/api/skill-workflow**", (route) => route.fulfill({ json: { status: "stale", step_state: "waiting", recovery: { action: "resume", label: "Try again" } } }));
  await page.goto("/?preview=1#/job/job-1/drawings");
  await openReadDetail(page);
  const envelope = page.locator('[data-stage="envelope"]');
  await expect(envelope).not.toHaveClass(/active/);
  await expect(envelope).toContainText("Finished, but the drawings or inputs changed afterwards.");
  await expect(envelope).not.toContainText("Working through");
  await expect(envelope.getByRole("button", { name: "Try again" })).toBeVisible();
});

test("Phase 1 supervisor progress shows its current investigation and bounded cycle", async ({ page }) => {
  await preview(page, { status: { stage: "drawings" } });
  await page.route("**/api/page-reading**", (route) =>
    route.fulfill({ json: { status: "done", step_state: "done", pages_read: 38, page_count: 38 } }),
  );
  await page.route("**/api/page-extraction**", (route) =>
    route.fulfill({ json: { status: "done", step_state: "done", findings: [] } }),
  );
  await page.route("**/api/drawing-tasks**", (route) =>
    route.fulfill({ json: { status: "done", step_state: "done", answered: 12 } }),
  );
  await page.route("**/api/skill-workflow**", route => route.fulfill({ json: { status: "done", step_state: "done" } }));
  await page.route("**/api/phase1-supervisor**", route => route.fulfill({ json: {
    status: "running", step_state: "active", recovery: { action: "restart", label: "Restart this step" },
    step_label: "Checking the Shop's ceiling height on the ceiling plan (page 22)", cycle: 2, max_cycles: 3,
    gaps_found: 5, gaps_fixed: 2, spend: { cost_usd: .1234, unpriced_calls: 0 },
    exceptions: [{ message: "The Shop's north direction remains unresolved." }],
  } }));
  await page.route("**/api/job-calculation**", (route) => route.fulfill({ json: {
    status: "waiting", step_state: "waiting", readiness: { ready: false, reasons: ["Waiting for drawing review."] },
  } }));
  await page.goto("/?preview=1#/job/job-1/drawings");
  const supervisor = page.locator('[data-stage="supervisor"]');
  await expect(page.locator("[data-how-worked-out]")).toContainText("Investigation cycle 2 of 3");
  await expect(supervisor).toContainText("ceiling plan (page 22)");
  await expect(supervisor).toContainText("5 gaps found · 2 fixed");
  // The count is on the stage line only, not repeated in How this was worked out.
  await expect(page.locator("[data-how-worked-out]")).not.toContainText("gaps found");
  await expect(page.locator("[data-how-worked-out]")).toContainText("US$0.1234");
  await expect(supervisor).not.toContainText("US$");
  await expect(supervisor.locator("[data-supervisor-exceptions]")).toContainText("north direction remains unresolved");
  await expect(supervisor).not.toContainText("P7_ceiling_heights");
  await page.screenshot({ path: "test-results/supervisor-progress.png", fullPage: true });
});

test("supervisor recovery keeps confirmed status through a failed poll and shows resumed work", async ({ page }) => {
  await preview(page, { status: { phase1_complete: false } });
  let state = "running";
  let fail = false;
  let runId = "check-1";
  const posts = [];
  await page.route("**/api/phase1-supervisor**", async route => {
    if (route.request().method() === "POST") {
      posts.push(route.request().postDataJSON()); state = "stopping";
    } else if (fail) return route.abort();
    return route.fulfill({ json: { status: state, step_state: state === "stopping" ? "stopping" : "active", job_id: runId,
      cycle: 1, max_cycles: 3, step_label: "Checking the Shop's ceiling height (page 22)", spend: { cost_usd: .03 },
      recovery: state === "stopping" ? { action: null, label: "Restarting…" } : { action: "restart", label: "Restart this step" } } });
  });
  await page.clock.install();
  await page.goto("/?preview=1#/job/job-1/drawings");
  await openReadDetail(page);
  const check = page.locator('[data-stage="supervisor"]');
  // Wait for the first confirmed status before failing the polls; under load the first request could otherwise be
  // the one that fails, leaving nothing confirmed to keep.
  await expect(check.getByRole("button", { name: "Restart this step" })).toBeVisible();
  fail = true;
  await page.clock.runFor(5000);
  await expect(page.locator(".job-status")).toContainText("last confirmed progress");
  await expect(check.getByRole("button", { name: "Restart this step" })).toBeVisible();
  fail = false;
  await check.getByRole("button", { name: "Restart this step" }).click();
  await expect(check.getByRole("button", { name: "Restarting…" })).toBeDisabled();
  expect(posts).toEqual([{ project_id: "job-1", action: "restart", expected_run_id: "check-1" }]);
  runId = "check-2"; state = "running";
  await page.clock.runFor(5000);
  await expect(check.getByRole("button", { name: "Restart this step" })).toBeVisible();
});

test("empty-room results display unresolved model checks", async ({ page }) => {
  await preview(page, { status: { stage: "phase1", phase1_complete: true }, phase1_report: {
    supervisor_exceptions: [{ message: "The Shop's roof exposure remains unresolved." }],
  } });
  await page.goto("/?preview=1#/job/job-1/rooms/shop");
  await expect(page.locator("[data-model-exceptions]")).toContainText("roof exposure remains unresolved");
});

test("a result missing a room is labelled partial, and assumptions are listed separately", async ({ page }) => {
  const errors = [];
  page.on("pageerror", (error) => errors.push(error.message));
  await preview(page, { status: { stage: "phase2", phase1_complete: true }, phase1_report: {
    phase1_coverage: { complete: true, partial: true, partial_label: "Partial: 1 room not counted",
      partial_reasons: ["Storage is not counted: no area yet."] },
    supervisor_assumptions: [{ message: "Check what is above Shop; its roof exposure is assumed." }],
  } });
  // The uncounted rooms come from the job summary, the one count every screen shows.
  await page.route("**/api/job-summary**", (route) => route.fulfill({ json: {
    answer: { state: "building_only", headline: "Building-only load", total_kw: 4.2, rooms_counted: 1, rooms_found: 2,
              rooms_not_counted: [{ room_id: "storage", name: "Storage", why: "needs_area", reason: "needs an area typed in" }],
              not_counted_text: "1 needs an area" },
    completeness: { level: "partial", text: "Partial: 1 cooled room isn't counted yet (1 needs an area)." }, todos: [], counts: { total: 0, by_step: {} },
  } }));
  await page.goto("/?preview=1#/job/job-1/rooms/shop");
  const partial = page.locator("[data-phase1-partial]");
  await expect(partial.getByRole("heading", { name: "1 of 2 cooled rooms aren't counted yet" })).toBeVisible();
  // Grouped by reason since the text cuts (2026-12-08): one line per reason, the rooms behind "Show the rooms".
  await expect(partial.locator("[data-uncounted-line]")).toHaveText("1 room isn't counted: needs an area typed in");
  await expect(partial.locator("details a", { hasText: "Storage" })).toHaveCount(1);
  const assumptions = page.locator("[data-result-assumptions] details");
  await expect(assumptions).not.toHaveAttribute("open");
  await expect(assumptions.locator("summary")).toHaveText("1 assumption in this result");
  await expect(assumptions.getByText("its roof exposure is assumed", { exact: false })).toBeHidden();
  await assumptions.locator("summary").focus();
  await page.keyboard.press("Enter");
  await expect(assumptions.getByText("its roof exposure is assumed", { exact: false })).toBeVisible();
  await page.setViewportSize({ width: 390, height: 844 });
  await expect(partial).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  await page.screenshot({ path: "test-results/phase1-partial-mobile.png", fullPage: true });
  expect(errors).toEqual([]);
});

test("assumed values alone don't label a result partial", async ({ page }) => {
  await preview(page, { status: { stage: "phase2", phase1_complete: true }, phase1_report: {
    phase1_coverage: { complete: true, partial: false, partial_label: "", partial_reasons: [] },
    supervisor_assumptions: [{ message: "Its ceiling height is assumed." }],
  } });
  await page.goto("/?preview=1#/job/job-1/rooms/shop");
  await expect(page.locator("[data-result-assumptions] summary")).toHaveText("1 assumption in this result");
  await expect(page.locator("[data-phase1-partial]")).toBeHidden();
});

test("assumptions summary counts multiple items while the panel starts closed", async ({ page }) => {
  await preview(page, { phase1_report: {
    supervisor_assumptions: Array.from({ length: 8 }, (_, index) => ({ message: `Assumption ${index + 1}` })),
  } });
  await page.goto("/?preview=1#/job/job-1/rooms/shop");
  const assumptions = page.locator("[data-result-assumptions] details");
  await expect(assumptions.locator("summary")).toHaveText("8 assumptions in this result");
  await expect(assumptions).not.toHaveAttribute("open");
  await assumptions.locator("summary").click();
  await expect(assumptions.locator("li")).toHaveCount(8);
});

test("the room card stays in view beside the plan on wide screens and goes below it on phones", async ({ page }) => {
  const rooms = Array.from({ length: 24 }, (_, index) => ({
    ...plan.rooms[0],
    room_id: `room-${index}`,
    name: `Room ${index + 1}`,
  }));
  await preview(page, { rooms });
  await page.setViewportSize({ width: 1280, height: 700 });
  await page.goto("/?preview=1#/job/job-1/rooms/room-0");
  // Review desk (12 Dec 2026): the card sits in the desk's right pane, which scrolls on its own within the window.
  await expect(page.locator(".job-room-detail")).toBeVisible();
  const pane = page.locator("[data-desk-pane]");
  const wide = await pane.evaluate((element) => ({ bottom: element.getBoundingClientRect().bottom, overflow: getComputedStyle(element).overflowY }));
  expect(wide.bottom).toBeLessThanOrEqual(700);
  expect(wide.overflow).toBe("auto");
  await page.setViewportSize({ width: 390, height: 844 });
  const below = async () => (await pane.boundingBox()).y >= (await page.locator("[data-desk-plan]").boundingBox()).y + 1;
  await expect.poll(below).toBe(true);
});

test("each floor keeps cooled rooms visible and collapses clickable non-cooled rooms", async ({ page }) => {
  const room = (id, name, level, state) => ({
    ...plan.rooms[0], room_id: id, name, level, state,
  });
  await preview(page, { rooms: [
    room("bed", "Bedroom", "Ground", "done"),
    room("wardrobe", "Wardrobe", "Ground", "not_cooled"),
    room("plant", "Plant", "Ground", "left_out"),
    room("office", "Office", "First", "done"),
    room("coolroom", "Coolroom", "First", "sized_separately"),
  ] });
  // Review desk (12 Dec 2026): every floor's rooms are listed under All rooms, a floor to a section.
  await page.goto("/?preview=1#/job/job-1/rooms");
  await page.getByRole("tab", { name: "All rooms" }).click();
  const floors = page.locator(".job-desk-floor");
  await expect(floors).toHaveCount(2);
  await expect(floors.nth(0).getByRole("heading", { name: "Ground", exact: true })).toBeVisible();
  await expect(floors.nth(0).getByRole("button", { name: "Bedroom" })).toBeVisible();
  await expect(floors.nth(1).getByRole("button", { name: "Office" })).toBeVisible();
  const groundClosed = floors.nth(0).locator(".job-not-cooled");
  await expect(groundClosed.locator("summary")).toHaveText("2 rooms not cooled on this floor");
  await expect(groundClosed).not.toHaveAttribute("open");
  await expect(groundClosed.getByRole("button", { name: "Wardrobe" })).toBeHidden();
  await groundClosed.locator("summary").focus();
  await page.keyboard.press("Enter");
  await expect(groundClosed.getByRole("button", { name: "Wardrobe" })).toBeVisible();
  await groundClosed.getByRole("button", { name: "Wardrobe" }).click();
  await expect(page.locator(".job-room-detail h2")).toHaveText("Wardrobe");
  await page.goto("/?preview=1#/job/job-1/rooms");
  await page.getByRole("tab", { name: "All rooms" }).click();
  const firstClosed = page.locator(".job-desk-floor").nth(1).locator(".job-not-cooled");
  await expect(firstClosed.locator("summary")).toHaveText("1 room not cooled on this floor");
  await expect(firstClosed).not.toHaveAttribute("open");
});

test("Rooms shows one floor's plan at a time and opens the routed room's floor", async ({ page }) => {
  const levels = ["Ground", "First", "Second"];
  const rooms = levels.map((level, index) => ({ ...plan.rooms[0], room_id: `room-${index}`,
    name: `${level} room`, level, source_pages: [index + 1] }));
  const pages = levels.map((level, index) => ({ ...plan.pages[0], page: index + 1, level_name: level,
    title: `${level} plan` }));
  const outlines = levels.map((level, index) => ({ ...plan.outlines[0], room_id: `room-${index}`,
    name: `${level} room`, level, page: index + 1 }));
  await preview(page, { rooms, pages, outlines });
  // Review desk (12 Dec 2026): floor tabs above the plan replace the floor list; the card shows the routed room.
  await page.goto("/?preview=1#/job/job-1/rooms/room-2");
  await expect(page.getByRole("tablist", { name: "Floor" }).getByRole("tab")).toHaveText(["Ground", "First", "Second"]);
  await expect(page.getByRole("tab", { name: "Second" })).toHaveAttribute("aria-selected", "true");
  const plans = page.locator("[data-desk-plan] .job-plan-page");
  await expect(plans).toHaveCount(1);
  await expect(plans).toContainText("Second");
  await expect(page.locator(".job-room-detail h2")).toHaveText("Second room");
  await page.getByRole("tab", { name: "Ground" }).click();
  await expect(page.getByRole("tab", { name: "Ground" })).toHaveAttribute("aria-selected", "true");
  await expect(plans).toHaveCount(1);
  await expect(plans).toContainText("Ground");
});

test("a failed envelope step is named with its reason, and Try again resumes it", async ({ page }) => {
  await preview(page, { status: { stage: "drawings" } });
  const posts = [];
  await page.route("**/api/page-reading**", (route) =>
    route.fulfill({ json: { status: "done", step_state: "done", pages_read: 38, page_count: 38 } }),
  );
  await page.route("**/api/drawing-tasks**", (route) => route.fulfill({ json: { status: "done", step_state: "done", answered: 12 } }));
  await page.route("**/api/skill-workflow**", async (route) => {
    if (route.request().method() === "POST") {
      posts.push(route.request().postDataJSON());
      return route.fulfill({ json: { status: "running", step_state: "active" } });
    }
    return route.fulfill({
      json: {
        status: "failed", step_state: "failed", recovery: { action: "resume", label: "Try again" },
        failed_steps: [{
          id: "ceiling_height_volume", label: "Ceiling heights", kind: "answer_rejected",
          reason: "the AI's answer didn't pass the checks (Each inference must be an object with a field name.)",
          uses_it: ["Wall, roof and floor areas"],
        }],
      },
    });
  });
  await page.goto("/?preview=1#/job/job-1/drawings");
  await openReadDetail(page);
  const envelope = page.locator('[data-stage="envelope"]');
  await expect(envelope).toContainText(
    "Ceiling heights: the AI's answer didn't pass the checks (Each inference must be an object with a field name.). The other steps finished and are kept. Try again redoes ceiling heights, and wall, roof and floor areas if its answer changes.",
  );
  await expect(page.locator(".job-status")).toContainText("Ceiling heights stopped. Try again to continue; finished steps are kept.");
  await expect(page.locator('[data-stage="rooms"]')).toHaveClass(/done/);   // the drawing tasks are not blamed
  await envelope.getByRole("button", { name: "Try again" }).click();
  await expect.poll(() => posts.length).toBe(1);
  expect(posts[0]).toEqual({ project_id: "job-1", action: "resume", scope: "phase1_envelope" });
});

// The drawing review has finished; Phase 1 is started by the server, never by this page.
async function reviewFinished(page, calculations) {
  await preview(page, { status: { stage: "phase1", phase1_complete: false } });
  const seen = { gets: 0, posts: [] };
  await page.route("**/api/page-reading**", (route) =>
    route.fulfill({ json: { status: "done", step_state: "done", pages_read: 38, page_count: 38 } }),
  );
  await page.route("**/api/drawing-tasks**", (route) => route.fulfill({ json: { status: "done", step_state: "done", answered: 12 } }));
  await page.route("**/api/skill-workflow**", (route) => route.fulfill({ json: { status: "needs_review", step_state: "done" } }));
  await page.route("**/api/job-calculation**", (route) => {
    if (route.request().method() === "POST") {
      seen.posts.push(route.request().postDataJSON());
      return route.fulfill({ json: { status: "queued", step_state: "active", phase: "phase1_base_room" } });
    }
    const reply = calculations[Math.min(seen.gets, calculations.length - 1)];
    seen.gets += 1;
    return route.fulfill({ json: reply });
  });
  await page.clock.install();
  await page.goto("/?preview=1#/job/job-1/drawings");
  return seen;
}

test("after the review finishes the page waits for the server's Phase 1 start and never starts it itself", async ({
  page,
}) => {
  const seen = await reviewFinished(page, [
    { status: "none", step_state: "waiting", readiness: { ready: true } },
    { status: "running", step_state: "active", phase: "phase1_base_room", step_label: "Calculating the room load" },
  ]);
  const calculation = page.locator('[data-stage="calculation"]');
  await expect(calculation).toHaveClass(/active/);
  await expect(calculation).toContainText("Starting the building load calculation.");
  await page.clock.runFor(5000);
  await expect(calculation).toContainText("Calculating the room load");
  expect(seen.posts).toEqual([]);
});

test("Calculate now requires server readiness and an automatic startup failure", async ({ page }) => {
  const seen = await reviewFinished(page, [{ status: "none", step_state: "waiting", readiness: { ready: true }, offer_start: true }]);
  await openReadDetail(page);
  const calculation = page.locator('[data-stage="calculation"]');
  await expect(calculation.getByRole("button", { name: "Calculate now" })).toBeVisible();
  expect(seen.posts).toEqual([]);
  await calculation.getByRole("button", { name: "Calculate now" }).click();
  await expect.poll(() => seen.posts.length).toBe(1);
  expect(seen.posts[0]).toEqual({ project_id: "job-1", phase: "phase1_base_room", reviewer: "Job workspace" });
});

test("a blocked review never unlocks calculation after a minute while pages are reading", async ({ page }) => {
  await preview(page, { status: { phase1_complete: false } });
  await page.route("**/api/page-reading**", route => route.fulfill({ json: { status: "running", step_state: "active", read: 4, page_count: 38,
    recovery: { action: "restart", label: "Restart this step" } } }));
  await page.route("**/api/skill-workflow**", route => route.fulfill({ json: { status: "blocked", step_state: "failed",
    recovery: { action: "resume", label: "Check and resume", reason: "Waiting for reading the pages to finish." } } }));
  await page.route("**/api/job-calculation**", route => route.fulfill({ json: { status: "none", step_state: "waiting", offer_start: false,
    readiness: { ready: false, reasons: ["Waiting for reading the pages to finish."] } } }));
  await page.route("**/api/page-extraction**", route => route.fulfill({ json: { status: "none", step_state: "waiting",
    recovery: { action: "resume", label: "Check and resume", reason: "Waiting for reading the pages to finish." } } }));
  await page.route("**/api/drawing-tasks**", route => route.fulfill({ json: { status: "none", step_state: "waiting",
    recovery: { action: "resume", label: "Check and resume", reason: "Waiting for reading the pages to finish." } } }));
  await page.clock.install();
  await page.goto("/?preview=1#/job/job-1/drawings");
  await openReadDetail(page);
  await expect(page.locator('[data-stage="reading"], [data-stage="pages"]').getByRole("button", { name: "Restart this step" })).toBeVisible();
  await expect(page.locator('[data-stage="envelope"]').getByRole("button", { name: "Check and resume" })).toBeVisible();
  for (let tick = 0; tick < 15; tick++) await page.clock.runFor(5000);
  await expect(page.getByRole("button", { name: "Calculate now" })).toHaveCount(0);
  await expect(page.locator(".job-status")).toContainText("4 of 38 pages read");
  await page.screenshot({ path: "test-results/recovery-pages-reading.png", fullPage: true });
});

test("restart stays disabled until the old worker exits and resumes with one request", async ({ page }) => {
  await preview(page, { status: { phase1_complete: false } });
  let state = "running";
  let runId = "read-1";
  const posts = [];
  await page.route("**/api/page-reading**", async route => {
    if (route.request().method() === "POST") { posts.push(route.request().postDataJSON()); state = "stopping"; }
    return route.fulfill({ json: { status: state, job_id: runId, read: 4, page_count: 38,
      recovery: state === "stopping" ? { action: null, label: "Restarting…", reason: "Waiting for the current AI request to finish." }
        : { action: "restart", label: "Restart this step" } } });
  });
  await page.route("**/api/page-extraction**", route => route.fulfill({ json: { status: "none", step_state: "waiting",
    recovery: { action: "resume", label: "Check and resume", reason: "Waiting for reading the pages to finish." } } }));
  await page.route("**/api/drawing-tasks**", route => route.fulfill({ json: { status: "none", step_state: "waiting",
    recovery: { action: "resume", label: "Check and resume", reason: "Waiting for reading the pages to finish." } } }));
  await page.route("**/api/skill-workflow**", route => route.fulfill({ json: { status: "not_started", step_state: "waiting",
    recovery: { action: "resume", label: "Check and resume", reason: "Waiting for reading the pages to finish." } } }));
  await page.route("**/api/job-calculation**", route => route.fulfill({ json: { status: "none", step_state: "waiting",
    readiness: { ready: false, reasons: ["Waiting for reading the pages to finish."] } } }));
  await page.clock.install();
  await page.goto("/?preview=1#/job/job-1/drawings");
  await openReadDetail(page);
  const reading = page.locator('[data-stage="pages"]');
  await reading.getByRole("button", { name: "Restart this step" }).click();
  await expect(reading.getByRole("button", { name: "Restarting…", exact: true })).toBeDisabled();
  await page.clock.runFor(10000);
  expect(posts).toEqual([{ project_id: "job-1", action: "restart", expected_run_id: "read-1" }]);
  await page.reload();
  await openReadDetail(page);
  await expect(reading.getByRole("button", { name: "Restarting…", exact: true })).toBeDisabled();
  await page.screenshot({ path: "test-results/recovery-restarting.png", fullPage: true });
  state = "running";
  runId = "read-2";
  await page.clock.runFor(5000);
  await expect(reading.getByRole("button", { name: "Restart this step" })).toBeEnabled();
});

test("a failed status refresh keeps confirmed controls and retries polling", async ({ page }) => {
  await preview(page, { status: { phase1_complete: false } });
  let fail = false;
  await page.route("**/api/page-reading**", route => fail ? route.fulfill({ status: 503, json: { error: "Unavailable" } })
    : route.fulfill({ json: { status: "running", step_state: "active", read: 3, page_count: 38,
      recovery: { action: "restart", label: "Restart this step" } } }));
  await page.clock.install();
  await page.goto("/?preview=1#/job/job-1/drawings");
  await openReadDetail(page);
  const reading = page.locator('[data-stage="pages"]');
  await expect(reading).toContainText("3 of 38 pages read");
  fail = true;
  await page.clock.runFor(5000);
  await expect(page.locator(".job-status")).toContainText("Unable to refresh status");
  await expect(reading.getByRole("button", { name: "Restart this step" })).toBeVisible();
  fail = false;
  await page.clock.runFor(5000);
  await expect(page.locator(".job-status")).toContainText("3 of 38 pages read");
});

test("an out-of-date Phase 1 result says it is redone after the review, not that Results has exceptions", async ({
  page,
}) => {
  await reviewFinished(page, [{ status: "done", step_state: "done", phase: "phase1_base_room" }]);
  const calculation = page.locator('[data-stage="calculation"]');
  await expect(calculation).toContainText("The building load is recalculated when the drawing review finishes.");
  await expect(page.getByText("on Results")).toHaveCount(0);
});

test("a refused AI key stops page reading with a plain reason and Try again", async ({
  page,
}) => {
  await preview(page, { status: { stage: "drawings" } });
  const posts = [];
  await page.route("**/api/page-reading**", async (route) => {
    if (route.request().method() === "POST") {
      posts.push(route.request().postDataJSON());
      return route.fulfill({ json: { status: "queued", step_state: "active" } });
    }
    return route.fulfill({
      json: {
        status: "failed", step_state: "failed", recovery: { action: "resume", label: "Try again" },
        page_count: 73,
        problem:
          'None of 73 pages could be read (pages 1, 2, 3). First reason: The openrouter API returned HTTP 401: {"error":{"message":"API key expired.","code":401}} Retry to read them.',
      },
    });
  });
  await page.goto("/?preview=1#/job/job-1/drawings");
  await openReadDetail(page);
  const reading = page.locator(".job-stage", { hasText: "Read every page" });
  await expect(reading).toContainText(
    "The AI key on this computer was refused (it may have expired).",
  );
  await expect(page.getByText("HTTP 401")).toHaveCount(0);
  await expect(page.locator("[role=status]").first()).toContainText(
    "The AI key on this computer was refused",
  );
  await reading.getByRole("button", { name: "Try again" }).click();
  await expect.poll(() => posts.length).toBe(1);
  expect(posts[0]).toEqual({ project_id: "job-1", action: "resume" });
});

test("Rooms shows per-room Phase 1 evidence without asking anyone to draw", async ({
  page,
}) => {
  await preview(page);
  await page.goto("/?preview=1#/job/job-1/rooms/shop");
  await expect(
    page.getByRole("heading", { name: "What the load is worked out from" }),
  ).toBeVisible();
  await expect(page.getByText("1 wall to outside")).toBeVisible();
  await expect(
    page.getByText("Assumed ground slab from the drawing."),
  ).toBeVisible();
  await expect(page.getByText("Working out walls and roof")).toBeVisible();
  await expect(page.getByText(/draw a room|trace a room/i)).toHaveCount(0);
  // The room table beside the card is gone (review desk, 12 Dec 2026): the room is selected on the plan instead.
  await expect(page.locator('.job-plan polygon.selected[data-room-id="shop"]')).toBeVisible();
});

// Rooms-step changes are kept until Apply changes, then sent in one quick-fix request with one load update (user,
// 19 Dec 2026). Before, each change saved through its own endpoint and updated the load by itself.
test("Correct area is kept, then applied through quick fixes with a load update", async ({
  page,
}) => {
  await preview(page);
  let saved, calculated;
  await page.route("**/api/quick-fix", async (route) => {
    saved = route.request().postDataJSON();
    await route.fulfill({ json: { applied: [] } });
  });
  await page.route("**/api/job-calculation", async (route) => {
    if (route.request().method() === "POST") calculated = route.request().postDataJSON();
    await route.fulfill({
      json: { status: "done", step_state: "done", phase: "phase1_base_room" },
    });
  });
  await page.goto("/?preview=1#/job/job-1/rooms/shop");
  await page.getByRole("button", { name: "Correct the area" }).click();
  const input = page.getByLabel("Correct the area of Shop");
  await input.fill("53.2");
  await page.getByRole("button", { name: "Change area" }).click();
  expect(saved).toBeUndefined();
  await page.getByRole("button", { name: "Apply changes" }).click();
  await expect.poll(() => saved?.rooms?.[0]).toEqual({ room_id: "shop", area_m2: 53.2 });
  await expect.poll(() => calculated?.project_id).toBe("job-1");
});

test("a saved area whose load can't update yet says it was saved, not that it couldn't be", async ({
  page,
}) => {
  // Full sample-house run, 10 Dec 2026: the model check was still running, so the update was refused, and the screen
  // said "Could not save the area" for an area that was saved.
  await preview(page);
  let saved;
  await page.route("**/api/quick-fix", async (route) => {
    saved = route.request().postDataJSON();
    await route.fulfill({ json: { applied: [] } });
  });
  await page.route("**/api/job-calculation", async (route) => {
    if (route.request().method() === "POST")
      await route.fulfill({
        status: 400,
        json: { error: "Finish checking the empty-room model before calculating." },
      });
    else
      await route.fulfill({
        json: { status: "done", step_state: "done", phase: "phase1_base_room" },
      });
  });
  await page.goto("/?preview=1#/job/job-1/rooms/shop");
  await page.getByRole("button", { name: "Correct the area" }).click();
  await page.getByLabel("Correct the area of Shop").fill("53.2");
  await page.getByRole("button", { name: "Change area" }).click();
  await page.getByRole("button", { name: "Apply changes" }).click();
  await expect.poll(() => saved?.rooms?.[0]?.area_m2).toBe(53.2);
  await expect(
    page.getByText("Saved, but the load didn't update: Finish checking the empty-room model before calculating. Press Update the load to try again."),
  ).toBeVisible();
  await expect(page.getByText(/Could not save/)).toHaveCount(0);
});

test("ceiling height goes through Apply changes and wall edits use envelope classification", async ({
  page,
}) => {
  await preview(page);
  let saved,
    classification,
    calculationCount = 0;
  // A summary that loads, so each Apply finishes (it waits for the new figures) before the next one.
  await page.route("**/api/job-summary?**", (route) => route.fulfill({ json: { answer: { state: "current", total_kw: 4.2 }, todos: [], counts: { by_step: {} } } }));
  await page.route("**/api/quick-fix", async (route) => {
    saved = route.request().postDataJSON();
    await route.fulfill({ json: { applied: [] } });
  });
  await page.route("**/api/reviewer-room-geometry", async (route) => {
    classification = route.request().postDataJSON();
    await route.fulfill({ json: {} });
  });
  await page.route("**/api/job-calculation", async (route) => {
    if (route.request().method() === "POST") calculationCount++;
    await route.fulfill({
      json: { status: "done", step_state: "done", phase: "phase1_base_room" },
    });
  });
  await page.goto("/?preview=1#/job/job-1/rooms/shop");
  await page
    .getByRole("button", { name: "Change", exact: true })
    .first()
    .click();
  await page.getByLabel("Ceiling height in metres").fill("3.2");
  await page.getByRole("button", { name: "Change the height" }).click();
  expect(saved).toBeUndefined();
  await page.getByRole("button", { name: "Apply changes" }).click();
  await expect.poll(() => saved?.rooms?.[0]).toEqual({ room_id: "shop", ceiling_height_mm: 3200 });
  await expect.poll(() => calculationCount).toBe(1);
  // Walls and roof are kept for Apply changes too (step 3, 19 Dec 2026), then saved as the envelope classification
  // they always were, with one load update.
  await page.goto("/?preview=1#/job/job-1/rooms/shop");
  await page.getByRole("button", { name: "Change a wall or the roof" }).click();
  await page.locator("select[name='edge-0']").selectOption("mall");
  await page.getByRole("button", { name: "Change the walls and roof" }).click();
  await expect(page.locator("[data-envelope-kept]")).toBeVisible();
  expect(classification).toBeUndefined();
  await page.getByRole("button", { name: "Change a wall or the roof" }).click();
  await expect(page.locator("select[name='edge-0']")).toHaveValue("mall");
  await page.getByRole("button", { name: "Change the walls and roof" }).click();
  await page.getByRole("button", { name: "Apply changes" }).click();
  await expect.poll(() => classification?.edges?.[0]?.boundary).toBe("mall");
  expect(classification).toMatchObject({ project_id: "job-1", action: "classify_envelope", room_id: "shop", reviewer: "Job workspace" });
  await expect.poll(() => calculationCount).toBe(2);
});

test("Results stay locked before Phase 2 is complete", async ({ page }) => {
  await preview(page);
  await page.goto("/?preview=1#/job/job-1/results");
  await expect(
    page.getByRole("heading", { name: "Rooms and operating loads" }),
  ).toBeVisible();
  await expect(page.getByText("4.2", { exact: true })).toHaveCount(0);
});

test("Operating loads show room inputs and sources without blocking typical values", async ({
  page,
}) => {
  await preview(page);
  await page.goto("/?preview=1#/job/job-1/operating");
  await expect(
    page.getByRole("heading", { name: "Rooms and operating loads" }),
  ).toBeVisible();
  await expect(page.getByText("People", { exact: true })).toBeVisible();
  await expect(page.getByText("Typical value", { exact: true })).toBeVisible();
  await expect(
    page.getByText("No required operating-load answers are waiting."),
  ).toBeVisible();
});

test("an equipment card shows its schedule code, the printed quantity and how plan labels were tied to it", async ({
  page,
}) => {
  await preview(page, { status: { phase1_complete: true } });
  await page.route("**/api/page-extraction**", (route) =>
    route.fulfill({
      json: {
        status: "done", step_state: "done",
        findings: [
          {
            id: "eq-1", status: "accepted", pages: [5, 19], evidence: "supported",
            value: { code: "E21", name: "UB FRIDGE", quantity: 10 },
            schedule_notes: ["Also labelled on the plans as UB FR 1500 (page 19): the same scheduled item, counted once."],
          },
          {
            id: "eq-2", status: "proposed", pages: [19], evidence: "supported",
            value: { code: "", name: "UB FRIDGE", quantity: 1 },
            possibly_same_as: [{ id: "eq-1", label: "E21 UB FRIDGE" }, { id: "eq-3", label: "E02 UB FRIDGE" }],
          },
        ],
      },
    }),
  );
  await page.goto("/?preview=1#/job/job-1/operating");
  const cards = page.locator(".job-equipment-list li");
  await expect(cards.first()).toContainText("E21 UB FRIDGE × 10");
  await expect(cards.first().locator("[data-schedule-note]")).toHaveText(
    "Also labelled on the plans as UB FR 1500 (page 19): the same scheduled item, counted once.",
  );
  await expect(cards.nth(1).locator("[data-possible-duplicate]")).toHaveText(
    "Possibly the same as E21 UB FRIDGE or E02 UB FRIDGE; reject it if so.",
  );
});

test("Jobs and job details routes render the guided journey", async ({
  page,
}) => {
  await preview(page);
  await page.goto("/?preview=1#/jobs");
  await expect(page.getByRole("heading", { name: "Jobs" })).toBeVisible();
  await expect(page.getByRole("link", { name: "New job" })).toBeVisible();
  await page.goto("/?preview=1#/job/job-1/project");
  await expect(
    page.getByRole("heading", { name: "Job details" }),
  ).toBeVisible();
  await expect(page.locator("#jobApp input[name=address]")).toHaveValue(
    "1 Main Street",
  );
});

test("current Results show the total, room bars and assumptions", async ({
  page,
}) => {
  await preview(page, {
    status: {
      phase1_complete: true,
      phase2_complete: true,
      results_ready: true,
      result_stale: false,
    },
    final_report: {
      included_scope_peak: {
        final_design_total_kw: 4.2,
        design_total_kw: 4.2,
        safety_factor: 1.1,
      },
      room_peaks: [
        { name: "Shop", design_total_kw: 4.2, components: { people: 1.2 } },
      ],
    },
    rooms: [
      {
        ...plan.rooms[0],
        state: "done",
        phase1_kw: 2.5,
        final_kw: 4.2,
        final_w_m2: 84,
      },
    ],
  });
  await page.route("**/api/projects", (route) =>
    route.fulfill({
      json: [{ ...project, phase2_complete: true, results_ready: true }],
    }),
  );
  await page.route("**/api/job-status**", (route) =>
    route.fulfill({
      json: {
        ...plan.status,
        phase1_complete: true,
        phase2_complete: true,
        results_ready: true,
        result_stale: false,
      },
    }),
  );
  await page.goto("/?preview=1#/job/job-1/results");
  await expect(
    page.getByRole("heading", { name: "Preliminary cooling load for the tenancy" }),
  ).toBeVisible();
  await expect(page.locator(".job-total")).toContainText("4.2");
  await expect(page.locator(".job-stacked-bar")).toHaveAttribute(
    "aria-label",
    /People/,
  );
  await expect(page.getByText("Window shading is not resolved")).toBeVisible();
  // A project policy that sets an allowance is still shown.
  await expect(page.getByText("Safety allowance, 10%")).toBeVisible();
});

test("Results show household counted once only for a house report", async ({ page }) => {
  const adjustment = {
    people_in_rooms: 6, people_counted: 3, removed_sensible_kw: 0.45,
    removed_latent_kw: 0, basis: "The household is counted once in the whole-house total.",
  };
  const finalReport = {
    included_scope_peak: {
      final_design_total_kw: 4.2, design_total_kw: 4.2, display_hour: 19,
      household_counted_once: adjustment,
    },
    room_peaks: [{ name: "Shop", design_total_kw: 4.2, components: { people: 1.2 } }],
  };
  await preview(page, {
    status: { phase1_complete: true, phase2_complete: true, results_ready: true, result_stale: false },
    final_report: finalReport,
    rooms: [{ ...plan.rooms[0], state: "done", phase1_kw: 2.5, final_kw: 4.2, final_w_m2: 84 }],
  });
  await page.goto("/?preview=1#/job/job-1/results");
  await expect(page.getByText("Household counted once: the rooms hold 6 people at 19:00, the house has 3 — 0.5 kW of people heat not counted twice.")).toBeVisible();

  const shopReport = structuredClone(finalReport);
  delete shopReport.included_scope_peak.household_counted_once;
  await preview(page, {
    status: { phase1_complete: true, phase2_complete: true, results_ready: true, result_stale: false },
    final_report: shopReport,
    rooms: [{ ...plan.rooms[0], state: "done", phase1_kw: 2.5, final_kw: 4.2, final_w_m2: 84 }],
  });
  await page.goto("/?preview=1#/job/job-1/results");
  await expect(page.getByText(/Household counted once:/)).toHaveCount(0);
});

test("Results show the load through the year, month by hour, with the sizing month", async ({
  page,
}) => {
  const months = ["January", "February", "March", "April", "May", "June", "July", "August",
    "September", "October", "November", "December"];
  const seasonal = {
    monthly: true, design_month: "March", design_hour: 15, design_kw: 5.4,
    months: months.map((month, index) => ({
      scenario_id: `m${index + 1}`, month,
      hourly_kw: Array.from({ length: 24 }, (_v, hour) =>
        hour >= 9 && hour <= 21 ? Number((3 + (month === "March" ? 2.4 : 1) * Math.sin(((hour - 9) / 12) * Math.PI)).toFixed(2)) : 0.4),
      peak_kw: month === "March" ? 5.4 : 4.0, peak_hour: 15,
    })),
  };
  await preview(page, {
    status: { phase1_complete: true, phase2_complete: true, results_ready: true, result_stale: false },
    final_report: {
      included_scope_peak: { final_design_total_kw: 5.4, design_total_kw: 5.4, safety_factor: 1.0, safety_allowance_kw: 0 },
      room_peaks: [{ name: "Shop", design_total_kw: 5.4 }],
      seasonal,
    },
    rooms: [{ ...plan.rooms[0], state: "done", phase1_kw: 2.5, final_kw: 5.4, final_w_m2: 84 }],
  });
  await page.route("**/api/projects", (route) =>
    route.fulfill({ json: [{ ...project, phase2_complete: true, results_ready: true }] }),
  );
  await page.route("**/api/job-status**", (route) =>
    route.fulfill({ json: { ...plan.status, phase1_complete: true, phase2_complete: true, results_ready: true, result_stale: false } }),
  );
  await page.goto("/?preview=1#/job/job-1/results");
  const section = page.getByRole("region", { name: "Load through the year" });
  await expect(section).toBeVisible();
  await expect(section).toContainText("5.4 kW in March at 15:00, sizes the system");
  await expect(section.locator("tbody tr")).toHaveCount(12);
  await expect(section.locator("tbody tr").first().locator(".job-year-cell")).toHaveCount(24);
  await expect(section.locator(".job-year-design th")).toHaveText("March");
  await expect(section.locator(".job-year-cell.peak")).toHaveCount(12);
  if (process.env.ARCHIE_YEAR_SCREENSHOT) {
    await section.screenshot({ path: process.env.ARCHIE_YEAR_SCREENSHOT });
  }
  await page.setViewportSize({ width: 390, height: 800 });
  // At phone width the grid scrolls inside its own box; the page itself doesn't scroll sideways.
  await expect
    .poll(() => page.evaluate(() => document.documentElement.scrollWidth))
    .toBeLessThanOrEqual(390);
  const wrap = section.locator(".job-table-wrap");
  expect(await wrap.evaluate((el) => el.scrollWidth > el.clientWidth)).toBe(true);
});

test("Results with no safety allowance show no allowance line", async ({
  page,
}) => {
  await preview(page, {
    status: {
      phase1_complete: true,
      phase2_complete: true,
      results_ready: true,
      result_stale: false,
    },
    final_report: {
      included_scope_peak: {
        final_design_total_kw: 4.2,
        design_total_kw: 4.2,
        safety_factor: 1.0,
        safety_allowance_kw: 0,
      },
      room_peaks: [{ name: "Shop", design_total_kw: 4.2 }],
    },
    rooms: [
      {
        ...plan.rooms[0],
        state: "done",
        phase1_kw: 2.5,
        final_kw: 4.2,
        final_w_m2: 84,
      },
    ],
  });
  await page.route("**/api/projects", (route) =>
    route.fulfill({
      json: [{ ...project, phase2_complete: true, results_ready: true }],
    }),
  );
  await page.route("**/api/job-status**", (route) =>
    route.fulfill({
      json: {
        ...plan.status,
        phase1_complete: true,
        phase2_complete: true,
        results_ready: true,
        result_stale: false,
      },
    }),
  );
  await page.goto("/?preview=1#/job/job-1/results");
  await expect(page.locator(".job-total")).toContainText("4.2");
  await expect(page.locator(".job-grand-total")).toContainText("4.2");
  await expect(page.getByText(/Safety allowance/)).toHaveCount(0);
});

test("stale Results remain visible and offer a final-load update", async ({
  page,
}) => {
  await preview(page, {
    status: {
      phase1_complete: true,
      phase2_complete: true,
      results_ready: true,
      result_stale: true,
    },
    final_report: {
      included_scope_peak: {
        final_design_total_kw: 4.2,
        design_total_kw: 4.2,
        safety_factor: 1.1,
      },
      room_peaks: [{ name: "Shop", design_total_kw: 4.2 }],
    },
    rooms: [
      {
        ...plan.rooms[0],
        state: "done",
        phase1_kw: 2.5,
        final_kw: 4.2,
        final_w_m2: 84,
      },
    ],
  });
  await page.route("**/api/projects", (route) =>
    route.fulfill({
      json: [
        {
          ...project,
          phase2_complete: true,
          results_ready: true,
          result_stale: true,
        },
      ],
    }),
  );
  await page.route("**/api/job-status**", (route) =>
    route.fulfill({
      json: {
        ...plan.status,
        phase1_complete: true,
        phase2_complete: true,
        results_ready: true,
        result_stale: true,
      },
    }),
  );
  await page.goto("/?preview=1#/job/job-1/results");
  await expect(page.locator(".job-result-summary.stale")).toBeVisible();
  await expect(page.getByText("Out of date.", { exact: true })).toBeVisible();
  await expect(
    page.getByRole("button", { name: "Update the final load" }),
  ).toBeVisible();
});

test("Export waits for readiness and the preview fits 375 pixels", async ({
  page,
}) => {
  await preview(page);
  await page.setViewportSize({ width: 375, height: 812 });
  await page.goto("/?preview=1#/job/job-1/drawings");
  await expect(page.locator(".job-step")).toHaveCount(3);
  await expect(page.getByRole("link", { name: "Report", exact: true })).toHaveAttribute("href", "#/job/job-1/results");
  await expect(page.locator("[data-job-export]")).toBeDisabled();
  await expect
    .poll(() => page.evaluate(() => document.documentElement.scrollWidth))
    .toBe(375);
  await page.keyboard.press("Tab");
  await expect
    .poll(() =>
      page.evaluate(
        () => getComputedStyle(document.activeElement).outlineStyle,
      ),
    )
    .not.toBe("none");
  await page.emulateMedia({ reducedMotion: "reduce" });
  await expect
    .poll(() =>
      page
        .locator(".job-stage-icon")
        .first()
        .evaluate((el) => getComputedStyle(el, ":after").animationName),
    )
    .toBe("none");
});

test("New job is one large drop tile; a chosen PDF uploads, starts the server job and opens the check screen", async ({
  page,
}) => {
  await preview(page);
  let started;
  await page.route("**/api/upload", (route) =>
    route.fulfill({ json: { id: "new-job", pages: 2 } }),
  );
  await page.route("**/api/new-job**", async (route) => {
    if (route.request().method() === "POST") {
      started = route.request().postDataJSON();
      return route.fulfill({ json: { id: "new-job", state: "running", step_state: "active" } });
    }
    return route.fulfill({
      json: { id: "new-job", state: "running", step_state: "active", analysed: false, drawings_ready: false,
              step_label: "Reading the PDF: page titles, drawing types and previews" },
    });
  });
  await page.goto("/?preview=1#/new-job");
  const tile = page.getByRole("button", { name: /Drop the PDF here/ });
  await expect(tile).toBeVisible();
  await expect(tile).toContainText("or click to choose it from your Downloads");
  const box = await tile.boundingBox();
  expect(box.height).toBeGreaterThanOrEqual(300);
  await page.locator("#job-pdf").setInputFiles({
    name: "sample.pdf",
    mimeType: "application/pdf",
    buffer: Buffer.from("%PDF-1.4"),
  });
  await expect.poll(() => started?.project_id).toBe("new-job");
  await expect(page).toHaveURL(/#\/job\/new-job\/check/);
  await page.evaluate(() => { location.hash = "#/job/new-job/drawings"; });
  await expect(page).toHaveURL(/#\/job\/new-job\/drawings/);
  const preparation = page.locator("[data-preparation-stage]");
  await expect(preparation).toContainText("Prepare the drawing set");
  await expect(preparation).toContainText("Reading the PDF: page titles");
  await expect(page.locator(".job-status")).toContainText("Archie is reading the PDF");
});

test("New job refuses a file that isn't a PDF and says why", async ({ page }) => {
  await preview(page);
  let uploads = 0;
  await page.route("**/api/upload", (route) => {
    uploads += 1;
    return route.fulfill({ json: { id: "x" } });
  });
  await page.goto("/?preview=1#/new-job");
  await page.locator("#job-pdf").setInputFiles({
    name: "notes.txt",
    mimeType: "text/plain",
    buffer: Buffer.from("hello"),
  });
  await expect(page.getByRole("alert")).toContainText("notes.txt isn’t a PDF");
  expect(uploads).toBe(0);
});

test("a stopped PDF reading offers Try again, which restarts the server job", async ({ page }) => {
  await preview(page);
  const posts = [];
  await page.route("**/api/new-job**", async (route) => {
    if (route.request().method() === "POST") {
      posts.push(route.request().postDataJSON());
      return route.fulfill({ json: { state: "running", step_state: "active" } });
    }
    return route.fulfill({
      json: { id: "job-1", state: "failed", step_state: "failed", recovery: { action: "resume", label: "Try again" }, analysed: false, drawings_ready: false,
              error: "Reading the PDF stopped before it finished (the server was restarted). Start it again." },
    });
  });
  await page.goto("/?preview=1#/job/job-1/drawings");
  await openReadDetail(page);
  const preparation = page.locator("[data-preparation-stage]");
  await expect(preparation).toContainText("stopped before it finished");
  await preparation.getByRole("button", { name: "Try again" }).click();
  await expect.poll(() => posts.length).toBe(1);
  expect(posts[0]).toEqual({ project_id: "job-1", action: "resume" });
});

test("failed preparation remains recoverable even when a drawing packet already exists", async ({ page }) => {
  await preview(page, { status: { phase1_complete: false } });
  await page.route("**/api/new-job**", route => route.fulfill({ json: { state: "failed", step_state: "failed", drawings_ready: true,
    recovery: { action: "resume", label: "Try again" }, error: "Preparing the checks stopped." } }));
  await page.goto("/?preview=1#/job/job-1/drawings");
  await openReadDetail(page);
  const preparation = page.locator("[data-preparation-stage]");
  await expect(preparation).not.toHaveClass(/done/);
  await expect(preparation.getByRole("button", { name: "Try again" })).toBeVisible();
});

test("a prepared job shows the drawing set step as done", async ({ page }) => {
  await preview(page, { status: { stage: "rooms" } });
  await page.route("**/api/new-job**", (route) =>
    route.fulfill({ json: { id: "job-1", state: "done", step_state: "done", analysed: true, drawings_ready: true, pages: 38 } }),
  );
  await page.goto("/?preview=1#/job/job-1/drawings");
  await expect(page.locator(".job-stage.done", { hasText: "Prepare the drawing set" })).toContainText("38 pages ready.");
  await expect(page.locator("[data-start-new-job]")).toHaveCount(0);
});

test("real plan fixture draws only clear outlines, hatches refrigeration, and lists the untraced Bar", async ({
  page,
}) => {
  await realContractPreview(page, needsAreaFixture);
  await page.goto(`/?preview=1#/job/${needsAreaFixture.status.id}/drawings`);
  // 18 Dec 2026 (first-run plan, Task 5.2): the page's drawing may sit under the rooms, faded, as the only image.
  await expect(page.locator(".job-plan image:not(.job-plan-drawing)")).toHaveCount(0);
  await expect(
    page.locator(
      '.job-plan polygon[data-room-id="room-use:unassigned-level:coolroom"]',
    ),
  ).toHaveAttribute("fill", /refrigeration-/);
  await expect(
    page.locator(".job-plan defs pattern[id^='refrigeration-']"),
  ).toHaveCount(1);
  await page.goto(`/?preview=1#/job/${needsAreaFixture.status.id}/rooms`);
  await page.getByRole("tab", { name: "All rooms" }).click(); // review desk: the room table is under All rooms
  const barRow = page.locator(".job-room-table tr").filter({ hasText: "Bar" });
  await expect(barRow).toContainText("No outline");
  await expect(barRow).toContainText("Type the area");
  await expect(page.locator(".job-plan image:not(.job-plan-drawing)")).toHaveCount(0);
  await expect(page.locator(".job-plan polygon.assumed")).toHaveCount(0);
});

test("every documented room state is distinct and Needs you contains only actionable rooms", async ({
  page,
}) => {
  const fixture = copy(needsAreaFixture);
  const rooms = fixture.rooms;
  rooms.push(
    {
      room_id: "test-surfaces",
      name: "Surface room",
      level: "",
      area_m2: 20,
      area_label: "AI estimate from the plan",
      area_basis: "estimate",
      phase1_kw: null,
      final_kw: null,
      kind: "comfort",
      included: true,
      has_outline: false,
      state: "finding_surfaces",
      source_pages: [],
    },
    {
      room_id: "test-area-reading",
      name: "Area room",
      level: "",
      area_m2: null,
      area_label: "",
      area_basis: "",
      phase1_kw: null,
      final_kw: null,
      kind: "comfort",
      included: true,
      has_outline: false,
      state: "finding_area",
      source_pages: [],
    },
    {
      room_id: "test-use",
      name: "Unclear room",
      level: "",
      area_m2: 12,
      area_label: "Printed on the drawing",
      area_basis: "printed",
      phase1_kw: null,
      final_kw: null,
      kind: "comfort",
      included: true,
      has_outline: false,
      state: "needs_use",
      source_pages: [],
    },
    {
      room_id: "test-left",
      name: "Plant",
      level: "",
      area_m2: null,
      area_label: "",
      area_basis: "",
      phase1_kw: null,
      final_kw: null,
      kind: "not_a_room",
      included: false,
      has_outline: false,
      state: "left_out",
      source_pages: [],
    },
  );
  await realContractPreview(page, fixture);
  await page.goto(`/?preview=1#/job/${fixture.status.id}/rooms`);
  await page.getByRole("tab", { name: "All rooms" }).click(); // review desk: the room table is under All rooms
  const states = [
    ["Kitchen", "Calculated"],
    ["Surface room", "Working out walls and roof"],
    ["Area room", "Working out its area"],
    ["Bar", "Type the area"],
    ["Unclear room", "Say what the room is used for"],
    ["Coolroom", "Not in this load"],
    ["Plant", "Left out"],
  ];
  for (const [name, state] of states) {
    await expect(
      page.locator(".job-room-table tr").filter({ hasText: name }),
    ).toContainText(state);
  }
  const needs = page.locator(".job-needs li");
  await expect(page.locator(".job-needs h2")).toHaveText("2 rooms need you");
  await expect(needs).toHaveCount(2);
  await expect(page.locator(".job-needs")).not.toContainText("Area room");
  await expect(page.locator(".job-needs")).not.toContainText("Surface room");
});

test("Phase 1 completion controls the Drawings calculation check and failure copy", async ({
  page,
}) => {
  const fixture = copy(doneFixture);
  fixture.status.phase1_complete = false;
  await realContractPreview(page, fixture);
  await page.goto(`/?preview=1#/job/${fixture.status.id}/drawings`);
  await openReadDetail(page);
  const calc = page
    .locator(".job-stage")
    .filter({ hasText: "Calculate each room’s building load" });
  await expect(calc).not.toHaveClass(/done/);
  await page.route("**/api/skill-workflow**", (route) =>
    route.fulfill({
      json: {
        status: "failed", step_state: "failed", recovery: { action: "resume", label: "Try again" },
        remediation: "Internal evidence tasks need operator exceptions",
      },
    }),
  );
  await page.reload();
  await openReadDetail(page);
  const envelope = page
    .locator(".job-stage")
    .filter({ hasText: "Review room names and site" });
  await expect(envelope).toContainText(
    "The room and site review stopped part-way. Its saved findings are kept.",
  );
  await expect(
    envelope.getByRole("button", { name: "Try again" }),
  ).toBeVisible();
  await expect(envelope).not.toContainText("evidence tasks");
});

test("an operating load job that is running or already current never starts another full calculation", async ({
  page,
}) => {
  for (const state of ["running", "current"]) {
    const fixture = copy(doneFixture);
    fixture.status.phase1_complete = true;
    fixture.status.needs_you = { ...fixture.status.needs_you, phase2: 0 };
    fixture.status.results_ready = state === "current";
    fixture.status.result_stale = false;
    await realContractPreview(page, fixture);
    let posts = 0;
    await page.route("**/api/job-calculation", async (route) => {
      if (route.request().method() === "POST") posts++;
      await route.fulfill({
        json: { status: state === "running" ? "running" : "done" },
      });
    });
    if (state === "running") {
      await page.route("**/api/job-calculation**", async (route) => {
        if (route.request().method() === "POST") posts++;
        await route.fulfill({ json: { status: "running", step_state: "active" } });
      });
    }
    await page.goto(`/?preview=1#/job/${fixture.status.id}/operating`);
    await page.waitForTimeout(100);
    expect(posts).toBe(0);
  }
});

test("Results use room-plan areas and loads and shade by final W/m²", async ({
  page,
}) => {
  const fixture = copy(doneFixture);
  fixture.status.phase1_complete = true;
  fixture.status.phase2_complete = true;
  fixture.status.results_ready = true;
  fixture.status.result_stale = false;
  fixture.final_report.included_scope_peak = {
    final_design_total_kw: 9.6,
    design_total_kw: 8.7,
    safety_factor: 1.1,
  };
  fixture.final_report.room_peaks = [
    { name: "Bar", design_total_kw: 99, components: { people: 1.5 } },
  ];
  const bar = fixture.rooms.find((room) => room.name === "Bar");
  bar.final_kw = 2.4;
  bar.final_w_m2 = 196.7;
  await realContractPreview(page, fixture);
  await page.goto(`/?preview=1#/job/${fixture.status.id}/results`);
  const row = page.locator(".job-results-table tr").filter({ hasText: "Bar" });
  await expect(row).toContainText("12.2");
  await expect(row).toContainText("2.4 kW");
  await expect(row).not.toContainText("99 kW");
  await expect(
    page.locator(".job-plan text").filter({ hasText: "197 W/m²" }),
  ).toHaveCount(1);
});

test("a stale report explains its old total without claiming that zero rooms were counted", async ({
  page,
}) => {
  const fixture = copy(doneFixture);
  fixture.status.phase1_complete = false;
  fixture.status.phase2_complete = false;
  fixture.status.results_ready = true;
  fixture.status.result_stale = true;
  fixture.final_report.included_scope_peak = {
    final_design_total_kw: 33.8,
    design_total_kw: 30.7,
    safety_factor: 1.1,
    display_hour: 14,
  };
  fixture.final_report.room_peaks = [
    {
      name: "Bar",
      design_total_kw: 3.7,
      components: { outside_air: 1.2, people: 0.5 },
    },
    { name: "Kitchen", design_total_kw: 12.2 },
    { name: "Shop", design_total_kw: 14.8 },
  ];
  fixture.rooms.forEach((room) => {
    if (room.kind === "comfort") {
      room.phase1_kw = null;
      room.final_kw = null;
      room.state = "finding_surfaces";
    }
  });
  await realContractPreview(page, fixture);
  await page.goto(`/?preview=1#/job/${fixture.status.id}/results`);
  await expect(page.locator(".job-total")).toContainText("33.8");
  await expect(page.locator(".job-result-summary")).toContainText(
    "previous result covered 3 rooms",
  );
  await expect(page.locator(".job-result-summary")).not.toContainText(
    "0 rooms counted",
  );
  await expect(
    page.getByRole("link", { name: "Review room inputs before updating" }),
  ).toBeVisible();
  await expect(
    page.getByRole("button", { name: "Update the final load" }),
  ).toHaveCount(0);
  await expect(page.locator(".job-results-table")).toContainText("12.2");
  await expect(page.locator(".job-results-table")).toContainText(
    "Not calculated yet",
  );
  await expect(
    page.getByRole("img", { name: /Past breakdown, out of date/ }),
  ).toHaveCount(3);
  await expect(page.locator("#jobApp")).not.toContainText(
    /\bfinding\b|\bskill\b/i,
  );
});

test("Jobs uses the display name, site, and upload date", async ({ page }) => {
  await realContractPreview(page, doneFixture);
  await page.goto("/?preview=1#/jobs");
  const row = page.locator(".job-jobs-table tbody tr").first();
  await expect(row).toContainText("Butcher Buffet at Melrose Park");
  await expect(row).toContainText("TENANCY MZ01,M38, MELROSE CENTRAL");
  await expect(row).not.toContainText("original filename");
  await expect(row).toContainText("12 Oct 2026");
});

test("every preview screen fetches one job plan and displays no internal process terms", async ({
  page,
}) => {
  const forbidden =
    /unassigned level|\bfinding\b|\bskill\b|supported area source/i;
  for (const fixtureSource of [doneFixture, needsAreaFixture]) {
    const fixture = copy(fixtureSource);
    fixture.status.phase1_complete = true;
    fixture.status.phase2_complete = true;
    fixture.status.results_ready = true;
    fixture.status.needs_you = { ...fixture.status.needs_you, phase2: 1 };
    fixture.final_report.included_scope_peak = {
      final_design_total_kw: 0,
      design_total_kw: 0,
      safety_factor: 1.1,
    };
    fixture.rooms.forEach((room) => {
      if (room.phase1_kw == null && room.kind === "comfort" && room.included)
        room.phase1_kw = 0;
      if (room.final_kw == null && room.kind === "comfort" && room.included)
        room.final_kw = 0;
    });
    for (const step of ["drawings", "rooms", "operating", "results"]) {
      await realContractPreview(page, fixture);
      let planRequests = 0;
      await page.route("**/api/job-plan**", async (route) => {
        planRequests++;
        await route.fulfill({ json: fixture });
      });
      await page.goto(`/?preview=1#/job/${fixture.status.id}/${step}`);
      if (
        step === "results" &&
        !fixture.final_report.included_scope_peak.final_design_total_kw
      ) {
        await expect(page.locator(".job-result-summary")).toBeVisible();
      }
      await expect.poll(() => planRequests).toBe(1);
      await expect(page.locator("#jobApp")).not.toContainText(forbidden);
    }
  }
});

test("live activity shows parallel specialists, skill results and retains disclosures during updates", async ({ page }) => {
  await preview(page);
  let stopped = false;
  let broken = false;
  await page.route("**/api/skill-workflow**", route => route.fulfill({ json: {
    status: "running", step_state: "active", subskills: [
      { id: "sheet_identity", label: "Drawing identities", parent_label: "Document mapping", status: "resolved",
        summary: { record_count: 38, citation_count: 38, unresolved_count: 0 } },
      { id: "room_identity_use", label: "Room use", parent_label: "Rooms", status: "running" },
      { id: "address_confirmation", label: "Site address", status: "queued", prerequisites: ["room_identity_use"] },
      { id: "people", label: "People loads", status: "not_in_scope" },
    ],
  } }));
  await page.route("**/api/phase1-supervisor**", route => broken ? route.abort() : route.fulfill({ json: {
    status: stopped ? "done" : "running", step_state: stopped ? "done" : "active",
    active_investigations: [
      { label: "Storefront glass", message: "Check Shop glass on page 26", pages: [26] },
      { label: "Roof exposure", message: "Check Kitchen roof on page 22", pages: [22] },
    ],
    recent_activity: [{ label: "Wall boundaries", status: "applied", cycle: 1 }],
  } }));
  await page.clock.install();
  await page.goto("/?preview=1#/job/job-1/drawings");
  await openReadDetail(page);
  // AI activity sits in "How this was worked out" since the text cuts (2026-12-08); opened, it stays open through updates.
  await page.locator("[data-how-worked-out] > summary").click();
  const activity = page.locator("[data-ai-activity]");
  await expect(activity.getByText("Check Shop glass on page 26")).toBeVisible();
  await expect(activity.getByText("Check Kitchen roof on page 22")).toBeVisible();
  await expect(activity).not.toContainText("People loads");
  await activity.getByText("AI checks: 1 of 3 finished").click();
  await expect(activity).toContainText("38 records returned; 38 citations");
  await expect(activity).toContainText("Waiting for Room use");
  await page.clock.runFor(5000);
  await expect(activity.locator('[data-activity-details="skills"]')).toHaveAttribute("open", "");
  broken = true;
  await page.clock.runFor(5000);
  await expect(activity).toContainText("Showing the last confirmed activity");
  await expect(activity.getByText("Check Shop glass on page 26")).toBeVisible();
  broken = false;
  stopped = true;
  await page.clock.runFor(5000);
  await expect(activity.getByText("Check Shop glass on page 26")).toHaveCount(0);
  await expect(activity.locator('[data-activity-details="skills"]')).toHaveAttribute("open", "");
  await expect(page.locator("[data-how-worked-out]")).toHaveAttribute("open", "");
  await activity.getByText("Latest AI answers").click();
  await expect(activity).toContainText("Answer applied");
  await page.screenshot({ path: "test-results/live-ai-activity.png", fullPage: true });
  await page.setViewportSize({ width: 390, height: 844 });
  await expect(activity).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  await page.screenshot({ path: "test-results/live-ai-activity-mobile.png", fullPage: true });
});


test("room use explains conflicting evidence and can be corrected without renaming the room", async ({ page }) => {
  const room = { ...plan.rooms[0], name: "Dining", use: { taxonomy_id: "kitchen", taxonomy_label: "Kitchen", confidence_band: "high",
    rationale: "Named Dining on the drawing, but it holds the cooking line and dishwasher: used as kitchen.",
    use_assessment: { factors: [{ reason: "Cooking line and dishwasher inside this outline", weight: 13 }] } } };
  await preview(page, { rooms: [room], room_use_options: { kitchen: "Kitchen", dining: "Dining", office: "Office" } });
  const edits = [];
  await page.route("**/api/quick-fix", route => {
    edits.push(route.request().postDataJSON());
    return route.fulfill({ json: { applied: [] } });
  });
  await page.route("**/api/job-calculation**", route => route.fulfill({ json: { status: "done" } }));
  await page.goto(`/?preview=1#/job/job-1/rooms/${room.room_id}`);
  await expect(page.locator(".job-room-title")).toHaveText("Dining");
  await expect(page.locator("[data-room-use-reason]")).toContainText("cooking line and dishwasher");
  await expect(page.locator("[data-room-use]")).toHaveValue("kitchen");
  await page.getByText("Why this use was selected").click();
  await expect(page.getByText("Cooking line and dishwasher inside this outline")).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  await page.screenshot({ path: "test-results/room-use-evidence.png", fullPage: true });
  await page.setViewportSize({ width: 390, height: 844 });
  await expect(page.locator("[data-room-use-reason]")).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  await page.screenshot({ path: "test-results/room-use-evidence-mobile.png", fullPage: true });
  // Kept until Apply changes (19 Dec 2026), then saved through quick fixes, which apply the same use override.
  await page.locator("[data-room-use]").selectOption("office");
  await expect(page.locator(".job-room-use")).toContainText("Office (not applied yet)");
  expect(edits).toEqual([]);
  await page.getByRole("button", { name: "Apply changes" }).click();
  await expect.poll(() => edits.length).toBe(1);
  expect(edits[0].rooms).toEqual([{ room_id: room.room_id, use: "office" }]);
});


test("room occupants show the seating source and fallback rationale", async ({ page }) => {
  const room = { ...plan.rooms[0], occupancy: { value: 140, origin: "direct_project_evidence",
    rationale: "140 seats from the seating schedule on page 19. Printed total takes precedence over 72 counted seats." } };
  await preview(page, { rooms: [room] });
  await page.goto(`/?preview=1#/job/job-1/rooms/${room.room_id}`);
  await expect(page.locator("[data-room-occupancy]")).toContainText("Design occupants (operating loads): 140");
  await expect(page.locator("[data-room-occupancy]")).toContainText("page 19");
  await page.screenshot({ path: "test-results/room-seating.png", fullPage: true });
  await page.setViewportSize({ width: 390, height: 844 });
  await expect(page.locator("[data-room-occupancy]")).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  await page.screenshot({ path: "test-results/room-seating-mobile.png", fullPage: true });
});

// Turramurra (2026-11-18): stage honesty on the Drawings screen.
async function finishedStages(page) {
  await page.route("**/api/page-reading**", (route) =>
    route.fulfill({ json: { status: "done", step_state: "done", pages_read: 38, page_count: 38 } }));
  await page.route("**/api/page-extraction**", (route) =>
    route.fulfill({ json: { status: "done", step_state: "done", findings: [] } }));
  await page.route("**/api/job-calculation**", (route) => route.fulfill({ json: {
    status: "waiting", step_state: "waiting", readiness: { ready: false, reasons: ["Waiting for drawing review."] } } }));
}

test("a model check stopped at its cycle limit is not ticked, groups its gaps and says what changed", async ({ page }) => {
  const errors = [];
  page.on("pageerror", (error) => errors.push(error.message));
  await preview(page, { status: { stage: "drawings" } });
  await finishedStages(page);
  await page.route("**/api/drawing-tasks**", (route) => route.fulfill({ json: { status: "done", step_state: "done", answered: 45 } }));
  await page.route("**/api/skill-workflow**", (route) => route.fulfill({ json: { status: "needs_review", step_state: "done" } }));
  const gap = (room, kind, message, pages) => ({ room, kind, message, pages, attempts: 2 });
  await page.route("**/api/phase1-supervisor**", (route) => route.fulfill({ json: {
    status: "done", step_state: "done", outcome: "partial_draft", stop_reason: "cycle_limit", stopped_at_limit: true,
    cycle: 3, max_cycles: 3, gaps_found: 56, gaps_fixed: 9, gaps_remaining: 5, spend: { cost_usd: 0.0514 },
    area_changes: [{ room: "Store", before_m2: 7.8, after_m2: 5.8 }],
    exceptions: [
      gap("Storage", "roof", "Check what is above Storage; its roof or ceiling exposure is unknown or assumed.", [9, 25]),
      gap("Storage", "roof", "Check what is above Storage; its roof or ceiling exposure is unknown or assumed.", [1, 2]),
      gap("Storage", "unknown_walls", "Check what is on the other side of Storage's unknown walls.", [9, 25]),
      gap("Store", "room_use", "Check how Store is used.", [25]),
      gap("Kitchen", "room_area", "Check Kitchen's outline and area.", [8]),
    ],
  } }));
  await page.goto("/?preview=1#/job/job-1/drawings");
  await openReadDetail(page);
  const stage = page.locator('[data-stage="supervisor"]');
  await expect(stage).toHaveClass(/attention/);
  await expect(stage).not.toHaveClass(/done/);
  await expect(stage.locator(".job-stage-icon")).toHaveText("!");
  await expect(stage).toContainText("stopped at its limit of 3 investigation cycles with 4 gaps still open");
  await expect(stage).not.toContainText("The model checks are finished");
  await expect(stage.locator("[data-next-step]")).toHaveAttribute("href", "#/job/job-1/fix");
  await expect(stage.locator("[data-area-changes]")).toHaveText("Store area updated 7.8 → 5.8 m² by the model check.");
  const details = stage.locator("[data-supervisor-exceptions]");
  await expect(details.locator("summary")).toHaveText("4 gaps left in 3 rooms");
  await expect(details.locator("li")).toHaveCount(3);
  await expect(details.locator("li").first()).toHaveText("Storage: what is above; what its unknown walls face (pages 1, 2, 9, 25)");
  await expect(details.locator("li").first()).toBeHidden();
  await details.locator("summary").click();
  await expect(details.locator("li").first()).toBeVisible();
  await page.setViewportSize({ width: 390, height: 844 });
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
  await page.screenshot({ path: "test-results/supervisor-cycle-limit-mobile.png", fullPage: true });
  expect(errors).toEqual([]);
});

test("traced rooms with a question waiting to be sent need action, and a scale fallback reads plainly", async ({ page }) => {
  await preview(page, { status: { stage: "drawings" } });
  await finishedStages(page);
  await page.route("**/api/drawing-tasks**", (route) => route.fulfill({ json: {
    status: "done", step_state: "done", answered: 45, waiting_tasks: 1,
    recovery: { action: "resume", label: "Check and resume", reason: "1 drawing question added after the last run is waiting to be sent." },
    not_needed_tasks: [{ task: "P0_scale_read", target: "page-9", status: "not_needed", fallback: true,
      label: "Reading the printed scale", reason: "No readable scale on page 9; the scale is found another way." }],
  } }));
  await page.route("**/api/skill-workflow**", (route) => route.fulfill({ json: { status: "needs_review", step_state: "done" } }));
  await page.goto("/?preview=1#/job/job-1/drawings");
  await openReadDetail(page);
  const stage = page.locator('[data-stage="rooms"]');
  await expect(stage).toHaveClass(/attention/);
  await expect(stage.locator(".job-stage-icon")).not.toHaveText("✓");
  await expect(stage.getByRole("button", { name: "Check and resume" })).toBeEnabled();
  await expect(stage.locator("[data-task-not-needed]")).toHaveText("Reading the printed scale: No readable scale on page 9; the scale is found another way.");
  await expect(stage).not.toContainText("Not usable");
  await expect(page.locator(".job-status")).toContainText("waiting to be sent");
});

test("a follow-up drawing question is neutral while the model check is sending it", async ({ page }) => {
  await preview(page, { status: { stage: "phase1" } });
  await finishedStages(page);
  await page.route("**/api/drawing-tasks**", (route) => route.fulfill({ json: {
    status: "done", step_state: "done", waiting_tasks: 1, follow_up_sender: "model check",
  } }));
  await page.route("**/api/phase1-supervisor**", (route) => route.fulfill({ json: {
    status: "running", step_state: "active", step_label: "Checking the empty-room model",
  } }));
  await page.goto("/?preview=1#/job/job-1/drawings");
  const stage = page.locator('[data-stage="rooms"]');
  await expect(stage).not.toHaveClass(/attention/);
  await expect(stage).toContainText("1 follow-up drawing question will be sent by the model check.");
  await expect(stage).not.toContainText("Needs your action");
});

test("out-of-date skill answers count as finished, with the earlier answers kept", async ({ page }) => {
  await preview(page, { status: { stage: "drawings" } });
  await finishedStages(page);
  await page.route("**/api/drawing-tasks**", (route) => route.fulfill({ json: { status: "done", step_state: "done", answered: 45 } }));
  const skill = (id) => ({ id, label: id, parent_label: "Drawing set", status: "stale", summary: {} });
  await page.route("**/api/skill-workflow**", (route) => route.fulfill({ json: {
    status: "stale", step_state: "waiting", recovery: { action: "resume", label: "Try again" },
    subskills: ["sheet_identity", "revision_scope", "page_relationships", "site_clue_extraction", "address_confirmation", "room_identity_use"].map(skill),
  } }));
  await page.goto("/?preview=1#/job/job-1/drawings");
  await expect(page.locator("[data-ai-activity]")).toContainText("AI checks: 6 of 6 finished · earlier answers kept, out of date");
});

test("rooms counted on the result are the rooms the final load includes, as in the report", async ({ page }) => {
  // Mosman, 2026-11-29: the screen said 24 rooms counted while the report (and its load) had 22 rooms.
  const fixture = copy(doneFixture);
  fixture.status.phase1_complete = true;
  fixture.status.results_ready = true;
  fixture.status.result_stale = false;
  fixture.final_report.included_scope_peak = { final_design_total_kw: 16, design_total_kw: 16, display_hour: 15 };
  fixture.final_report.room_peaks = [
    { name: "Bar", design_total_kw: 3.8 },
    { name: "Kitchen", design_total_kw: 12.2 },
  ];
  fixture.rooms.forEach((room) => {
    if (room.name === "Bar") room.final_kw = 3.8;
    if (room.name === "Kitchen") room.final_kw = 12.2;
    if (room.name === "Shop") room.final_kw = null; // cooled, but no load yet
  });
  await realContractPreview(page, fixture);
  await page.goto(`/?preview=1#/job/${fixture.status.id}/results`);
  await expect(page.locator("[data-rooms-counted]")).toHaveText("2 rooms counted");
});

test("rooms that aren't cooled are greyed and labelled on the plan", async ({ page }) => {
  const fixture = copy(doneFixture);
  const shop = fixture.rooms.find((room) => room.name === "Shop");
  shop.kind = "not_cooled";
  shop.included = false;
  fixture.outlines.find((outline) => outline.room_id === shop.room_id).kind = "not_cooled";
  await realContractPreview(page, fixture);
  await page.goto(`/?preview=1#/job/${fixture.status.id}/drawings`);
  await expect(page.locator(".job-plan polygon.not-cooled").first()).toBeVisible();
  await expect(page.locator(`.job-plan polygon.not-cooled[data-room-id="${shop.room_id}"]`)).toHaveCount(1);
  await expect(page.locator(".job-plan polygon.not-cooled")).toHaveCount(1);
  await expect(page.locator(".job-legend").first()).toContainText("Not cooled");
});

test("the weather dropdown names the AI's pick, its distance from the site and why", async ({ page }) => {
  await preview(page);
  const status = { ...plan.status, id: project.id, name: project.name, stage: "drawings",
    weather_locations: ["Melbourne", "Sydney"], weather_location: "", weather_ai_pick: "Sydney",
    weather_ai_distance_km: 18, weather_ai_far: false };
  await page.route("**/api/job-status**", (route) => route.fulfill({ json: status }));
  await page.goto("/?preview=1#/job/job-1/details");
  const choice = page.locator('select[name="weather_location"] option[value=""]');
  await expect(choice).toHaveText("Use the AI selection: Sydney (18 km from the site)");
  await expect(page.getByText("Why the AI picked Sydney: Melrose Park site text")).toBeVisible();
  await expect(page.getByText("more than 50 km from the site")).toHaveCount(0);

  status.weather_ai_distance_km = 120;
  status.weather_ai_far = true;
  await page.reload();
  await expect(choice).toHaveText("Use the AI selection: Sydney (120 km from the site)");
  await expect(page.getByText("Sydney is more than 50 km from the site; check it suits the site's climate.")).toBeVisible();

  Object.assign(status, { weather_ai_pick: "", weather_ai_why: "", weather_ai_distance_km: null, weather_ai_far: false });
  await page.reload();
  await expect(choice).toHaveText("Use the AI selection (not picked yet)");
});

test("typed wall lengths and window sizes are kept and sent with Apply changes, only where they differ", async ({ page }) => {
  // Step 3 (19 Dec 2026): a typed length changes that wall only; a window's size is sent whole; a typed value set
  // back to the drawn one is sent as null (back to the drawing).
  await preview(page, { status: { envelope: { shop: {
    traces: [{ trace_id: "trace-shop" }],
    edges: [
      { trace_id: "trace-shop", page: 1, index: 0, boundary: "external", length_m: 4 },
      { trace_id: "trace-shop", page: 1, index: 1, boundary: "internal", length_m: 3, typed_length_m: 3.5 },
    ],
    openings: [{ opening_id: "w1", mark: "W01", edge_index: 0, width_m: 1.2, sill_height_m: 0.9, head_height_m: 2.1 }],
    roof: "unknown",
  } } } });
  let saved, calculationCount = 0;
  await page.route("**/api/job-summary?**", (route) => route.fulfill({ json: { answer: { state: "current", total_kw: 4.2 }, todos: [], counts: { by_step: {} } } }));
  await page.route("**/api/quick-fix", async (route) => {
    saved = route.request().postDataJSON();
    await route.fulfill({ json: { applied: [] } });
  });
  await page.route("**/api/job-calculation", async (route) => {
    if (route.request().method() === "POST") calculationCount++;
    await route.fulfill({ json: { status: "done", step_state: "done", phase: "phase1_base_room" } });
  });
  await page.goto("/?preview=1#/job/job-1/rooms/shop");
  await page.getByRole("button", { name: "Change a wall or the roof" }).click();
  await expect(page.getByLabel(/Wall 2 length/)).toHaveValue("3.5");
  await page.getByLabel(/Wall 1 length/).fill("5");
  await page.getByLabel(/Wall 2 length/).fill("3");
  await page.getByLabel("Height in metres").fill("1.5");
  await page.getByRole("button", { name: "Change the sizes" }).click();
  await expect(page.locator("[data-envelope-kept]")).toBeVisible();
  expect(saved).toBeUndefined();
  // Reopened, the form shows the kept sizes.
  await page.getByRole("button", { name: "Change a wall or the roof" }).click();
  await expect(page.getByLabel(/Wall 1 length/)).toHaveValue("5");
  await expect(page.getByLabel(/Wall 2 length/)).toHaveValue("3");
  await page.getByRole("button", { name: "Apply changes" }).click();
  await expect.poll(() => saved?.wall_lengths).toEqual([
    { trace_id: "trace-shop", edge_index: 0, length_m: 5 },
    { trace_id: "trace-shop", edge_index: 1, length_m: null },
  ]);
  expect(saved.window_sizes).toEqual([{ opening_key: "w1", width_m: 1.2, height_m: 1.5 }]);
  expect(saved.reviewer).toBe("Job workspace");
  await expect.poll(() => calculationCount).toBe(1);
});
