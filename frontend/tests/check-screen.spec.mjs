import { expect, test } from "@playwright/test";

// The check screen between upload and reading. Every stub below mirrors a real server reply; the comment beside each
// names the behaviour it copies.
const projectId = "check-job";
const KINDS = [
  // [label, purpose, read by default]: the labels and purposes backend/job_start_service._label gives these pages.
  ["Cover page", "not needed", false],
  ["Site plan", "north and site", true],
  ["Ground floor plan", "rooms and windows", true],
  ["First floor plan", "rooms and windows", true],
  ["Roof plan", "roof", true],
  ["Elevations", "heights", true],
  ["Elevations", "heights", true],
  ["Section", "ceilings", true],
  ["Window & door schedule", "glass sizes", true],
];
const pages = KINDS.map(([label, purpose, read], index) => ({
  page: index + 1, title: label.toUpperCase(), label, purpose, read,
  // "" mirrors a page without a packet thumbnail (and every page for a viewer): job_start_service.check.
  thumbnail: "",
}));
// GET /api/job-check once the free local read finished: job_start_service.check, state "ready".
const ready = { state: "ready", error: "", page_count: pages.length, pages, address_found: "" };
// GET /api/job-check while new_job_service is still reading the PDF: state "reading", no pages yet.
const reading = { state: "reading", error: "", page_count: 9, pages: [], address_found: "" };

function listItem(startStatus) {
  // GET /api/projects: web_app's jobs list item, with start_status copied from the project ("awaiting_start" after an
  // upload, "started" after Start, missing for a job uploaded before the check screen existed).
  const item = { id: projectId, name: "sample_house.pdf", display_name: "sample_house", stage: "drawings",
                 drawings_confirmed: false, phase1_complete: false, phase2_complete: false, results_ready: false,
                 result_stale: false, needs_you: {} };
  return startStatus ? { ...item, start_status: startStatus } : item;
}

async function mock(page, { checks = [ready], start = null, startStatus = "awaiting_start" } = {}) {
  const state = { startStatus, posts: [], retries: [], checkCalls: 0 };
  await page.route("**/api/projects", (route) => route.fulfill({ json: [listItem(state.startStatus)] }));
  await page.route("**/api/job-check?**", (route) => {
    const reply = checks[Math.min(state.checkCalls, checks.length - 1)];
    state.checkCalls += 1;
    return route.fulfill({ json: reply });
  });
  await page.route("**/api/job-start", async (route) => {
    const body = route.request().postDataJSON();
    state.posts.push(body);
    if (start) return start(route, body, state);
    // POST /api/job-start: job_start_service.start saves start_status "started" and returns check() of the started
    // job (state "started").
    state.startStatus = "started";
    return route.fulfill({ json: { ...ready, state: "started" } });
  });
  await page.route("**/api/new-job", (route) => {
    // POST /api/new-job {action: "retry"}: new_job_service starts the free local read again.
    state.retries.push(route.request().postDataJSON());
    return route.fulfill({ json: { awaiting_start: true, state: "running" } });
  });
  // The frame's summary strip: an empty job_summary_service reply.
  await page.route("**/api/job-summary?**", (route) => route.fulfill({ json: { answer: {}, todos: [], counts: { by_step: {} } } }));
  // The Read page after Start: job_plan_service.get for a job with nothing traced yet.
  await page.route("**/api/job-plan?**", (route) => route.fulfill({ json: { project_id: projectId,
    status: { id: projectId, name: "sample_house", stage: "drawings", start_status: state.startStatus || undefined },
    rooms: [], outlines: [], pages: [], final_report: {}, phase1_report: {} } }));
  return state;
}

const card = (page, number) => page.locator(`[data-check-page="${number}"]`);
const startButton = (page) => page.getByRole("button", { name: "Start reading" });

test("shows every page with its label and skips the cover", async ({ page }) => {
  await mock(page);
  await page.goto(`/?preview=1#/job/${projectId}/check`);
  await expect(page.getByRole("heading", { name: "Check the drawings before Archie starts" })).toBeVisible();
  await expect(page.locator(".job-check-lede")).toHaveText("9 pages found. Nothing has been sent to the AI yet.");
  await expect(page.locator("[data-check-page]")).toHaveCount(9);
  await expect(card(page, 1)).toHaveClass(/skipped/);
  await expect(card(page, 1)).toContainText("Cover page");
  await expect(card(page, 1)).toContainText("Page 1 · Skipped");
  await expect(card(page, 3)).toContainText("Ground floor plan");
  await expect(card(page, 3)).toContainText("Page 3 · Rooms and windows");
  await expect(page.locator("[data-check-count]")).toHaveText("8 of 9 · click a page to skip it");
  // The step strip starts with Check for a job that went through it.
  await expect(page.locator(".job-steps .job-step").first()).toContainText("Check");
  await expect(page.locator('.job-step[aria-current="step"]')).toContainText("Check");
  // Nothing is calculated before Start: no "Not calculated" summary strip above the pages.
  await expect(page.locator("[data-job-summary]")).toBeHidden();
});

test("clicking a page skips it and updates the count", async ({ page }) => {
  const state = await mock(page);
  await page.goto(`/?preview=1#/job/${projectId}/check`);
  await card(page, 6).click();
  await expect(card(page, 6)).toHaveClass(/skipped/);
  await expect(card(page, 6)).toContainText("Page 6 · Skipped");
  await expect(page.locator("[data-check-count]")).toContainText("7 of 9");
  await startButton(page).click();
  await expect.poll(() => state.posts.length).toBe(1);
  expect(state.posts[0]).toEqual({ project_id: projectId, pages: [2, 3, 4, 5, 7, 8, 9], site_address: null });
});

test("typed address is sent; default sends none", async ({ page }) => {
  const state = await mock(page, { start: (route) => route.fulfill({ status: 400, json: { error: "Archie is still reading the PDF. Try again in a few seconds." } }) });
  await page.goto(`/?preview=1#/job/${projectId}/check`);
  await expect(page.getByLabel("Let Archie find it on the drawings")).toBeChecked();
  await expect(page.locator("[data-check-address]")).toBeHidden();
  await startButton(page).click();
  await expect.poll(() => state.posts.length).toBe(1);
  expect(state.posts[0].site_address).toBeNull();
  await page.getByLabel("Type it in").check();
  const input = page.locator("[data-check-address]");
  await expect(input).toBeVisible();
  await expect(input).toHaveAttribute("placeholder", "e.g. 12 Smith St, Pennant Hills NSW");
  await input.fill("12 Smith St");
  await startButton(page).click();
  await expect.poll(() => state.posts.length).toBe(2);
  expect(state.posts[1].site_address).toBe("12 Smith St");
});

test("start shows the error when no floor plan is left", async ({ page }) => {
  // job_start_service._chosen_pages refuses a choice with no floor plan: 400 with this message.
  await mock(page, { start: (route) => route.fulfill({ status: 400, json: { error: "Choose at least one floor plan to read." } }) });
  await page.goto(`/?preview=1#/job/${projectId}/check`);
  await card(page, 3).click();
  await card(page, 4).click();
  await startButton(page).click();
  await expect(page.locator("[data-check-error]")).toHaveText("Choose at least one floor plan to read.");
  await expect(startButton(page)).toBeEnabled();
  await expect(page).toHaveURL(new RegExp(`#/job/${projectId}/check$`));
});

test("double click sends one start", async ({ page }) => {
  const state = await mock(page, { start: async (route, body, current) => {
    await new Promise((resolve) => setTimeout(resolve, 300));
    current.startStatus = "started";
    return route.fulfill({ json: { ...ready, state: "started" } });
  } });
  await page.goto(`/?preview=1#/job/${projectId}/check`);
  await startButton(page).dblclick();
  await expect(page).toHaveURL(new RegExp(`#/job/${projectId}/drawings$`));
  expect(state.posts.length).toBe(1);
});

test("while the PDF is still being read the screen waits", async ({ page }) => {
  await mock(page, { checks: [reading, ready] });
  await page.goto(`/?preview=1#/job/${projectId}/check`);
  await expect(page.locator("[data-check-reading]")).toHaveText("Reading the PDF…");
  await expect(startButton(page)).toHaveCount(0);
  await expect(page.locator("[data-check-page]")).toHaveCount(9, { timeout: 8000 });
  await expect(page.locator("[data-check-reading]")).toHaveCount(0);
  await expect(startButton(page)).toBeVisible();
});

test("a stopped read offers to read the PDF again", async ({ page }) => {
  // job_start_service.check after the local read failed (or never started after a restart).
  const failed = { state: "failed", error: "Reading the PDF stopped.", page_count: 9, pages: [], address_found: "" };
  const state = await mock(page, { checks: [failed, reading, ready] });
  await page.goto(`/?preview=1#/job/${projectId}/check`);
  await expect(page.locator("[data-check-error]")).toHaveText("Reading the PDF stopped.");
  await expect(startButton(page)).toHaveCount(0);
  await page.getByRole("button", { name: "Read the PDF again" }).click();
  await expect.poll(() => state.retries).toEqual([{ project_id: projectId, action: "retry" }]);
  await expect(page.locator("[data-check-page]")).toHaveCount(9, { timeout: 8000 });
});

test("after start goes to the Read page", async ({ page }) => {
  await mock(page);
  await page.goto(`/?preview=1#/job/${projectId}/check`);
  await startButton(page).click();
  await expect(page).toHaveURL(new RegExp(`#/job/${projectId}/drawings$`));
});

test("old job never shows the check screen", async ({ page }) => {
  await mock(page, { startStatus: null });
  await page.goto(`/?preview=1#/job/${projectId}/check`);
  await expect(page).toHaveURL(new RegExp(`#/job/${projectId}/drawings$`));
  await expect(page.locator(".job-steps .job-step")).toHaveCount(3);
  await expect(page.locator(".job-steps")).not.toContainText("Check");
});

test("a job waiting for Start opened at another step goes to the check screen", async ({ page }) => {
  await mock(page);
  await page.goto(`/?preview=1#/job/${projectId}/rooms`);
  await expect(page).toHaveURL(new RegExp(`#/job/${projectId}/check$`));
  await expect(page.locator("[data-check-page]")).toHaveCount(9);
});

test("many pages Archie won't read fold under Other pages", async ({ page }) => {
  const many = [...pages, ...[10, 11, 12, 13].map((number) => ({ page: number, title: "", label: `Page ${number}`, purpose: "not needed", read: false, thumbnail: "" }))];
  await mock(page, { checks: [{ ...ready, page_count: many.length, pages: many }] });
  await page.goto(`/?preview=1#/job/${projectId}/check`);
  const other = page.locator("details[data-check-other]");
  await expect(other.locator("summary")).toHaveText("Other pages (5)");
  await expect(other).not.toHaveAttribute("open", "");
  await expect(other.locator("[data-check-page]")).toHaveCount(5);
  await expect(page.locator("[data-check-count]")).toContainText("8 of 13");
  await other.locator("summary").click();
  await card(page, 12).click();
  await expect(card(page, 12)).not.toHaveClass(/skipped/);
  await expect(page.locator("[data-check-count]")).toContainText("9 of 13");
});

test("server text is escaped", async ({ page }) => {
  const odd = pages.map((row) => row.page === 3 ? { ...row, label: "<b>Ground</b> plan", thumbnail: "/api/page-thumbnail?project_id=check-job&page=3" } : row);
  await page.route("**/api/page-thumbnail?**", (route) => route.fulfill({ status: 404, body: "" }));
  await mock(page, { checks: [{ ...ready, pages: odd }] });
  await page.goto(`/?preview=1#/job/${projectId}/check`);
  await expect(card(page, 3)).toContainText("<b>Ground</b> plan");
  await expect(card(page, 3).locator("img")).toHaveAttribute("src", "/api/page-thumbnail?project_id=check-job&page=3");
});

test("a job the jobs list doesn't show yet is checked with the server, and a started one goes to Read", async ({ page }) => {
  // job_start_service.check for a job without start_status (or already started) answers state "started".
  await mock(page, { checks: [{ ...ready, state: "started" }], startStatus: null });
  await page.route("**/api/projects", (route) => route.fulfill({ json: [] }));
  await page.goto(`/?preview=1#/job/${projectId}/check`);
  await expect(page).toHaveURL(new RegExp(`#/job/${projectId}/drawings$`));
});

test("forty pages with six read show six cards and a closed Other pages (34)", async ({ page }) => {
  const forty = Array.from({ length: 40 }, (_, index) => ({ page: index + 1, title: index < 6 ? `PLAN ${index + 1}` : "", label: index < 6 ? `Floor plan ${index + 1}` : `Page ${index + 1}`,
    purpose: index < 6 ? "rooms and windows" : "not needed", read: index < 6, thumbnail: "" }));
  await mock(page, { checks: [{ ...ready, page_count: 40, pages: forty }] });
  await page.goto(`/?preview=1#/job/${projectId}/check`);
  await expect(page.locator("[data-check-page]:visible")).toHaveCount(6);
  const other = page.locator("details[data-check-other]");
  await expect(other.locator("summary")).toHaveText("Other pages (34)");
  await expect(other).not.toHaveAttribute("open", "");
  await expect(page.locator("[data-check-count]")).toContainText("6 of 40");
});

test("a page with no title and type other gets a plain Page N label", async ({ page }) => {
  const scan = pages.map((row) => row.page === 7 ? { ...row, title: "", label: "Page 7", purpose: "not needed", read: false } : row);
  await mock(page, { checks: [{ ...ready, pages: scan }] });
  await page.goto(`/?preview=1#/job/${projectId}/check`);
  await expect(card(page, 7)).toContainText("Page 7");
  await expect(card(page, 7)).not.toContainText("undefined");
});

test("Start from a second tab after the first started goes to Read with no error", async ({ page }) => {
  // job_start_service.start on a job already started returns state "started" at once and starts nothing.
  const state = await mock(page, { start: (route, body, current) => {
    current.startStatus = "started";
    return route.fulfill({ json: { ...ready, state: "started" } });
  } });
  await page.goto(`/?preview=1#/job/${projectId}/check`);
  await startButton(page).click();
  await expect(page).toHaveURL(new RegExp(`#/job/${projectId}/drawings$`));
  await expect(page.locator("[data-check-error]")).toHaveCount(0);
  expect(state.posts.length).toBe(1);
});

test("a stopped read with no reason doesn't repeat the button's words", async ({ page }) => {
  await mock(page, { checks: [{ state: "failed", error: "", page_count: 9, pages: [], address_found: "" }] });
  await page.goto(`/?preview=1#/job/${projectId}/check`);
  await expect(page.locator("[data-check-error]")).toHaveText("Reading the PDF stopped.");
  await expect(page.getByRole("button", { name: "Read the PDF again" })).toBeVisible();
});

test("Type it in with too short an address asks for it and sends nothing", async ({ page }) => {
  const state = await mock(page);
  await page.goto(`/?preview=1#/job/${projectId}/check`);
  await page.getByLabel("Type it in").check();
  await startButton(page).click();
  await expect(page.locator("[data-check-error]")).toHaveText("Type the site address, or let Archie find it.");
  await page.locator("[data-check-address]").fill("12 ");
  await startButton(page).click();
  await expect(page.locator("[data-check-error]")).toHaveText("Type the site address, or let Archie find it.");
  await expect(startButton(page)).toBeEnabled();
  expect(state.posts.length).toBe(0);
  // Five characters is the server's minimum.
  await page.locator("[data-check-address]").fill("1 A St");
  await startButton(page).click();
  await expect.poll(() => state.posts.length).toBe(1);
  expect(state.posts[0].site_address).toBe("1 A St");
});

test("polling stops after three failures and offers the way back", async ({ page }) => {
  // GET /api/job-check for a job that was deleted meanwhile: web_app answers 400 "Project was not found."
  const state = await mock(page, { checks: [reading] });
  await page.goto(`/?preview=1#/job/${projectId}/check`);
  await expect(page.locator("[data-check-reading]")).toBeVisible();
  await page.unroute("**/api/job-check?**");
  await page.route("**/api/job-check?**", (route) => {
    state.checkCalls += 1;
    return route.fulfill({ status: 400, json: { error: "Project was not found." } });
  });
  const before = state.checkCalls;
  await expect(page.locator("[data-check-error]")).toHaveText("Project was not found.", { timeout: 10000 });
  await expect(page.getByRole("link", { name: "Back to Jobs" })).toHaveAttribute("href", "#/jobs");
  const calls = state.checkCalls;
  expect(calls - before).toBe(3);
  await page.waitForTimeout(2500);
  expect(state.checkCalls).toBe(calls);
});

test("a trailing slash on the check route still polls and follows Start", async ({ page }) => {
  await mock(page, { checks: [reading, ready] });
  await page.goto(`/?preview=1#/job/${projectId}/check/`);
  await expect(page.locator("[data-check-page]")).toHaveCount(9, { timeout: 8000 });
  await startButton(page).click();
  await expect(page).toHaveURL(new RegExp(`#/job/${projectId}/drawings$`));
});

test("the time hint uses this computer's usual read time", async ({ page }) => {
  // web_app.api_job_check adds usual_minutes (read_timeline.usual_minutes: median of the last 5 finished reads).
  await mock(page, { checks: [{ ...ready, usual_minutes: 9 }] });
  await page.goto(`/?preview=1#/job/${projectId}/check`);
  await expect(page.locator(".job-check-hint")).toHaveText("Usually about 9 minutes. You can close this page; Archie keeps going.");
});
