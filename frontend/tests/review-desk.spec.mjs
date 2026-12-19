import { expect, test } from "@playwright/test";
import { mockDesk, openDesk, summary, plan, areaTodo, updateTodo, projectId } from "./review-desk-fixtures.mjs";

test("two-page desk marks questions, selects their room, and opens the room card", async ({ page }) => {
  await mockDesk(page);
  await openDesk(page);
  await expect(page.locator("[data-desk-plan] .job-plan")).toBeVisible();
  await expect(page.locator("[data-desk-pane]")).toBeVisible();
  await expect(page.getByRole("tab", { name: "Ground", exact: true })).toHaveAttribute("aria-selected", "true");
  await expect(page.locator("[data-plan-source]")).toHaveText("From DA-101 Ground floor plan. Scale 1:100.");
  const bed = page.locator('polygon[data-room-id="bed"]');
  await expect(bed).toHaveClass(/ask/);
  await page.locator("article[data-todo] h2").click();
  await expect(bed).toHaveClass(/selected/);
  await expect(page.locator("article[data-todo]")).toBeVisible();
  await bed.click();
  await expect(page).toHaveURL(new RegExp(`/rooms/bed$`));
  await expect(page.getByRole("link", { name: "Back to questions" })).toBeVisible();
  await expect(page.locator("[data-room-name]")).toHaveValue("Bedroom");
  await expect(page.getByRole("heading", { name: "What the load is worked out from" })).toBeVisible();
});
test("All rooms includes untraced rooms on every floor and unknown values", async ({ page }) => {
  await mockDesk(page);
  await openDesk(page);
  await page.getByRole("tab", { name: "All rooms", exact: true }).click();
  await expect(page.getByRole("button", { name: "Untraced room", exact: true })).toBeVisible();
  await expect(page.locator(".job-room-select", { hasText: "Bedroom" })).toBeVisible();
  await expect(page.locator("tr").filter({ hasText: "Untraced room" })).toContainText("unknown");
  await page.getByRole("button", { name: "Untraced room", exact: true }).click();
  await expect(page.locator("[data-room-name]")).toHaveValue("Untraced room");
});
test("at 390px the pane follows the plan and the save bar covers no content", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await mockDesk(page, { data: summary({ todos: [areaTodo, updateTodo] }) });
  await openDesk(page);
  const left = await page.locator("[data-desk-plan]").boundingBox();
  const right = await page.locator("[data-desk-pane]").boundingBox();
  expect(right.y).toBeGreaterThanOrEqual(left.y + left.height);
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
  await page.locator("[data-desk-pane]").scrollIntoViewIfNeeded();
  await page.evaluate(() => window.scrollTo(0, document.documentElement.scrollHeight));
  const last = await page.locator("[data-desk-pane] details").last().boundingBox();
  const bar = await page.locator("[data-save-bar]").boundingBox();
  expect(last.y + last.height).toBeLessThanOrEqual(bar.y);
});
test("placed windows use the middle third of a wall and missing tagged windows use red dashed ticks", async ({ page }) => {
  await mockDesk(page);
  await openDesk(page);
  const placed = page.locator('.job-window.placed[data-window-mark="W01"]');
  await expect(placed).toContainText("W01");
  await expect(placed.locator("line")).toHaveAttribute("x1", "130");
  await expect(placed.locator("line")).toHaveAttribute("x2", "230");
  const missing = page.locator('.job-window.missing[data-window-mark="W02"]');
  await expect(missing).toContainText("W02");
  await expect(missing.locator("line")).toHaveCSS("stroke", "rgb(180, 35, 24)");
  await expect(missing.locator("line")).toHaveCSS("stroke-dasharray", /[1-9]/);
  await expect(page.locator('[data-window-mark="W03"]')).toHaveCount(0);
});
test("a failed answer keeps its inputs and does not start a calculation", async ({ page }) => {
  const posts = await mockDesk(page, { data: summary({ todos: [areaTodo, updateTodo] }) });
  await page.route("**/api/quick-fix", route => route.fulfill({ status: 400, json: { error: "Could not save the room." } }));
  await openDesk(page);
  await page.locator('[data-input="area"]').fill("12.5");
  await page.getByRole("button", { name: "Save area", exact: true }).click();
  // Answers are kept until Apply changes (19 Dec 2026): the refusal comes back when they are applied.
  await page.getByRole("button", { name: "Apply changes" }).click();
  await expect(page.locator("[data-apply-note]")).toHaveText("Could not save the room.");
  await expect(page.locator('[data-input="area"]')).toHaveValue("12.5");
  await expect(page.locator("[data-save-bar]")).toBeVisible();
  expect(posts).toEqual([]);
});
test("update and repeated uncounted rooms are folded away from the questions", async ({ page }) => {
  await mockDesk(page, { data: summary({ todos: [updateTodo, ...["bed", "study"].map(id => ({ ...areaTodo, id, kind: "room_not_counted", room: { room_id: id } }))] }) });
  await openDesk(page);
  await expect(page.locator("[data-desk-pane] article")).toHaveCount(0);
  await expect(page.locator("[data-desk-pane]")).toContainText("2 rooms are counted once the load is updated.");
});
test("one-page and no-outline jobs keep all rooms reachable without a floor toggle", async ({ page }) => {
  await mockDesk(page, { currentPlan: { ...plan, pages: [], outlines: [] } });
  await openDesk(page);
  await expect(page.locator("[data-desk-plan]")).toContainText("No room outlines are available yet.");
  await expect(page.locator('[role="tablist"][aria-label="Floor"]')).toHaveCount(0);
  await page.getByRole("tab", { name: "All rooms", exact: true }).click();
  await expect(page.getByRole("button", { name: "Untraced room", exact: true })).toBeVisible();
});

test("room-card edits are kept and applied together, with one load update", async ({ page }) => {
  // Before 19 Dec 2026 each edit saved and updated the load on its own (one update per edit). The user asked for the
  // Rooms step's changes to be kept and applied in one go, like the answers to questions.
  const calculations = await mockDesk(page);
  const edits = [];
  for (const endpoint of ["quick-fix", "room-area-override", "room-height-override", "room-use-resolution"]) {
    await page.route(`**/api/${endpoint}`, route => {
      edits.push({ endpoint, body: route.request().postDataJSON() });
      return route.fulfill({ json: { applied: [] } });
    });
  }
  await openDesk(page, "rooms/bed");
  await page.locator("[data-room-name]").fill("Rumpus");
  await page.getByRole("button", { name: "Change name", exact: true }).click();
  await expect(page.locator("[data-room-name-message]")).toHaveText("Changed, not applied yet.");
  await page.getByRole("button", { name: "Correct the area", exact: true }).click();
  await page.getByLabel("Correct the area of Bedroom").fill("20.5");
  await page.getByRole("button", { name: "Change area", exact: true }).click();
  await expect(page.locator("#correct-area")).toHaveCount(0);
  await expect(page.locator(".job-key-facts")).toContainText("20.5 m² (not applied yet)");
  await page.getByRole("button", { name: "Change", exact: true }).click();
  await page.getByLabel("Ceiling height in metres").fill("3.2");
  await page.getByRole("button", { name: "Change the height", exact: true }).click();
  await expect(page.locator(".job-key-facts")).toContainText("3.20 m (not applied yet)");
  await expect(page.locator("[data-apply-count]")).toHaveText("3 changes not applied");
  expect(edits).toEqual([]);
  const before = calculations.length;
  await page.getByRole("button", { name: "Apply changes" }).click();
  await expect.poll(() => edits.length).toBe(1);
  expect(edits[0]).toEqual({ endpoint: "quick-fix", body: { project_id: projectId, reviewer: "Job workspace",
    rooms: [{ room_id: "bed", name: "Rumpus", area_m2: 20.5, ceiling_height_mm: 3200 }] } });
  await expect.poll(() => calculations.length).toBe(before + 1);
});
test("the plan appears while the summary is still loading, then receives its amber rooms", async ({ page }) => {
  await mockDesk(page);
  let release;
  const pending = new Promise(resolve => { release = resolve; });
  await page.route("**/api/job-summary?**", async route => { await pending; await route.fulfill({ json: summary() }); });
  await page.goto(`/?preview=1#/job/${projectId}/rooms`);
  await expect(page.locator("[data-desk-plan] .job-plan")).toBeVisible();
  await expect(page.locator("[data-desk-pane]")).toContainText("Loading the questions");
  release();
  await expect(page.locator('polygon[data-room-id="bed"]')).toHaveClass(/ask/);
  await expect(page.locator("article[data-todo]")).toHaveCount(1);
});
test("floor tabs change the drawing and the routed room opens its own floor", async ({ page }) => {
  await mockDesk(page);
  await openDesk(page, "rooms/study");
  await expect(page.getByRole("tab", { name: "First", exact: true })).toHaveAttribute("aria-selected", "true");
  await expect(page.locator('[data-desk-plan] [data-room-id="study"]')).toBeVisible();
  await page.getByRole("tab", { name: "Ground", exact: true }).click();
  await expect(page.getByRole("tab", { name: "Ground", exact: true })).toHaveAttribute("aria-selected", "true");
  await expect(page.locator('[data-desk-plan] [data-room-id="bed"]')).toBeVisible();
  await expect(page.locator("[data-room-name]")).toHaveValue("Study");
});
test("one outlined page has no floor toggle and not-cooled rooms remain reachable in All rooms", async ({ page }) => {
  await mockDesk(page, { currentPlan: { ...plan, pages: [plan.pages[0]], outlines: [plan.outlines[0]], rooms: [...plan.rooms, { ...plan.rooms[0], room_id: "bath", name: "Bathroom", display_name: "Bathroom", included: false, state: "not_cooled" }] } });
  await openDesk(page);
  await expect(page.locator('[role="tablist"][aria-label="Floor"]')).toHaveCount(0);
  await page.getByRole("tab", { name: "All rooms", exact: true }).click();
  const hiddenRooms = page.locator(".job-not-cooled");
  await expect(hiddenRooms.getByRole("button", { name: "Bathroom", exact: true })).toBeHidden();
  await hiddenRooms.locator("summary").click();
  await hiddenRooms.getByRole("button", { name: "Bathroom", exact: true }).click();
  await expect(page.locator("[data-room-name]")).toHaveValue("Bathroom");
});

test("a clean People filter still reaches people and equipment", async ({ page }) => {
  await mockDesk(page, { data: summary({ todos: [], counts: { total: 0, by_step: {} } }) });
  await openDesk(page);
  await page.locator('[data-filter="people"]').click();
  await page.getByRole("link", { name: "Review people and equipment", exact: true }).click();
  await expect(page).toHaveURL(new RegExp(`/job/${projectId}/operating$`));
});
test("a room question's Check the room action opens that room card", async ({ page }) => {
  await mockDesk(page, { data: summary({ todos: [{ ...areaTodo, actions: [{ type: "link", step: "rooms", label: "Check the room" }] }] }) });
  await openDesk(page);
  await page.getByRole("link", { name: "Check the room", exact: true }).click();
  await expect(page).toHaveURL(new RegExp(`/rooms/bed$`));
  await expect(page.locator("[data-room-name]")).toHaveValue("Bedroom");
});
test("a fresh summary keeps a cached question's dirty answer and save error", async ({ page }) => {
  await mockDesk(page);
  await page.route("**/api/quick-fix", route => route.fulfill({ status: 400, json: { error: "Could not save the room." } }));
  await openDesk(page);
  const previousPane = await page.locator("[data-desk-pane]").elementHandle();
  // Re-enter the same job so the summary is initially rendered from its last successful load.
  let release;
  const pending = new Promise(resolve => { release = resolve; });
  const fresh = summary();
  fresh.coverage[3].text = "Fresh site evidence";
  await page.route("**/api/job-summary?**", async route => { await pending; await route.fulfill({ json: fresh }); });
  await page.evaluate(() => window.dispatchEvent(new HashChangeEvent("hashchange")));
  await expect.poll(() => previousPane.evaluate(pane => pane.isConnected)).toBe(false);
  await expect(page.locator("[data-desk-pane] [data-todo]")).toHaveCount(1);
  await page.locator('[data-input="area"]').fill("12.5");
  await page.getByRole("button", { name: "Save area", exact: true }).click();
  // Answers are kept until Apply changes (19 Dec 2026): the kept answer survives the fresh summary, and so does the
  // refusal once it is applied.
  await expect(page.locator("article [data-todo-message]")).toHaveText("Changed, not applied yet.");
  release();
  await expect(page.locator('[data-filter="site"]')).toContainText("Fresh site evidence");
  await expect(page.locator('[data-input="area"]')).toHaveValue("12.5");
  await expect(page.locator("article [data-todo-message]")).toHaveText("Changed, not applied yet.");
  await page.getByRole("button", { name: "Apply changes" }).click();
  await expect(page.locator("[data-apply-note]")).toHaveText("Could not save the room.");
  await expect(page.locator('[data-input="area"]')).toHaveValue("12.5");
});
test("the source keeps an actual scale warning from the drawing evidence", async ({ page }) => {
  await mockDesk(page, { currentPlan: { ...plan, pages: [{ ...plan.pages[0], calibration_warning: "No printed dimension was found to check this scale." }, plan.pages[1]] } });
  await openDesk(page);
  await expect(page.locator("[data-plan-source]")).toContainText("No printed dimension was found to check this scale.");
});

// Codex review of the plan drawing fix, 15 Dec 2026: the outline layer above the rooms must not hide their colours,
// and a numbered marker must not block the room under it.
test("the desk's outline layer leaves room fills visible and markers let the room be hovered", async ({ page }) => {
  await mockDesk(page);
  await openDesk(page);
  await expect(page.locator(".job-plan-lines polygon").first()).toBeAttached();
  const fills = await page.locator(".job-plan-lines polygon").evaluateAll((els) => els.map((el) => getComputedStyle(el).fill));
  expect(new Set(fills)).toEqual(new Set(["none"]));
  const markers = await page.locator(".job-plan-marker").evaluateAll((els) => els.map((el) => getComputedStyle(el).pointerEvents));
  expect(markers.every((value) => value === "none")).toBe(true);
});
// Demo job, 16 Dec 2026 (Task 3.4): the desk plan drew Ens and Wir (1) white like cooled rooms (their "not cooled"
// area line was shortened away to fit) while the report's map greyed them. Each room is filled as the plan key says.
test("the desk plan fills a room that isn't cooled, and a room that needs your eye, as the plan key shows them", async ({ page }) => {
  const box = (x) => [[x, 30], [x + 150, 30], [x + 150, 180], [x, 180]];
  const extra = [
    { room: { room_id: "ens", name: "Ens", display_name: "Ens", level: "Ground", state: "not_cooled", kind: "not_cooled", included: false, area_m2: 4.2, has_outline: true }, x: 360 },
    { room: { room_id: "robe", name: "Robe", display_name: "Robe", level: "Ground", state: "done", kind: "not_cooled", included: true, cooled_choice: true, area_m2: 3, has_outline: true }, x: 520 },
  ];
  const currentPlan = { ...plan, rooms: [...plan.rooms, ...extra.map(({ room }) => room)],
    outlines: [...plan.outlines, { room_id: "fine", name: "Living", page: 1, points: box(680), label_point: [755, 105], state: "done", kind: "comfort", line_style: "solid" },
      ...extra.map(({ room, x }) => ({ room_id: room.room_id, name: room.name, page: 1, points: box(x), label_point: [x + 75, 105], state: room.state, kind: room.kind, line_style: "solid" }))] };
  await mockDesk(page, { currentPlan });
  await openDesk(page);
  const fill = (id) => page.locator(`polygon[data-room-id="${id}"]`).evaluate((element) => getComputedStyle(element).fill);
  const key = (name) => page.locator(`.job-desk-legend i.${name}`).evaluate((element) => getComputedStyle(element).backgroundColor);
  expect(await fill("ens")).toBe(await key("not-cooled"));
  expect(await fill("bed")).toBe(await key("ask"));
  const cooled = await fill("fine");
  expect(cooled).not.toBe(await key("not-cooled"));
  // Switched to "Cool it" by the person: drawn as the cooled room it is.
  expect(await fill("robe")).toBe(cooled);
});
