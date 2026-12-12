import { test } from "node:test";
import assert from "node:assert/strict";
import { route } from "../js/job/api.js";
import { renderPage } from "../js/job/plan.js";
import { renderFrame, stageForStep } from "../js/job/frame.js";
import { summaryHtml, act, getSummaryFilter, setSummaryFilter } from "../js/job/summary.js";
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
test("an area answer posts its room identity without starting a calculation", async () => {
  const requests = [];
  globalThis.fetch = async (url, options) => { requests.push([url, JSON.parse(options.body)]); return { ok: true, json: async () => ({ applied: ["Area saved."] }) }; };
  const message = { textContent: "" };
  const item = { querySelector: selector => selector === '[data-input="area"]' ? { value: "12.5" } : message };
  const button = { dataset: { todoId: "area-bed", action: "area" }, closest: () => item, disabled: false };
  await act(button, summary(), projectId, { querySelectorAll: () => [button] });
  assert.deepEqual(requests, [["/api/quick-fix", { project_id: projectId, rooms: [{ room_id: "bed", area_m2: 12.5 }], reviewer: "To-do list" }]]);
  assert.match(message.textContent, /Saved\./);
});
test("failed actions preserve input, enable retry and retain the backend error", async () => {
  const input = { value: "12.5" };
  const message = { textContent: "", setAttribute: () => {} };
  globalThis.fetch = async () => ({ ok: false, json: async () => ({ error: "Could not save." }) });
  const button = { dataset: { todoId: "area-bed", action: "area" }, closest: () => ({ querySelector: selector => selector === '[data-input="area"]' ? input : message }), disabled: false };
  await act(button, summary(), projectId, { querySelectorAll: () => [button] });
  assert.equal(message.textContent, "Could not save.");
  assert.equal(button.disabled, false);
  assert.equal(input.value, "12.5");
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
  const group = html.split('<g class="job-plan-room">').find((part) => part.includes('data-room-id="ens"'));
  const label = group.match(/<text class="job-plan-label"[^>]*font-size:([\d.]+)px">(.*?)<\/text>/);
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
