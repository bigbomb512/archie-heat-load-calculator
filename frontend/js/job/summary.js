// The load strip, shared save actions and the Review desk summary feed.
// Reads /api/job-summary (backend/job_summary_service.py). Numbers come only from the saved result: a load that
// hasn't been calculated stays "Not calculated" with the reason.
import { labelBadge, getJson, sendJson, escapeHtml, fmt, navigate } from "./api.js";
import { updateFrameSummary } from "./frame.js";
import { runCalculation, runCalculationAndWait, waitForFreshView, STILL_SAVING } from "./calculation.js";

const query = (projectId) => `?project_id=${encodeURIComponent(projectId)}`;
const SHOWN = 4;
const SEVERITY = {
  blocks: "Not in the total",
  changes_number: "Changes the total",
  check: "Check",
};
const STATE_BADGE = {
  current: ["Current", "ok"],
  stale: ["Out of date", "warn"],
  building_only: ["Building only", "warn"],
  working: ["Updating", "info"],
  none: ["Not calculated", "muted"],
};
let lastShown = { projectId: "", html: "", todos: "", summary: null };
// What the last fix saved, shown once after the step is drawn again.
let flash = { projectId: "", text: "" };

function storageGet(key) {
  try {
    return sessionStorage.getItem(key);
  } catch {
    return null;
  }
}
function storageSet(key, value) {
  try {
    sessionStorage.setItem(key, value);
  } catch {
    /* private window: the list just starts closed */
  }
}

function hourText(hour) {
  return Number.isInteger(hour) ? `${String(hour).padStart(2, "0")}:00` : "";
}

export const COVERAGE_KINDS = {
  rooms: ["room_area", "room_not_counted", "unnamed_floor", "room_size", "large_not_cooled", "kitchen_not_cooled", "outdoor_cooled", "drawing_task"],
  names: ["split_room", "outline_overlap", "drawing_findings", "model_gap"],
  windows: [], site: ["site", "weather"], people: ["equipment", "update_load"],
};
const sessionFilters = new Map();
export function getSummaryFilter(projectId) {
  const value = storageGet(`archie-review-filter:${projectId}`) ?? sessionFilters.get(projectId) ?? "";
  return Object.hasOwn(COVERAGE_KINDS, value) ? value : "";
}
export function setSummaryFilter(projectId, value) {
  const filter = Object.hasOwn(COVERAGE_KINDS, value) ? value : "";
  sessionFilters.set(projectId, filter);
  storageSet(`archie-review-filter:${projectId}`, filter);
  document.querySelectorAll("[data-coverage] [data-filter]").forEach(cell => cell.setAttribute("aria-pressed", String(cell.dataset.filter === filter)));
  window.dispatchEvent(new CustomEvent("archie:summary-filter", { detail: { projectId, filter } }));
}
export function getLastSummary(projectId) {
  return lastShown.projectId === projectId ? lastShown.summary : null;
}
function onReview() {
  return document.querySelector(".job-main")?.dataset.stage === "review";
}
// updating: the summary says the saved view is still being updated after a calculation (view_updating): its figures may
// be the old ones for a few seconds more.
function answerCard(summary, projectId, review = onReview(), updating = Boolean(summary?.view_updating)) {
  const answer = summary.answer || {};
  const state = answer.state || "none";
  const hasTotal = answer.total_kw != null && answer.total_kw !== "" && Number.isFinite(Number(answer.total_kw)) && state !== "none";
  const sizing = typeof answer.ready_for_sizing === "boolean" && hasTotal && state !== "working";
  const [badge, tone] = state === "working" ? STATE_BADGE.working : !hasTotal ? STATE_BADGE.none
    : state === "stale" ? STATE_BADGE.stale
    : sizing ? answer.ready_for_sizing ? ["Ready for sizing", "ok"] : ["Not ready for sizing", "warn"]
    : STATE_BADGE[state] || STATE_BADGE.none;
  const hollow = hasTotal && state !== "working" && (state === "stale" || answer.ready_for_sizing === false);
  const figure = hasTotal
    ? `<strong class="job-answer-total${hollow ? " hollow" : ""}" data-answer-total>${fmt(answer.total_kw)} <span class="job-answer-unit">kW</span></strong>`
    : `<strong class="job-answer-total none" data-answer-total>Not calculated</strong>`;
  const completeness = summary.completeness || {};
  const reading = summary.reading === true;
  const note = reading ? answer.note || "" : answer.not_ready_reason || answer.note || completeness.text || "";
  const todos = listedTodos(summary);
  const recalc = (summary.todos || []).find(todo => todo.kind === "update_load" && todo.actions?.some(action => action.type === "recalculate"));
  const recalcAction = recalc?.actions.find(action => action.type === "recalculate");
  const filter = getSummaryFilter(projectId);
  const when = [answer.month, hourText(answer.hour)].filter(Boolean).join(" ");
  // Saved-result context stays available without adding a second explanation to the strip.
  const facts = [hasTotal && when ? `Peak ${when}` : "", hasTotal && answer.suggested_system ? `Suggested system: ${answer.suggested_system}` : ""].filter(Boolean);
  return `<div class="job-answer" data-answer-state="${escapeHtml(state)}">
    <div class="job-answer-figure"><span class="job-sr-only">${escapeHtml(answer.headline || "Cooling load")}</span>${figure}
      ${hasTotal ? labelBadge(summary.result_label) : ""}
      ${facts.length ? `<details class="job-answer-context"><summary>Saved result</summary><span class="job-answer-facts">${escapeHtml(facts.join(" · "))}${answer.rooms_found != null && answer.rooms_counted != null ? `<span data-rooms-counted>${roomsCountedText(answer.state, Number(answer.rooms_found), Number(answer.rooms_counted))}</span>` : ""}</span></details>` : ""}
    </div>
    <div class="job-answer-status"><p><span class="job-answer-badge ${tone}" data-answer-badge>${escapeHtml(badge)}</span>${!sizing && completeness.level === "partial" ? ' <span class="job-answer-badge warn" data-completeness>Partial</span>' : !sizing && completeness.level === "complete" ? ' <span class="job-answer-badge ok" data-completeness>Complete</span>' : ""}</p>
      <p class="job-answer-note" data-answer-note>${escapeHtml(note)}</p>
      ${updating ? '<p class="job-answer-note" data-view-updating role="status">Saving the new figures…</p>' : ""}
    </div>
    <div class="job-coverage" data-coverage aria-label="What the load includes">${(reading ? [] : summary.coverage || []).map(cell => `<button type="button" class="job-coverage-cell ${escapeHtml(cell.tone)}" title="${escapeHtml(cell.text)}" data-filter="${escapeHtml(cell.key)}" aria-pressed="${cell.key === filter}"><span class="job-coverage-label">${escapeHtml(cell.label)}</span><span class="job-coverage-text"${cell.key === "rooms" ? " data-rooms-counted" : ""}>${escapeHtml(cell.text)}</span></button>`).join("")}</div>
    ${reading ? "" : !review ? `<div class="job-answer-actions">${todos.length ? `<button type="button" class="job-button secondary" data-todo-toggle aria-controls="job-todo-list" aria-expanded="false">${todos.length} thing${todos.length === 1 ? "" : "s"} to check</button>` : '<span class="job-answer-done" data-todo-none>Nothing left to check</span>'}</div>` : !todos.length ? '<span class="job-sr-only" data-todo-none>Nothing left to check</span>' : ""}
    ${keptCount(projectId) ? keptBar(projectId) : recalcAction ? `<div class="job-save-bar" data-save-bar><p><strong>${escapeHtml(recalc.title)}</strong> Saved changes are kept; the load hasn't been updated yet.</p><div>${actionButton(recalcAction, recalc, "primary")}<p data-todo-message role="status"></p></div></div>` : ""}
  </div>`;
}

function actionButton(action, todo, style = "secondary") {
  return `<button type="button" class="job-button ${style === "primary" ? "" : "secondary"} job-todo-act" data-action="${escapeHtml(action.type)}" data-todo-id="${escapeHtml(todo.id)}"${action.value !== undefined ? ` data-value="${escapeHtml(String(action.value))}"` : ""}>${escapeHtml(action.label || "Fix")}</button>`;
}

// The site address and weather location, answered on the spot (Review, PR D): the fields the item asks about only.
function siteControls(action, todo) {
  const address = action.address !== undefined
    ? `<label class="job-todo-site-field"><span>Address</span><input type="text" maxlength="300" autocomplete="street-address" data-input="address" value="${escapeHtml(action.address || "")}"></label>`
    : "";
  const weather = action.weather !== undefined
    ? `<label class="job-todo-site-field"><span>Weather</span><select data-input="weather">${(action.weather_locations || []).includes(action.weather) ? "" : '<option value="" selected>Choose a location</option>'}${(action.weather_locations || [])
        .map((name) => `<option value="${escapeHtml(name)}"${name === action.weather ? " selected" : ""}>${escapeHtml(name)}${name === action.weather ? " · picked by Archie" : ""}</option>`)
        .join("")}</select></label>`
    : "";
  return `<div class="job-todo-site">${address}${weather}<div class="job-todo-site-confirm">${actionButton(action, todo, "primary")}</div></div>`;
}

export function actionControls(todo, projectId, uses) {
  const room = todo.room || {};
  return (todo.actions || [])
    .map((action) => {
      if (action.type === "area")
        return `<span class="job-todo-field"><label><span class="job-sr-only">Area of ${escapeHtml(room.name || "the room")} in m²</span><input type="number" inputmode="decimal" min="0.5" step="0.1" data-input="area" placeholder="m²"${Number(room.area_m2) > 0 ? ` value="${Number(room.area_m2)}"` : ""}></label><span>m²</span>${actionButton(action, todo)}</span>`;
      if (action.type === "rename")
        return `<details class="job-todo-more"><summary>${escapeHtml(action.label || "Rename")}</summary><span class="job-todo-field"><label><span class="job-sr-only">New name for ${escapeHtml(room.name || "the room")}</span><input type="text" maxlength="80" data-input="name" value="${escapeHtml(room.name || "")}"></label>${actionButton({ ...action, label: "Save name" }, todo)}</span></details>`;
      if (action.type === "use")
        return `<details class="job-todo-more"><summary>${escapeHtml(action.label || "Change use")}</summary><span class="job-todo-field"><label><span class="job-sr-only">Use of ${escapeHtml(room.name || "the room")}</span><select data-input="use">${Object.entries(uses || {})
          .map(([id, label]) => `<option value="${escapeHtml(id)}"${id === room.use_id ? " selected" : ""}>${escapeHtml(label)}</option>`)
          .join("")}</select></label>${actionButton({ ...action, label: "Save use" }, todo)}</span></details>`;
      if (action.type === "link") {
        const step = action.step || todo.step || "drawings";
        const roomPath = step === "rooms" && room.room_id ? `/${encodeURIComponent(room.room_id)}` : "";
        return `<a class="job-todo-link" href="#/job/${encodeURIComponent(projectId)}/${encodeURIComponent(step)}${roomPath}">${escapeHtml(action.label || "Open")}</a>`;
      }
      if (action.type === "site") return siteControls(action, todo);
      if (action.type === "recalculate") return "";
      return actionButton(action, todo);
    })
    .join("");
}

function todoItem(todo, projectId, uses, index) {
  const impact = todo.impact && Number.isFinite(Number(todo.impact.kw)) ? `<span class="job-todo-impact" data-todo-impact>${escapeHtml(todo.impact.text || `${fmt(todo.impact.kw)} kW`)}</span>` : "";
  return `<li class="job-todo ${escapeHtml(todo.severity || "check")}" data-todo="${escapeHtml(todo.id)}" data-todo-kind="${escapeHtml(todo.kind || "")}"${index >= SHOWN ? " data-todo-extra hidden" : ""}>
    <span class="job-todo-severity">${escapeHtml(SEVERITY[todo.severity] || "Check")}</span>
    <div class="job-todo-body">
      <p class="job-todo-title"><strong>${escapeHtml(todo.title || "")}</strong>${impact}</p>
      ${todo.detail ? `<p class="job-todo-detail">${escapeHtml(todo.detail)}</p>` : ""}
      <div class="job-todo-actions">${actionControls(todo, projectId, uses)}</div>
      <p class="job-todo-message" data-todo-message role="status"></p>
    </div>
  </li>`;
}

// The to-dos shown in the list: an update with a recalculate button is the card's own button instead.
export function listedTodos(summary) {
  return (summary.todos || []).filter((todo) => todo.kind !== "update_load" || !(todo.actions || []).some((a) => a.type === "recalculate"));
}

function todoList(summary, projectId) {
  const todos = listedTodos(summary);
  if (!todos.length) return "";
  const more = todos.length - SHOWN;
  return `<div class="job-todos" id="job-todo-list" data-todo-list hidden>
    <h2>To do, most important first</h2>
    <ol>${todos.map((todo, index) => todoItem(todo, projectId, summary.uses, index)).join("")}</ol>
    ${more > 0 ? `<button type="button" class="job-button secondary" data-todo-more>Show ${more} more</button>` : ""}
  </div>`;
}

export function summaryHtml(summary, projectId) {
  return `${answerCard(summary, projectId)}${onReview() ? "" : todoList(summary, projectId)}`;
}

async function runCalculationWithNote(projectId, phase, message) {
  return runCalculationAndWait(projectId, phase, "To-do list", () => {
    message.textContent = "Updating the load… this takes about half a minute.";
  });
}

function refreshPage() {
  window.dispatchEvent(new HashChangeEvent("hashchange"));
}

const pendingActions = new Set();
export async function act(button, summary, projectId, host) {
  const todo = (summary.todos || []).find((row) => row.id === button.dataset.todoId);
  if (!todo) return;
  const type = button.dataset.action;
  const action = (todo.actions || []).find((row) => row.type === type) || {};
  if (button.disabled || pendingActions.has(projectId)) return;
  const item = button.closest("[data-todo], [data-save-bar]") || host;
  const message = item.querySelector("[data-todo-message]") || host.querySelector("[data-answer-note]");
  const roomId = todo.room?.room_id;
  let change = null;
  if (type === "area") {
    const value = Number(item.querySelector('[data-input="area"]')?.value);
    if (!Number.isFinite(value) || value <= 0) {
      message.textContent = "Type the area in m² first.";
      return;
    }
    change = { room_id: roomId, area_m2: value };
  } else if (type === "cooled") {
    change = { room_id: roomId, cooled: button.dataset.value === "true" };
  } else if (type === "use") {
    change = { room_id: roomId, use: item.querySelector('[data-input="use"]')?.value };
  } else if (type === "rename") {
    const name = item.querySelector('[data-input="name"]')?.value.trim();
    if (!name) {
      message.textContent = "Type a name first.";
      return;
    }
    change = { room_id: roomId, name };
  }
  let setup = null;
  if (type === "site") {
    setup = { project_id: projectId };
    const address = item.querySelector('[data-input="address"]');
    if (address) {
      const typed = address.value.trim();
      if (!typed) {
        message.textContent = "Type the site address first.";
        return;
      }
      Object.assign(setup, { address: typed, address_confirmed: true });
    }
    const weather = item.querySelector('[data-input="weather"]');
    if (weather && !weather.value) {
      // A pick that isn't on the list starts on "Choose a location": never save another location by default.
      message.textContent = "Choose the weather location first.";
      return;
    }
    if (weather) setup.weather_location = weather.value;
    setup.edited_by = "To-do list";
  }
  const join = type === "join" ? { action: "join", room_ids: action.room_ids || [], name: action.name } : null;
  if (change || setup || join) {
    // Kept on the page until Apply changes (user, 19 Dec 2026): no request, and no load update, per answer.
    keptFor(projectId).set(`${todo.id}|${type}`, { todoId: todo.id, change, setup, join, phase: action.phase, inputs: typedInputs(item) });
    if (message) message.textContent = "Changed, not applied yet.";
    showKept(projectId);
    return;
  }
  if (type === "recalculate" && keptCount(projectId)) return applyKept(projectId);
  pendingActions.add(projectId);
  host.querySelectorAll(".job-todo-act").forEach((control) => (control.disabled = true));
  try {
    if (type === "retry") {
      await sendJson(action.endpoint, { project_id: projectId, ...(action.body || {}) });
      message.textContent = "Started again. It keeps going if you leave this page.";
      flash = { projectId, text: message.textContent };
    } else if (type === "recalculate") {
      message.textContent = "Updating the load…";
      const fresh = await runCalculationWithNote(projectId, action.phase || "full", message);
      message.textContent = fresh ? "The load is up to date." : STILL_SAVING;
      flash = { projectId, text: message.textContent };
    }
    refreshPage();
  } catch (error) {
    message.textContent = error.message;
    message.setAttribute("role", "alert");
  } finally {
    pendingActions.delete(projectId);
    host.querySelectorAll(".job-todo-act").forEach((control) => (control.disabled = false));
  }
}

// Answers kept on the page, by job, until Apply changes: { todoId, change | setup | join, phase, inputs }. They live in
// this tab only; leaving the job or closing the tab asks first.
const kept = new Map();
function keptFor(projectId) {
  if (!kept.has(projectId)) kept.set(projectId, new Map());
  return kept.get(projectId);
}
function keptCount(projectId) {
  return kept.get(projectId)?.size || 0;
}
function keptBar(projectId) {
  const count = keptCount(projectId);
  return `<div class="job-save-bar" data-save-bar data-apply-bar data-project="${escapeHtml(projectId)}"><p><strong data-apply-count>${count} change${count === 1 ? "" : "s"} not applied</strong> Your answers are kept on this page until you apply them.</p><div><button type="button" class="job-button" data-apply>Apply changes</button> <button type="button" class="job-button secondary" data-apply-undo>Undo all</button><p data-todo-message data-apply-note role="status"></p></div></div>`;
}
const INPUTS = ["area", "name", "use", "address", "weather"];
function typedInputs(item) {
  return Object.fromEntries(INPUTS.map(name => [name, item.querySelector(`[data-input="${name}"]`)?.value]).filter(([, value]) => value !== undefined));
}
// A Rooms-step change (name, area_m2, use, ceiling_height_mm) kept for Apply changes, like an answer to a question: one
// entry per room and field, so changing a field again replaces it (user, 19 Dec 2026: every change applied in one go).
export function keepRoomChange(projectId, roomId, fields) {
  const answers = keptFor(projectId);
  for (const [field, value] of Object.entries(fields))
    answers.set(`room:${roomId}|${field}`, { todoId: null, change: { room_id: roomId, [field]: value }, inputs: {} });
  showKept(projectId);
}
// A room's walls and roof (the Rooms step's "Change a wall or the roof"), kept for Apply changes: the whole
// classification of the room's trace, so changing it again replaces it.
export function keepEnvelopeChange(projectId, roomId, envelope) {
  keptFor(projectId).set(`room:${roomId}|envelope`, { todoId: null, envelope, inputs: {} });
  showKept(projectId);
}
export function keptEnvelope(projectId, roomId) {
  return kept.get(projectId)?.get(`room:${roomId}|envelope`)?.envelope || null;
}

// A room's typed wall lengths and window sizes, kept for Apply changes: { wall_lengths: [...], window_sizes: [...] } as
// the quick-fix save takes them; changing them again replaces them.
export function keepSizeChange(projectId, roomId, sizes) {
  const answers = keptFor(projectId);
  if (sizes.wall_lengths.length || sizes.window_sizes.length) answers.set(`room:${roomId}|sizes`, { todoId: null, sizes, inputs: {} });
  else answers.delete(`room:${roomId}|sizes`);
  showKept(projectId);
}
export function keptSizes(projectId, roomId) {
  return kept.get(projectId)?.get(`room:${roomId}|sizes`)?.sizes || null;
}

// The Rooms-step changes kept for one room: { field: value }.
export function keptRoomFields(projectId, roomId) {
  const fields = {};
  for (const [key, entry] of kept.get(projectId) || []) {
    if (key.startsWith(`room:${roomId}|`) && entry.change) Object.assign(fields, entry.change);
  }
  delete fields.room_id;
  return fields;
}

// Marks each card with a kept answer, puts its typed value back after the page is drawn again, and redraws the bar.
function showKept(projectId) {
  for (const entry of keptFor(projectId).values()) {
    if (entry.todoId == null) continue;
    document.querySelectorAll(`[data-todo="${String(entry.todoId).replace(/["\\]/g, "\\$&")}"]`).forEach(card => {
      card.dataset.kept = "";
      for (const [name, value] of Object.entries(entry.inputs || {})) {
        const input = card.querySelector(`[data-input="${name}"]`);
        if (input && input.value !== value) input.value = value;
      }
      const message = card.querySelector("[data-todo-message]");
      if (message) message.textContent = "Changed, not applied yet.";
    });
  }
  const host = document.querySelector("[data-job-summary]");
  const answer = host?.querySelector(".job-answer");
  if (!answer || lastShown.projectId !== projectId || !lastShown.summary) {
    // No summary on the page (still loading, or it couldn't load): the bar stands on its own, so kept changes can be
    // applied.
    if (!host) return;
    host.querySelector("[data-save-bar]")?.remove();
    if (keptCount(projectId)) host.insertAdjacentHTML("beforeend", keptBar(projectId));
    host.hidden = false;
    host.closest("main")?.classList.toggle("job-has-save-bar", Boolean(host.querySelector("[data-save-bar]")));
    return;
  }
  const note = answer.querySelector("[data-apply-note]")?.textContent || "";
  answer.querySelector("[data-save-bar]")?.remove();
  const html = answerCard(lastShown.summary, projectId);
  const bar = new DOMParser().parseFromString(html, "text/html").querySelector("[data-save-bar]");
  if (bar) {
    answer.append(document.importNode(bar, true));
    if (note) answer.querySelector("[data-apply-note]").textContent = note;
  }
  host.closest("main")?.classList.toggle("job-has-save-bar", Boolean(bar));
  sizeWorkspace(host);
}

// The load update after saved answers: the phase as the job stands now (full when it has a full result), asked again
// when the server hands back a run that started before the save. Returns the sentence to show.
async function updateLoad(projectId, fallbackPhase, message, namesOnly = false) {
  const note = () => { message.textContent = "Updating the load… this takes about half a minute."; };
  // The phase as the job stands now, not when the card was drawn: full when the job has a full result, even an out
  // of date one (job_progress results_ready, the flags the out-of-date item's own phase follows); this holds
  // while another run is going, when the summary has no out-of-date item to ask.
  const now = await getJson(`/api/job-status?project_id=${encodeURIComponent(projectId)}`).catch(() => null);
  // A new name on a job with no load yet changes nothing to work out (as on Quick fixes: fix.js updateLoadAfterFixes).
  if (namesOnly && now && !(now.results_ready || now.phase2_complete || now.phase1_complete || now.result_exists)) return "Saved.";
  let needed = now ? (now.results_ready || now.phase2_complete ? "full" : "phase1_base_room") : fallbackPhase || "full";
  let run = await runCalculation(projectId, needed, "To-do list", note);
  // Only a run the server starts for this request has read the saved answers. It hands back a run already going
  // instead, whatever that run's phase (job_runner: deduplicated), so ask again once that one is done: full when
  // any run handed back was full, at most three times.
  for (let tries = 1; run.deduplicated && tries < 3; tries++) {
    if ([run.reusedPhase, run.phase].includes("full")) needed = "full";
    run = await runCalculation(projectId, needed, "To-do list", note);
  }
  const fresh = !run.deduplicated && await waitForFreshView(projectId);
  if (run.deduplicated) return "Saved. Another update was running, so press Update the load once it has finished.";
  // Another save (another tab, Job details) while this run went makes the load out of date again.
  if (fresh && fresh.answer?.state === "stale") return "Saved, but the job changed again while it updated: press Update the load.";
  return fresh ? "Saved, and the load is up to date." : STILL_SAVING;
}

// Apply changes: every room answer in one quick-fix request (all checked before any is saved), then joins, then the
// site, then one load update. A refused request keeps the answers not yet saved.
async function applyKept(projectId) {
  const answers = keptFor(projectId);
  const bar = () => document.querySelector("[data-apply-bar]");
  const say = (text, alert = false) => {
    const note = bar()?.querySelector("[data-apply-note]");
    if (!note) return;
    note.textContent = text;
    note.setAttribute("role", alert ? "alert" : "status");
  };
  if (!answers.size) return;
  // The page can be drawn again while an Apply is still updating the load: say so, rather than do nothing.
  if (pendingActions.has(projectId)) return say("Still applying your last changes. Apply these once the load has updated.");
  const controls = () => document.querySelectorAll("[data-apply], [data-apply-undo], .job-todo-act");
  pendingActions.add(projectId);
  controls().forEach(control => (control.disabled = true));
  const entries = [...answers.entries()];
  const said = [];
  let savedAny = false;
  try {
    say("Saving your answers…");
    const rooms = new Map();
    for (const [, entry] of entries) {
      if (!entry.change) continue;
      const { room_id, ...fields } = entry.change;
      rooms.set(room_id, { ...(rooms.get(room_id) || { room_id }), ...fields });
    }
    // Typed wall lengths and window sizes go in the same save, before joins: they're kept by the traces a join replaces.
    const sized = entries.filter(([, entry]) => entry.sizes);
    if (rooms.size || sized.length) {
      // Recorded as who made the change: the Rooms step's edits are the job workspace's, not answers to the to-do list.
      const reviewer = entries.some(([key]) => key.startsWith("room:")) ? "Job workspace" : "To-do list";
      const saved = await sendJson("/api/quick-fix", { project_id: projectId, rooms: [...rooms.values()], reviewer,
        ...(sized.length ? { wall_lengths: sized.flatMap(([, entry]) => entry.sizes.wall_lengths),
                             window_sizes: sized.flatMap(([, entry]) => entry.sizes.window_sizes) } : {}) });
      said.push(...(saved.applied || []));
      entries.filter(([, entry]) => entry.change || entry.sizes).forEach(([key]) => answers.delete(key));
      savedAny = true;
    }
    // Walls and roof before joins: a join replaces the traces they are saved on.
    for (const [key, entry] of entries.filter(([, row]) => row.envelope)) {
      await sendJson("/api/reviewer-room-geometry", { project_id: projectId, ...entry.envelope });
      answers.delete(key);
      savedAny = true;
    }
    for (const [key, entry] of entries.filter(([, row]) => row.join)) {
      const saved = await sendJson("/api/room-join", { project_id: projectId, ...entry.join, reviewer: "To-do list" });
      said.push(...(saved.applied || []));
      answers.delete(key);
      savedAny = true;
    }
    const sites = entries.filter(([, entry]) => entry.setup);
    if (sites.length) {
      await sendJson("/api/job-setup", Object.assign({}, ...sites.map(([, entry]) => entry.setup)));
      sites.forEach(([key]) => answers.delete(key));
      savedAny = true;
    }
  } catch (error) {
    pendingActions.delete(projectId);
    showKept(projectId);
    say(savedAny ? `Some answers were saved; the rest weren't: ${error.message}` : error.message, true);
    controls().forEach(control => (control.disabled = false));
    if (!keptCount(projectId)) refreshPage();
    return;
  }
  try {
    say("Saved. Updating the load…");
    const phase = entries.map(([, entry]) => entry.phase).find(Boolean);
    const namesOnly = entries.every(([, entry]) => entry.change && !entry.join && !entry.setup
      && Object.keys(entry.change).every(field => field === "room_id" || field === "name"));
    const text = await updateLoad(projectId, phase, { set textContent(value) { say(value); } }, namesOnly);
    flash = { projectId, text: [...said, text].join(" ") };
  } catch (error) {
    flash = { projectId, text: `Saved, but the load didn't update: ${error.message} Press Update the load to try again.` };
  } finally {
    pendingActions.delete(projectId);
  }
  refreshPage();
}

export function discardKept(projectId) {
  kept.delete(projectId);
  refreshPage();
}

// Set up once, where there is a page (the module is also read by Node tests).
if (typeof document !== "undefined") {
  document.addEventListener("click", event => {
    const button = event.target.closest("[data-apply], [data-apply-undo]");
    if (!button) return;
    const projectId = button.closest("[data-apply-bar]")?.dataset.project;
    if (!projectId || button.disabled) return;
    if (button.matches("[data-apply]")) applyKept(projectId);
    else discardKept(projectId);
  });
  // Leaving the job, or closing the tab, with answers not applied asks first; moving between this job's steps keeps them.
  const keptAnywhere = () => [...kept.values()].some(answers => answers.size);
  window.addEventListener("beforeunload", event => {
    if (keptAnywhere()) { event.preventDefault(); event.returnValue = ""; }
  });
  document.addEventListener("click", event => {
    const link = event.target.closest("a[href]");
    if (!link || !keptAnywhere()) return;
    const href = link.getAttribute("href") || "";
    const leaving = [...kept.entries()].filter(([projectId, answers]) => answers.size && !href.startsWith(`#/job/${encodeURIComponent(projectId)}/`));
    if (!leaving.length) return;
    if (!window.confirm("Leave without applying your changes? They will be lost.")) {
      event.preventDefault();
      event.stopImmediatePropagation();
      return;
    }
    leaving.forEach(([projectId]) => kept.delete(projectId));
  }, true);
}

const boundActions = new WeakMap();
export function bindSummaryActions(host, summary, projectId) {
  if (!host) return;
  const bound = boundActions.has(host);
  boundActions.set(host, { summary, projectId });
  showKept(projectId);
  if (pendingActions.has(projectId)) host.querySelectorAll(".job-todo-act").forEach(control => { control.disabled = true; });
  if (bound) return;
  host.addEventListener("click", event => {
    const button = event.target.closest(".job-todo-act");
    if (!button || !host.contains(button)) return;
    const current = boundActions.get(host);
    act(button, current.summary, current.projectId, host);
  });
}
function bind(host, summary, projectId) {
  const list = host.querySelector("[data-todo-list]");
  const toggle = host.querySelector("[data-todo-toggle]");
  const key = `toki-todos-open:${projectId}`;
  const setOpen = (open) => {
    if (!list || !toggle) return;
    list.hidden = !open;
    toggle.setAttribute("aria-expanded", String(open));
    toggle.textContent = open ? "Hide the list" : `${list.querySelectorAll("[data-todo]").length} thing${list.querySelectorAll("[data-todo]").length === 1 ? "" : "s"} to check`;
  };
  setOpen(storageGet(key) === "1");
  toggle?.addEventListener("click", () => {
    const open = list.hidden;
    setOpen(open);
    storageSet(key, open ? "1" : "0");
  });
  host.querySelector("[data-todo-more]")?.addEventListener("click", (event) => {
    host.querySelectorAll("[data-todo-extra]").forEach((row) => (row.hidden = false));
    event.currentTarget.remove();
  });
  bindSummaryActions(host, summary, projectId);
  host.querySelectorAll("[data-coverage] [data-filter]").forEach(cell => cell.addEventListener("click", () => {
    const filter = getSummaryFilter(projectId) === cell.dataset.filter ? "" : cell.dataset.filter;
    setSummaryFilter(projectId, filter);
    if (!document.querySelector("[data-review-desk]")) navigate(projectId, "rooms");
  }));
}

// Fills the page's [data-job-summary] slot. isCurrent() is false once another screen has been drawn.
// An out-of-date load hides each room's kW, so its count would read "0 of 14" though nothing was lost.
function roomsCountedText(state, found, counted, allWord = false) {
  if (state === "stale") return found === 1 ? "1 cooled room · update the load to count it" : `${found} cooled rooms · update the load to count them`;
  if (allWord && counted === found) return `All ${found} cooled rooms counted`;
  return `${counted} of ${found} cooled rooms counted`;
}

// The room count every screen shows comes from here, so the summary card, Rooms and Results always agree
// (2026-11-24: one job read "16 of 21", "5 rooms" and "3 rooms" on three screens).
export function fillCounts(summary, projectId) {
  const answer = summary.answer || {};
  const found = answer.rooms_found == null ? NaN : Number(answer.rooms_found);
  const counted = answer.rooms_counted == null ? NaN : Number(answer.rooms_counted);
  const missing = answer.rooms_not_counted || [];
  document.querySelectorAll("[data-rooms-counted]").forEach((node) => {
    if (node.closest("[data-coverage]")) return;
    if (Number.isFinite(found) && Number.isFinite(counted) && found > 0)
      node.textContent = roomsCountedText(answer.state, found, counted, true);
  });
  document.querySelectorAll("[data-uncounted]").forEach((panel) => {
    if (!missing.length) {
      panel.hidden = true;
      panel.innerHTML = "";
      return;
    }
    const groups = new Map();
    missing.forEach((room) => {
      const rooms = groups.get(room.reason) || [];
      rooms.push(room);
      groups.set(room.reason, rooms);
    });
    panel.innerHTML = `<h2>${missing.length} of ${Number.isFinite(found) ? found : "unknown"} cooled ${found === 1 ? "room isn't" : "rooms aren't"} counted yet</h2>
      ${[...groups].sort((a, b) => b[1].length - a[1].length).map(([reason, rooms]) => `<div data-uncounted-group>
        <p data-uncounted-line>${rooms.length} ${rooms.length === 1 ? "room isn't" : "rooms aren't"} counted: ${escapeHtml(reason)}</p>
        <details><summary>Show the rooms</summary><ul>${rooms.map((room) => `<li><a href="#/job/${encodeURIComponent(projectId)}/rooms/${encodeURIComponent(room.room_id)}">${escapeHtml(room.name)}</a></li>`).join("")}</ul></details>
      </div>`).join("")}`;
    panel.hidden = false;
  });
}

let layoutObserver;
function sizeWorkspace(host) {
  layoutObserver?.disconnect();
  const main = host.closest("main");
  const measure = () => {
    if (!host.isConnected) { layoutObserver?.disconnect(); return; }
    const bar = host.querySelector("[data-save-bar]");
    main.style.setProperty("--job-save-height", `${bar?.getBoundingClientRect().height || 0}px`);
    const desk = main.querySelector("[data-review-desk]");
    if (desk) main.style.setProperty("--job-desk-top", `${desk.getBoundingClientRect().top + window.scrollY}px`);
  };
  layoutObserver = new ResizeObserver(measure);
  layoutObserver.observe(host);
  const header = document.querySelector(".job-header");
  if (header) layoutObserver.observe(header);
  const bar = host.querySelector("[data-save-bar]");
  if (bar) layoutObserver.observe(bar);
  measure();
}

export async function loadJobSummary(projectId, isCurrent = () => true) {
  const host = document.querySelector("[data-job-summary]");
  if (!host) return;
  const todoSlot = document.querySelector("[data-todo-slot]");
  const show = (cached, saved = "") => {
    host.innerHTML = saved + cached.html + (todoSlot ? "" : cached.todos);
    if (todoSlot) todoSlot.innerHTML = cached.todos;
    host.hidden = false;
    bind(todoSlot ? host.parentElement : host, cached.summary, projectId);
    updateFrameSummary(cached.summary, projectId);
    const main = host.closest("main");
    main?.classList.toggle("job-has-save-bar", Boolean(host.querySelector("[data-save-bar]")));
    window.dispatchEvent(new CustomEvent("archie:summary", { detail: cached.summary }));
    fillCounts(cached.summary, projectId);
    sizeWorkspace(host);
  };
  if (lastShown.projectId === projectId && lastShown.html && !host.innerHTML) {
    show({ ...lastShown, html: answerCard(lastShown.summary, projectId), todos: onReview() ? "" : todoList(lastShown.summary, projectId) });
  }
  try {
    const summary = await getJson(`/api/job-summary${query(projectId)}`);
    if (!isCurrent() || !host.isConnected) return;
    // Said once: not again beside the flash line that already says the figures are still being saved.
    const savingSaid = flash.projectId === projectId && /saving the new figures/i.test(flash.text);
    const html = answerCard(summary, projectId, onReview(), Boolean(summary.view_updating) && !savingSaid);
    const todos = onReview() ? "" : todoList(summary, projectId);
    const saved = flash.projectId === projectId && flash.text
      ? `<p class="job-summary-flash" data-summary-flash role="status">${escapeHtml(flash.text)}</p>` : "";
    flash = { projectId: "", text: "" };
    lastShown = { projectId, html, todos, summary };
    show(lastShown, saved);
  } catch (error) {
    if (!isCurrent() || !host.isConnected) return;
    if (todoSlot) todoSlot.innerHTML = "";
    host.hidden = false;
    // Changes kept on the page can still be applied without the summary: Apply only saves and updates the load.
    const saved = flash.projectId === projectId && flash.text
      ? `<p class="job-summary-flash" data-summary-flash role="status">${escapeHtml(flash.text)}</p>` : "";
    flash = { projectId: "", text: "" };
    host.innerHTML = `${saved}<p class="job-answer-note">The summary couldn't load: ${escapeHtml(error.message)}</p>${keptCount(projectId) ? keptBar(projectId) : ""}`;
    host.closest("main")?.classList.toggle("job-has-save-bar", Boolean(host.querySelector("[data-save-bar]")));
    // Readiness isn't known, so nothing may still look ready from an earlier summary (Codex review, 12 Dec 2026).
    lastShown = { projectId: "", html: "", todos: "", summary: null };
    updateFrameSummary({ answer: { ready_for_sizing: false, not_ready_reason: `Readiness couldn't be checked: ${error.message}` }, todos: [] }, projectId);
    window.dispatchEvent(new CustomEvent("archie:summary-error", { detail: error.message }));
  }
}
