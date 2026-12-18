import { test } from "node:test";
import assert from "node:assert/strict";
import { route } from "../js/job/api.js";
import { renderPage } from "../js/job/plan.js";
import { renderFrame, stageForStep } from "../js/job/frame.js";
import { summaryHtml, act, discardKept, getSummaryFilter, setSummaryFilter } from "../js/job/summary.js";
import { roomDetails, roomTable } from "../js/job/rooms.js";
import { plan, projectId, summary, areaTodo, updateTodo } from "./review-desk-fixtures.mjs";

// Pure renderers and action boundaries run without a browser or a web server.
globalThis.document = { querySelector: () => null, querySelectorAll: () => [] };
globalThis.location = { search: "", hash: "" };
globalThis.window = { dispatchEvent: () => {} };
globalThis.CustomEvent = class { constructor(type, options) { this.type = type; this.detail = options.detail; } };
globalThis.HashChangeEvent = class {};

test("old route names map to their three stages, and details retains its frame", () => {
  for (const [step, stage] of [["drawings", "read"], ["house", "review"], ["rooms", "review"], ["phase1", "review"], ["phase2", "review"], ["operating", "review"], ["fix", "review"], ["results", "report"], ["system", "report"], ["details", "details"]]) assert.equal(stageForStep(step), stage);
  const html = renderFrame({ project: { name: "A < B", address: "1 Street" }, projectId, step: "rooms", status: { ...plan.status, name: "A < B" }, content: "<p>Room</p>", statusLine: null });
  assert.equal((html.match(/data-stage="(?:read|review|report)" href/g) || []).length, 3);
  assert.match(html, /data-stage="review" href="[^\"]+" aria-current="step"/);
  assert.match(html, /A &lt; B/);
  assert.doesNotMatch(html, /job-step-num|job-subtabs/);
});
test("the saved load is hollow until ready, with the unit separate and missing values unknown", () => {
  const html = summaryHtml(summary(), projectId);
  assert.match(html, /job-answer-total hollow/);
  assert.match(html, />5\.9 <span class="job-answer-unit">kW<\/span>/);
  assert.match(html, /Not ready for sizing/);
  assert.equal((html.match(/class="job-coverage-cell /g) || []).length, 5);
  const ready = summaryHtml(summary({ answer: { state: "current", total_kw: 5.94, ready_for_sizing: true } }), projectId);
  assert.doesNotMatch(ready, /job-answer-total hollow/);
  assert.match(ready, /Ready for sizing/);
  for (const total_kw of [null, undefined, "", NaN]) {
    const missing = summaryHtml(summary({ answer: { state: "current", total_kw } }), projectId);
    assert.match(missing, /data-answer-total>Not calculated/);
    assert.doesNotMatch(missing, />0\.0 /);
  }
});
test("the recalculate control occurs once inside the strip's fixed save bar", () => {
  const html = summaryHtml(summary({ todos: [areaTodo, updateTodo] }), projectId);
  assert.equal((html.match(/data-action="recalculate"/g) || []).length, 1);
  assert.ok(html.indexOf('class="job-answer"') < html.indexOf("data-save-bar"));
  assert.match(html, /data-save-bar[\s\S]+data-action="recalculate"/);
  assert.doesNotMatch(html, /data-todo="update"/);
});
test("window marks follow the wall's middle third and preserve missing tagged positions", () => {
  const html = renderPage(plan, plan.pages[0], { windows: plan.windows, askRooms: new Set(["bed"]), selectedRoom: "bed", desk: true });
  assert.match(html, /class="selected ask"/);
  assert.match(html, /data-window-mark="W01"[\s\S]+x1="130" y1="30" x2="230" y2="30"/);
  assert.match(html, /class="job-window missing" data-window-mark="W02"/);
  assert.match(html, /class="win-missing" x1="[^"]+" y1="160"/);
  assert.doesNotMatch(html, /data-window-mark="W03"/);
  assert.match(html, /data-room-id="bed" role="button" tabindex="0"/);
});
test("closing wall edges are supported and malformed window references draw nothing", () => {
  const html = renderPage(plan, plan.pages[0], { windows: [
    { mark: "LAST", page: 1, state: "placed", trace_id: "trace-bed", edge_index: 3 },
    { mark: "BAD", page: 1, state: "placed", trace_id: "trace-bed", edge_index: -1 },
    { mark: "ABSENT", page: 1, state: "placed", trace_id: "absent", edge_index: 1 },
    { mark: "NULL", page: 1, state: "missing", tag: { x: null, y: 2 } },
  ] });
  assert.match(html, /data-window-mark="LAST"[\s\S]+x1="30" y1="230" x2="30" y2="130"/);
  assert.doesNotMatch(html, /data-window-mark="(?:BAD|ABSENT|NULL)"/);
});
test("room cards retain editable values and show their surface evidence and state", () => {
  const html = roomDetails(plan, plan.rooms[0], plan.status, Object.entries(plan.room_use_options), { desk: true });
  assert.match(html, /data-room-name-form/);
  assert.match(html, /data-room-use="bed"/);
  assert.match(html, /What the load is worked out from/);
  assert.match(html, /data-room-state>Calculated</);
  assert.doesNotMatch(html, /job-room-evidence/);
  assert.match(html, /data-edit-area/);
  assert.match(roomTable([plan.rooms[2]]), /Untraced room[\s\S]+unknown[\s\S]+unknown/);
});
// Since 19 Dec 2026 an answer is kept on the page until Apply changes (review-apply-changes.spec.mjs covers what
// Apply sends, and a refusal there): pressing the card's button sends nothing and starts no calculation.
test("an area answer is kept, sending nothing and starting no calculation", async () => {
  const requests = [];
  globalThis.fetch = async (url, options) => { requests.push([url, JSON.parse(options.body)]); return { ok: true, json: async () => ({ applied: ["Area saved."] }) }; };
  const message = { textContent: "" };
  const item = { querySelector: selector => selector === '[data-input="area"]' ? { value: "12.5" } : message };
  const button = { dataset: { todoId: "area-bed", action: "area" }, closest: () => item, disabled: false };
  await act(button, summary(), projectId, { querySelectorAll: () => [button] });
  assert.deepEqual(requests, []);
  assert.equal(message.textContent, "Changed, not applied yet.");
  discardKept(projectId);
});
test("a kept answer keeps its input and leaves the button usable", async () => {
  const input = { value: "12.5" };
  const message = { textContent: "", setAttribute: () => {} };
  globalThis.fetch = async () => ({ ok: false, json: async () => ({ error: "Could not save." }) });
  const button = { dataset: { todoId: "area-bed", action: "area" }, closest: () => ({ querySelector: selector => selector === '[data-input="area"]' ? input : message }), disabled: false };
  await act(button, summary(), projectId, { querySelectorAll: () => [button] });
  assert.equal(message.textContent, "Changed, not applied yet.");
  assert.equal(button.disabled, false);
  assert.equal(input.value, "12.5");
  discardKept(projectId);
});
test("filters survive a stage change and reject unknown storage values", () => {
  const values = new Map();
  globalThis.sessionStorage = { getItem: key => values.get(key), setItem: (key, value) => values.set(key, value) };
  setSummaryFilter(projectId, "windows");
  assert.equal(getSummaryFilter(projectId), "windows");
  values.set(`archie-review-filter:${projectId}`, "other");
  assert.equal(getSummaryFilter(projectId), "");
});

test("legacy URLs keep their screen and reserve room cards for actual room ids", () => {
  for (const [path, step, roomId] of [["phase1", "rooms", ""], ["phase2", "operating", ""], ["rooms/phase1", "rooms", ""], ["rooms/measurements", "rooms", ""], ["rooms/bed", "rooms", "bed"], ["windows", "rooms", ""]]) {
    location.hash = `#/job/${projectId}/${path}`;
    assert.deepEqual(route(), { projectId, step, roomId });
  }
});
test("a calculation cannot be started twice by replacement controls during a refresh", async () => {
  const requests = [];
  globalThis.fetch = async (url, options) => { requests.push([url, JSON.parse(options.body)]); return { ok: true, json: async () => ({ status: "done" }) }; };
  const message = { textContent: "" };
  const button = () => ({ dataset: { todoId: "update", action: "recalculate" }, closest: () => ({ querySelector: () => message }), disabled: false });
  const first = button(), replacement = button();
  const host = { querySelectorAll: () => [first] };
  await Promise.all([act(first, summary({ todos: [updateTodo] }), projectId, host), act(replacement, summary({ todos: [updateTodo] }), projectId, host)]);
  assert.deepEqual(requests, [["/api/job-calculation", { project_id: projectId, phase: "full", reviewer: "To-do list" }]]);
});
test("room-specific links retain room identity instead of navigating back to the desk", async () => {
  const { actionControls } = await import("../js/job/summary.js");
  assert.match(actionControls({ ...areaTodo, actions: [{ type: "link", step: "rooms", label: "Check the room" }] }, projectId, {}), /href="#\/job\/review-desk-job\/rooms\/bed"/);
});
test("coverage filtering remains usable when session storage is blocked", () => {
  globalThis.sessionStorage = { getItem() { throw new Error("blocked"); }, setItem() { throw new Error("blocked"); } };
  setSummaryFilter(projectId, "windows");
  assert.equal(getSummaryFilter(projectId), "windows");
  setSummaryFilter(projectId, "");
  assert.equal(getSummaryFilter(projectId), "");
});
test("a room surface with missing load or U-value remains unknown", () => {
  const source = { ...plan, phase1_report: { phase1_surface_audit: [{ source_room_id: "bed", surface_type: "external_wall", label: "Wall to outside", area_m2: 10, u_value_w_m2k: null, total_kw: null }] } };
  const html = roomDetails(source, plan.rooms[0], plan.status, [], { desk: true });
  assert.doesNotMatch(html, /<td>0\.0(?:0)?(?: kW)?<\/td>/);
  assert.match(html, /<td>unknown<\/td>[\s\S]+<td>unknown<\/td>/);
});

// Polish, 12 Dec 2026: the first-floor plan's small rooms (Ens, WC) had their "4.2 m² · not cooled" line spill into
// the next room, because only the name was fitted to the room.
test("a small room's label, area line included, fits inside the room", () => {
  const small = { room_id: "ens", name: "Ens", page: 1, points: [[0, 0], [60, 0], [60, 150], [0, 150]], label_point: [30, 75], state: "not_cooled", line_style: "solid" };
  const big = { room_id: "rumpus", name: "Rumpus", page: 1, points: [[100, 0], [1000, 0], [1000, 600], [100, 600]], label_point: [550, 300], state: "done", line_style: "solid" };
  const html = renderPage({ outlines: [big, small], rooms: [{ room_id: "ens", name: "Ens", area_m2: 4.2, state: "not_cooled" }, { room_id: "rumpus", name: "Rumpus", area_m2: 31, state: "done" }] },
    { page: 1, level_name: "First" }, { scaleWidth: 1000 });
  // Labels are drawn in their own layer above the rooms' lines (15 Dec 2026), each marked with its room.
  const label = html.match(/<text class="job-plan-label" data-label-for="ens"[^>]*font-size:([\d.]+)px">(.*?)<\/text>/);
  assert.ok(label, "Ens keeps a label");
  const size = Number(label[1]);
  const lines = [...label[2].matchAll(/<tspan class="(job-plan-name|job-plan-detail)"[^>]*>([^<]*)<\/tspan>/g)];
  for (const [, kind, text] of lines) {
    // Manrope widths in em, measured in Chromium: the name at weight 700, the area line at 400 (unknown letters 0.65).
    const widths = kind === "job-plan-detail"
      ? { "4": 0.62, ".": 0.25, "2": 0.62, " ": 0.25, m: 0.85, "²": 0.4, "·": 0.23, n: 0.59, o: 0.59, t: 0.4, c: 0.55, l: 0.23, e: 0.58, d: 0.59 }
      : { E: 0.59, n: 0.63, s: 0.54 };
    const em = [...text].reduce((sum, ch) => sum + (widths[ch] ?? 0.65), 0);
    const width = em * size * (kind === "job-plan-detail" ? 0.78 : 1);
    assert.ok(width <= 60 * 0.82 + 0.2, // the SVG rounds the font size to 0.1px
      `"${text}" is ${width.toFixed(1)} wide in a 60-wide room`);
  }
  assert.match(label[2], /Ens/);
});

// Polish, 12 Dec 2026: an out-of-date load read "0 of 14 cooled rooms counted" in its Saved result fold.
test("an out-of-date load says updating counts the rooms, never 0 of them", () => {
  const html = summaryHtml(summary({ answer: { state: "stale", total_kw: 16.7, ready_for_sizing: false, not_ready_reason: "", rooms_found: 14, rooms_counted: 0, month: "January", hour: 17 } }), projectId);
  assert.doesNotMatch(html, /0 of 14 cooled rooms counted/);
  assert.match(html, /14 cooled rooms · update the load to count them/);
});

// Codex review of the polish branch: a short, wide room dropped its area line but still kept room for it, so its name
// gave way to a numbered marker.
test("a short room whose area line is left off still shows its name", () => {
  const wc = { room_id: "wc", name: "WC", page: 1, points: [[0, 0], [100, 0], [100, 35], [0, 35]], label_point: [50, 17.5], state: "not_cooled", line_style: "solid" };
  const html = renderPage({ outlines: [wc], rooms: [{ room_id: "wc", name: "WC", area_m2: 4.2, state: "not_cooled" }] }, { page: 1, level_name: "First" }, { scaleWidth: 1000 });
  assert.match(html, /<tspan class="job-plan-name"[^>]*>WC<\/tspan>/);
});

// Screenshot check of the polish branch: Ens kept "4.2 m² · not cooled" by shrinking its name to a third of the size
// "4.2 m²" alone allowed. A long area line gives way when it would shrink the name below three quarters.
test("a long area line gives way rather than shrink the name to a speck", () => {
  const ens = { room_id: "ens", name: "Ens", page: 1, points: [[0, 0], [130, 0], [130, 150], [0, 150]], label_point: [65, 75], state: "not_cooled", line_style: "solid" };
  const html = renderPage({ outlines: [ens], rooms: [{ room_id: "ens", name: "Ens", area_m2: 4.2, state: "not_cooled" }] }, { page: 1, level_name: "First" }, { scaleWidth: 1000 });
  const size = Number(html.match(/class="job-plan-label"[^>]*font-size:([\d.]+)px/)[1]);
  assert.ok(size >= 20, `name is ${size}px`);
  assert.match(html, /<tspan class="job-plan-detail"[^>]*>4\.2 m²<\/tspan>/);
});

// Codex re-review: "WOMEN" in a 60-wide room was drawn at 17px, about 65 wide in the bold font, across both walls.
// Capitals are wider than the 0.58 em the label maths assumed for every letter.
test("a name in capitals is sized by its real width", () => {
  const room = { room_id: "w", name: "WOMEN", page: 1, points: [[0, 0], [60, 0], [60, 40], [0, 40]], label_point: [30, 20], state: "not_cooled", line_style: "solid" };
  const html = renderPage({ outlines: [room], rooms: [{ room_id: "w", name: "WOMEN", area_m2: 4.2, state: "not_cooled" }] }, { page: 1, level_name: "First" }, { scaleWidth: 1000 });
  const label = html.match(/class="job-plan-label"[^>]*font-size:([\d.]+)px/);
  // Manrope 700 capitals W, O, M, E, N together measure about 3.9 em.
  if (label) assert.ok(Number(label[1]) * 3.9 <= 60 * 0.82 + 0.5, `WOMEN at ${label[1]}px`);
});

// Codex re-review cases (Manrope measured: "LIFT" 1.94 em, "J" 0.5 em; an emoji is about 1 em).
test("measured letter widths: narrow names keep their label, wide ones and emoji fit", () => {
  const draw = (name, width) => renderPage({ outlines: [{ room_id: "r", name, page: 1, points: [[0, 0], [width, 0], [width, 100], [0, 100]], label_point: [width / 2, 50], state: "done", line_style: "solid" }], rooms: [{ room_id: "r", name, area_m2: null, state: "done" }] }, { page: 1, level_name: "G" }, { scaleWidth: 1000 });
  const size = (html) => Number((html.match(/class="job-plan-label"[^>]*font-size:([\d.]+)px/) || [])[1]);
  assert.match(draw("LIFT", 32), /<tspan class="job-plan-name"[^>]*>LIFT<\/tspan>/);
  assert.ok(size(draw("JJJJJ", 40)) * 2.5 <= 40 * 0.82 + 0.2);
  const emoji = draw("🛏🛏🛏", 50);
  if (size(emoji)) assert.ok(size(emoji) * 3 <= 50 * 0.82 + 0.2);
});

// Codex re-review: the page draws names with tabular figures (every digit 0.62 em in Manrope 700), and an accented
// letter is about as wide as its base letter.
test("digit names use tabular widths, and accented names keep their label", () => {
  const draw = (name, width) => renderPage({ outlines: [{ room_id: "r", name, page: 1, points: [[0, 0], [width, 0], [width, 100], [0, 100]], label_point: [width / 2, 50], state: "done", line_style: "solid" }], rooms: [{ room_id: "r", name, area_m2: null, state: "done" }] }, { page: 1, level_name: "G" }, { scaleWidth: 1000 });
  const size = Number(draw("1111111111", 100).match(/font-size:([\d.]+)px/)[1]);
  assert.ok(size * 6.2 <= 100 * 0.82 + 0.2, `ten 1s at ${size}px`);
  assert.match(draw("Café", 35), /<tspan class="job-plan-name"[^>]*>Café<\/tspan>/);
});

// Plan drawing, 15 Dec 2026 (sample house demo): labels cut by lines, walls thick or hairline, window marks overlapping.
test("every room label is drawn above every outline and window, and outlines are drawn once more above the rooms", () => {
  const html = renderPage(plan, plan.pages[0], { windows: plan.windows, askRooms: new Set(["bed"]), selectedRoom: "bed", desk: true });
  const lines = html.indexOf('<g class="job-plan-lines"'), windows = html.indexOf('class="job-window'), labels = html.indexOf('<g class="job-plan-labels">');
  assert.ok(html.lastIndexOf('<g class="job-plan-room">') < lines && lines < windows && windows < labels);
  assert.doesNotMatch(html.slice(0, labels), /class="job-plan-label"/);
  // The line layer has its own classes: state selectors (polygon.selected, .not-cooled, .joined) still find one room.
  assert.equal((html.match(/class="selected ask"/g) || []).length, 1);
  assert.match(html, /class="job-plan-line line-selected line-ask"/);
  assert.ok(html.indexOf("line-selected") > html.lastIndexOf('class="job-plan-line"'), "the selected outline is drawn last");
});

test("a label is fitted to a tapering room at the label, not to the room's box", () => {
  // A long wedge, 400 wide, 60 tall at its left end and 10 at its right; the label point sits in the thick end.
  const wedge = { room_id: "alf", name: "Alfresco", page: 1, points: [[0, 0], [400, 25], [400, 35], [0, 60]], label_point: [60, 30], state: "done", line_style: "solid" };
  const html = renderPage({ outlines: [wedge], rooms: [{ room_id: "alf", name: "Alfresco", area_m2: 12, state: "done" }] }, { page: 1, level_name: "G" }, { scaleWidth: 1000 });
  const label = html.match(/data-label-for="alf"[^>]*font-size:([\d.]+)px">/);
  if (label) {
    // 120 wide at x = 60 at best (60 to each side): "Alfresco" (about 4.6 em bold) must fit in it.
    assert.ok(Number(label[1]) * 4.6 <= 120, `Alfresco at ${label[1]}px would run over the walls`);
  } else assert.match(html, /job-plan-marker/);
});

test("a window is drawn at its own place on the wall, and close marks on one wall share one label", () => {
  const room = { room_id: "fam", trace_id: "t", name: "Family", page: 1, points: [[0, 0], [600, 0], [600, 600], [0, 600]], label_point: [300, 300], state: "done", line_style: "solid" };
  const draw = (windows) => renderPage({ outlines: [room], rooms: [{ room_id: "fam", name: "Family", area_m2: 35, state: "done" }] }, { page: 1, level_name: "G" }, { scaleWidth: 1000, windows });
  const at = (span, mark = "W06") => ({ mark, page: 1, state: "placed", trace_id: "t", edge_index: 1, span });
  assert.match(draw([at([0.1, 0.3])]), /data-window-mark="W06"[\s\S]+x1="600" y1="60" x2="600" y2="180"/);
  const close = draw([at([0.4, 0.6]), at([0.42, 0.62], "D04")]);
  assert.equal((close.match(/class="job-window-label"/g) || []).length, 1);
  assert.match(close, />W06 · D04<\/text>/);
  const apart = draw([at([0.05, 0.2]), at([0.8, 0.95], "D04")]);
  assert.equal((apart.match(/class="job-window-label"/g) || []).length, 2);
  // A span that makes no sense falls back to the middle third.
  assert.match(draw([at([0.9, 0.2])]), /x1="600" y1="200" x2="600" y2="400"/);
});

// Codex review of the plan drawing fix, 15 Dec 2026.
test("a label never spans a wall that cuts into the room, however narrow the cut", () => {
  const room = { room_id: "liv", name: "Living", page: 1, points: [[0, 0], [200, 0], [200, 97], [90, 97], [90, 99], [200, 99], [200, 200], [0, 200]], label_point: [100, 100], state: "done", line_style: "solid" };
  const html = renderPage({ outlines: [room], rooms: [{ room_id: "liv", name: "Living", area_m2: null, state: "done" }] }, { page: 1, level_name: "G" }, { scaleWidth: 1000 });
  assert.doesNotMatch(html, /data-label-for="liv"/);
});

test("merged window labels are checked again against the label before them", () => {
  const room = { room_id: "r", trace_id: "t", name: "Room", page: 1, points: [[20, 100], [620, 100], [620, 700], [20, 700]], label_point: [320, 400], state: "done", line_style: "solid" };
  const at = (c, mark) => ({ mark, page: 1, state: "placed", trace_id: "t", edge_index: 0, span: [c - 0.01, c + 0.01] });
  const html = renderPage({ outlines: [room], rooms: [{ room_id: "r", name: "Room", area_m2: null, state: "done" }] }, { page: 1, level_name: "G" }, { scaleWidth: 1000, windows: [at(0.2, "W01"), at(19 / 60, "W02"), at(1 / 3, "W03")] });
  assert.equal((html.match(/class="job-window-label"/g) || []).length, 1);
  assert.match(html, />W01 · W02 · W03<\/text>/);
});

test("a slanted room keeps its label at the largest size that fits, not a marker", () => {
  const hall = { room_id: "hall", name: "Hall", page: 1, points: [[0, 0], [40, 0], [340, 300], [300, 300]], label_point: [170, 150], state: "done", line_style: "solid" };
  const html = renderPage({ outlines: [hall], rooms: [{ room_id: "hall", name: "Hall", area_m2: null, state: "done" }] }, { page: 1, level_name: "G" }, { scaleWidth: 1000 });
  const label = html.match(/data-label-for="hall"[^>]*font-size:([\d.]+)px/);
  assert.ok(label, "Hall keeps a label");
  assert.ok(Number(label[1]) >= 11);
});

// Demo job, 16 Dec 2026 (Task 3.4): whether a room is cooled is the room's own state from the job plan
// (job_plan_service._room_state, which reads the person's answer), not the drawings' kind of room: a robe the person
// switched to "Cool it" is worked out as a cooled room, so no map may grey it.
test("a room is drawn not cooled from its state, so the person's Cool it wins over the drawings' kind", () => {
  const box = (x) => [[x, 0], [x + 100, 0], [x + 100, 100], [x, 100]];
  const outline = (room_id, name, x, kind, state) => ({ room_id, name, page: 1, points: box(x), label_point: [x + 50, 50], kind, state, line_style: "solid" });
  const planOf = { outlines: [outline("ens", "Ens", 0, "not_cooled", "not_cooled"), outline("robe", "Robe", 100, "not_cooled", "done"), outline("bed", "Bed", 200, "comfort", "done")],
    rooms: [{ room_id: "ens", name: "Ens", kind: "not_cooled", state: "not_cooled", included: false, area_m2: 4.2 },
      { room_id: "robe", name: "Robe", kind: "not_cooled", state: "done", included: true, cooled_choice: true, area_m2: 3, final_w_m2: 90 },
      { room_id: "bed", name: "Bed", kind: "comfort", state: "done", included: true, area_m2: 13, final_w_m2: 100 }] };
  for (const options of [{ desk: true }, { shadeLoads: true }]) {
    const html = renderPage(planOf, { page: 1, level_name: "First" }, { scaleWidth: 1000, ...options });
    const classes = (id) => html.match(new RegExp(`<polygon class="([^"]*)"[^>]*data-room-id="${id}"`))[1].split(" ");
    assert.ok(classes("ens").includes("not-cooled"), "Ens is not cooled");
    assert.ok(!classes("robe").includes("not-cooled"), "Robe was switched to Cool it");
    assert.ok(!classes("bed").includes("not-cooled"));
  }
});
test("plan draws the drawing beneath rooms, with a toggle, when the page's render matches the traces", () => {
  const page = { ...plan.pages[0], preview_url: "/api/artifact?project_id=j&artifact=a&b", preview_width_px: 2977, preview_height_px: 2105, preview_matches_vector_coordinates: true };
  const html = renderPage(plan, page, { desk: true });
  const svg = html.slice(html.indexOf("<svg"));
  assert.match(svg, /<image class="job-plan-drawing" href="\/api\/artifact\?project_id=j&amp;artifact=a&amp;b" x="0" y="0" width="2977" height="2105" preserveAspectRatio="none"/);
  assert.ok(svg.indexOf("job-plan-drawing") < svg.indexOf("job-plan-walls"), "the drawing comes before the walls and rooms");
  assert.match(html, /<figure class="job-plan-page has-drawing"/);
  assert.match(html, /<label class="job-plan-drawing-toggle"><input type="checkbox" data-plan-drawing-toggle checked> Show the drawing<\/label>/);
});
test("plan has no drawing or toggle without a matching render", () => {
  for (const page of [plan.pages[0], { ...plan.pages[0], preview_url: "/x.png", preview_width_px: 10, preview_height_px: 10, preview_matches_vector_coordinates: false }]) {
    const html = renderPage(plan, page, { desk: true });
    assert.doesNotMatch(html, /job-plan-drawing|has-drawing/);
  }
});
test("a sliver room is drawn as its numbered marker only, and still counted", () => {
  const strip = { room_id: "strip", name: "Alfresco", page: 1, trace_id: "trace-strip", points: [[30, 0], [330, 0], [330, 4], [30, 4]], label_point: [180, 2], state: "done", line_style: "solid", sliver: true };
  const withStrip = { ...plan, rooms: [...plan.rooms, { room_id: "strip", name: "Alfresco", display_name: "Alfresco", level: "Ground", area_m2: 1.2, has_outline: true }], outlines: [...plan.outlines, strip] };
  const html = renderPage(withStrip, plan.pages[0], { desk: true });
  assert.doesNotMatch(html, /points="30,0 330,0 330,4 30,4"/);
  assert.match(html, /data-plan-key="1"><b class="job-plan-key-num" aria-hidden="true">1<\/b>Alfresco/);
  assert.match(html, /2 rooms · 17\.2 m²/);
});
test("with storage blocked, a re-drawn toggle follows the page's own choice", () => {
  const page = { ...plan.pages[0], preview_url: "/x.png", preview_width_px: 10, preview_height_px: 10, preview_matches_vector_coordinates: true };
  const saved = { document: globalThis.document, storage: Object.getOwnPropertyDescriptor(globalThis, "localStorage") };
  globalThis.document = { ...saved.document, documentElement: { dataset: { planDrawing: "off" } } };
  Object.defineProperty(globalThis, "localStorage", { configurable: true, get() { throw new Error("SecurityError"); } });
  try {
    assert.match(renderPage(plan, page, { desk: true }), /<input type="checkbox" data-plan-drawing-toggle> Show the drawing/);
  } finally {
    globalThis.document = saved.document;
    if (saved.storage) Object.defineProperty(globalThis, "localStorage", saved.storage); else delete globalThis.localStorage;
  }
});
