import { test } from "node:test";
import assert from "node:assert/strict";
import { renderResults } from "../js/job/results.js";
import { renderSystem } from "../js/job/system.js";
import { renderDrawings } from "../js/job/drawings.js";
import { reportSheet, bindReportSheet } from "../js/job/report.js";
import { plan, projectId } from "./review-desk-fixtures.mjs";

globalThis.requestAnimationFrame = () => {};

const mock = responses => {
  globalThis.fetch = async url => ({ ok: true, json: async () => responses[new URL(url, "http://localhost").pathname] || {} });
};

test("the sheet uses only supplied saved figures, escapes content and prints one draft reason", () => {
  const data = { project: { name: "A < B", address: "1 Street" }, total: null,
    rooms: [{ name: "Bedroom", area: 16, kw: 1.2, w_m2: null }], pages: [] };
  const html = reportSheet(data, { ready_for_sizing: false, not_ready_reason: "Missing windows." });
  assert.match(html, /A &lt; B/);
  assert.match(html, /data-report-total>Not calculated</);
  assert.match(html, /Draft: not for sizing/);
  assert.equal(html.split("Missing windows.").length, 2);
  assert.doesNotMatch(html, /75\.0|What this is based on/); // Never derive a missing W/m² in the browser.
  assert.match(reportSheet(data, { ready_for_sizing: true }), /data-report-sheet/);
  assert.doesNotMatch(reportSheet(data, { ready_for_sizing: true }), /data-report-stamp|data-report-reason/);
});

test("Results adds the sheet before an unchanged appendix and preserves joined-room order", async () => {
  const source = structuredClone(plan);
  source.rooms = [
    { ...plan.rooms[0], join_id: "joined" }, { ...plan.rooms[1], join_id: "joined" },
    { ...plan.rooms[3], final_kw: 2.4, final_w_m2: 150 },
  ];
  source.joined_rooms = [{ id: "joined", name: "Joined bedroom", area_m2: 32, final_kw: 3.1, final_w_m2: 96.9 }];
  source.final_report = { included_scope_peak: { final_design_total_kw: 5.94 }, room_peaks: [] };
  mock({ "/api/job-plan": source, "/api/result-label": { status: "design", text: "Design" } });
  const { content } = await renderResults(projectId);
  assert.match(content, /data-report-total>5\.9 kW</);
  assert.match(content, /data-report-rooms[\s\S]*Joined bedroom[\s\S]*96\.9[\s\S]*Living/);
  assert.ok(content.indexOf("data-report-sheet") < content.indexOf(">Appendix</h2>"));
  assert.match(content, /data-create-report/);
  assert.match(content, /data-range-panel/);
  assert.match(content, /data-setpoint-panel/);
});

test("Results with no total still has an unknown sheet and the original locked content", async () => {
  mock({ "/api/job-plan": plan });
  const { content } = await renderResults(projectId);
  assert.match(content, /data-report-total>Not calculated</);
  assert.match(content, /Results are locked/);
});

test("System uses its already loaded design input without calculating density", async () => {
  mock({ "/api/ac-design-input": { project: { name: "System job" }, status: { state: "current" },
    totals: { peak_kw: 4.2, suggested_system: "5 kW ducted" }, design_conditions: { location: "Sydney" },
    rooms: [{ id: "bed", name: "Bedroom", cooled: true, area_m2: 16, peak: { kw: 1.2 } }] } });
  const { content } = await renderSystem(projectId);
  assert.match(content, /data-report-total>4\.2 kW</);
  assert.match(content, /data-report-rooms[\s\S]*Bedroom/);
  assert.match(content, /5 kW ducted/);
  assert.doesNotMatch(content.split(">Appendix</h2>")[0], /75\.0/);
  assert.match(content, /data-system-download/);
});

test("the summary refreshes the stamp and Export wording without changing its enabled rule or handler", () => {
  const listeners = new Map();
  globalThis.window = { addEventListener: (type, listener) => listeners.set(type, listener),
    removeEventListener: type => listeners.delete(type) };
  const sheet = { isConnected: true, outerHTML: "" };
  const handler = () => {};
  const control = { textContent: "Export", disabled: true, onclick: handler };
  globalThis.document = { querySelector: selector => selector === "[data-report-sheet]" ? sheet : control };
  bindReportSheet({ total: 5.94 });
  listeners.get("archie:summary")({ detail: { answer: { ready_for_sizing: false, not_ready_reason: "Missing windows." } } });
  assert.match(sheet.outerHTML, /Draft: not for sizing/);
  assert.equal(control.textContent, "Export a draft");
  listeners.get("archie:summary")({ detail: { answer: { ready_for_sizing: true } } });
  assert.doesNotMatch(sheet.outerHTML, /data-report-stamp/);
  assert.equal(control.textContent, "Export");
  assert.equal(control.disabled, true);
  assert.equal(control.onclick, handler);
  sheet.isConnected = false;
  listeners.get("archie:summary")({ detail: {} });
  assert.equal(listeners.size, 0);
});

test("Read exposes running, stopped and done headers without removing tested stages", async () => {
  const source = { ...plan, status: { ...plan.status, phase1_complete: false } };
  mock({ "/api/job-plan": source, "/api/page-reading": { step_state: "active", pages_read: 1, page_count: 2 } });
  let result = await renderDrawings({}, projectId);
  // Layout A (Task 2.2): the header is a title and one line; the page count moved to the stage list in the detail.
  assert.match(result.content, /<h1>Archie is reading the drawings<\/h1>/);
  assert.match(result.content, /You can close this page; it keeps going\./);
  assert.match(result.content, /1 of 2 pages read/);
  const failed = { step_state: "failed", recovery: { label: "Try again", action: "resume" } };
  mock({ "/api/job-plan": source, "/api/page-reading": failed });
  result = await renderDrawings({}, projectId);
  assert.match(result.content, /<h1>Archie stopped<\/h1>/);
  assert.match(result.content, /Nothing is running now\./);
  // Still two controls: the step's Try again and the stage list's own.
  assert.equal((result.content.match(/data-recover="\/api\/page-reading"/g) || []).length, 1);
  assert.equal((result.content.match(/data-step-retry="\/api\/page-reading"/g) || []).length, 1);
  assert.ok(result.content.indexOf("data-stopped") < result.content.indexOf("job-stage-list"));
  mock({ "/api/job-plan": plan });
  result = await renderDrawings({}, projectId);
  assert.match(result.content, /The drawings are read/);
  assert.match(result.content, /Go to Review/);
});
