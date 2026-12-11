export const projectId = "review-desk-job";
export const status = { id: projectId, name: "Tran Residence", address: "27 Kurrajong Close", stage: "results", phase1_complete: true, phase2_complete: true, results_ready: true, needs_you: {} };
const room = (room_id, name, level, extra = {}) => ({ room_id, name, display_name: name, level, state: "done", kind: "comfort", cooled: true, included: true, area_m2: 16, phase1_kw: 1.2, has_outline: true, use: { taxonomy_id: "house_bedroom" }, ...extra });
export const plan = {
  project_id: projectId, status, rooms: [room("bed", "Bedroom", "Ground"), room("study", "Study", "First"), room("untraced", "Untraced room", "First", { has_outline: false, area_m2: null, phase1_kw: null }), room("fine", "Living", "Ground")],
  pages: [{ page: 1, title: "Ground floor plan", drawing_number: "DA-101", level_name: "Ground", declared_scale: "1:100" }, { page: 2, title: "First floor plan", drawing_number: "DA-102", level_name: "First", declared_scale: "1:100" }],
  outlines: [{ room_id: "bed", name: "Bedroom", page: 1, trace_id: "trace-bed", points: [[30, 30], [330, 30], [330, 330], [30, 330]], label_point: [180, 180], state: "done", line_style: "solid" }, { room_id: "study", name: "Study", page: 2, trace_id: "trace-study", points: [[30, 30], [330, 30], [330, 330], [30, 330]], label_point: [180, 180], state: "done", line_style: "solid" }],
  joined_rooms: [], room_use_options: { house_bedroom: "House bedroom" }, phase1_report: {}, final_report: {},
  windows: [{ mark: "W01", page: 1, state: "placed", trace_id: "trace-bed", edge_index: 0, tag: null }, { mark: "W02", page: 1, state: "missing", tag: { x: 15, y: 160 } }, { mark: "W03", page: 1, state: "missing", tag: null }],
};
export const areaTodo = { id: "area-bed", kind: "room_area", severity: "blocks", title: "Check the bedroom area", detail: "Confirm the area from the drawing.", step: "rooms", room: { room_id: "bed", name: "Bedroom", area_m2: null, use_id: "house_bedroom", cooled: true }, impact: { kw: 1.2, text: "Changes 1.2 kW" }, actions: [{ type: "area", label: "Save area" }] };
export const updateTodo = { id: "update", kind: "update_load", severity: "blocks", title: "The load is out of date", detail: "", room: null, actions: [{ type: "recalculate", phase: "full", label: "Update the load" }] };
export function summary(overrides = {}) {
  return { answer: { state: "current", total_kw: 5.94, ready_for_sizing: false, not_ready_reason: "The windows are missing from the load.", rooms_found: 4, rooms_counted: 3 }, completeness: { level: "partial", text: "One room needs checking." }, todos: [areaTodo], uses: { house_bedroom: "House bedroom" }, counts: { total: 1, by_step: { rooms: 1 } }, coverage: [
    { key: "rooms", label: "Rooms", tone: "warn", text: "3 of 4 cooled rooms counted" }, { key: "names", label: "Names", tone: "ok", text: "Checked" }, { key: "windows", label: "Windows", tone: "stop", text: "1 of 3 on walls" }, { key: "site", label: "Site", tone: "ok", text: "Sydney" }, { key: "people", label: "People and equipment", tone: "todo", text: "Not checked" },
  ], ...overrides };
}
export async function mockDesk(page, { data = summary(), currentPlan = plan } = {}) {
  const posts = [];
  // Unknown read-only APIs are empty, so every test stays independent of saved jobs and external services.
  await page.route("**/api/**", route => route.fulfill({ json: {} }));
  await page.route("**/api/projects", route => route.fulfill({ json: [{ ...status, ...currentPlan.status, id: projectId, site: status.address }] }));
  await page.route("**/api/job-plan?**", route => route.fulfill({ json: currentPlan }));
  await page.route("**/api/job-status?**", route => route.fulfill({ json: currentPlan.status }));
  await page.route("**/api/quick-fix?**", route => route.fulfill({ json: { rooms: [], uses: {}, blinds: [], shade_kinds: [], glass_presets: [], every_window: {}, status: currentPlan.status } }));
  await page.route("**/api/ac-design-input?**", route => route.fulfill({ json: { project: {}, status: {}, totals: {}, rooms: [], design_conditions: {}, assumptions: [] } }));
  await page.route("**/api/job-summary?**", route => route.fulfill({ json: typeof data === "function" ? data() : data }));
  await page.route("**/api/job-calculation", route => {
    posts.push(route.request().postDataJSON());
    return route.fulfill({ json: { status: "done" } });
  });
  return posts;
}
export async function openDesk(page, step = "rooms") {
  await page.goto(`/?preview=1#/job/${projectId}/${step}`);
  await page.locator("[data-answer-total]").waitFor();
}
