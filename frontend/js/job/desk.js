import { getJson, escapeHtml, navigate, fmt } from "./api.js";
import { renderPage } from "./plan.js";
import { joinPanel, joinCandidates, bindJoins } from "./joins.js";
import { roomTable, roomDetails, bindRoomActions, resultEvidence, needsYou, bindAreaForms } from "./rooms.js";
import { actionControls, bindSummaryActions, COVERAGE_KINDS, getLastSummary, getSummaryFilter, setSummaryFilter, listedTodos, fillCounts } from "./summary.js";

const query = projectId => `?project_id=${encodeURIComponent(projectId)}`;
const notCooled = room => room.included === false || room.cooled === false || ["not_cooled", "sized_separately", "left_out"].includes(room.state);

function allRooms(plan, selected = {}) {
  const levels = new Map();
  for (const room of plan.rooms || []) {
    const level = room.level || "Floor plan";
    if (!levels.has(level)) levels.set(level, []);
    levels.get(level).push(room);
  }
  return [...levels].map(([level, rooms]) => {
    const cooled = rooms.filter(room => !notCooled(room));
    const other = rooms.filter(notCooled);
    return `<section class="job-desk-floor"><h2>${escapeHtml(level)}</h2>${cooled.length ? roomTable(cooled, selected) : ""}${other.length ? `<details class="job-not-cooled"><summary>${other.length} ${other.length === 1 ? "room" : "rooms"} not cooled on this floor</summary>${roomTable(other, selected)}</details>` : ""}</section>`;
  }).join("") || '<p class="job-muted">Rooms will appear as the drawing set is read.</p>';
}


function questionDrafts(pane) {
  return [...pane.querySelectorAll("[data-todo]")].map(item => ({
    id: item.dataset.todo,
    inputs: [...item.querySelectorAll("[data-input]")].map(input => ({
      key: input.dataset.input, value: input.value,
      dirty: input.tagName === "SELECT" ? [...input.options].some(option => option.selected !== option.defaultSelected) : input.value !== input.defaultValue,
      focused: input === document.activeElement, start: input.selectionStart, end: input.selectionEnd,
    })),
    details: [...item.querySelectorAll("details")].map(details => details.open),
    message: item.querySelector("[data-todo-message]")?.textContent || "",
    role: item.querySelector("[data-todo-message]")?.getAttribute("role"),
  }));
}
function restoreQuestionDrafts(pane, drafts) {
  for (const draft of drafts) {
    const item = [...pane.querySelectorAll("[data-todo]")].find(item => item.dataset.todo === draft.id);
    if (!item) continue;
    item.querySelectorAll("details").forEach((details, index) => { details.open = draft.details[index] || false; });
    for (const saved of draft.inputs) {
      const input = [...item.querySelectorAll("[data-input]")].find(input => input.dataset.input === saved.key);
      if (!input) continue;
      if (saved.dirty) input.value = saved.value;
      if (saved.focused) {
        input.focus({ preventScroll: true });
        if (saved.start != null) input.setSelectionRange(saved.start, saved.end);
      }
    }
    if (draft.message) {
      const message = item.querySelector("[data-todo-message]");
      message.textContent = draft.message;
      if (draft.role) message.setAttribute("role", draft.role);
    }
  }
}

function questions(summary, projectId, plan) {
  const rooms = plan.rooms || [];
  if (!summary) return '<p class="job-muted" role="status">Loading the questions…</p>';
  const filter = getSummaryFilter(projectId);
  const hasUpdate = summary.todos?.some(todo => todo.kind === "update_load" && todo.actions?.some(action => action.type === "recalculate"));
  // The join panel above the questions asks the same "are these one room?" for split pieces: not asked twice.
  const joinsAsked = !filter || filter === "names" ? joinCandidates(plan).length > 0 : false;
  // Only a room that is already worked out waits on the update; one that still needs an answer stays a question.
  const waiting = todo => hasUpdate && todo.kind === "room_not_counted" && rooms.find(room => room.room_id === todo.room?.room_id)?.state === "done";
  const todos = listedTodos(summary).filter(todo => !waiting(todo) && !(joinsAsked && todo.kind === "split_room"));
  const visible = filter ? todos.filter(todo => COVERAGE_KINDS[filter].includes(todo.kind)) : todos;
  const folded = !filter || filter === "rooms" ? summary.todos.filter(waiting).length : 0;
  const mentioned = new Set((summary.todos || []).flatMap(todo => [todo.room?.room_id, ...(todo.actions || []).flatMap(action => action.room_ids || [])]).filter(Boolean));
  const peopleLink = filter === "people" ? `<p class="job-desk-tools">${plan.status?.phase1_complete ? `<a href="#/job/${encodeURIComponent(projectId)}/operating">Review people and equipment</a>` : "People and equipment are available once the building load is calculated."}</p>` : "";
  const done = rooms.filter(room => !notCooled(room) && room.state === "done" && !mentioned.has(room.room_id));
  return `<div class="job-question-heading"><h2>${visible.length ? `${visible.length} thing${visible.length === 1 ? "" : "s"} to check` : "Nothing to check"}</h2><p class="job-muted">Biggest effect on the load first.</p>${filter ? `<p class="job-desk-filter">${escapeHtml(summary.coverage?.find(cell => cell.key === filter)?.label || filter)} · <a href="#/job/${encodeURIComponent(projectId)}/rooms" data-show-all>Show all</a></p>` : ""}</div>
    ${peopleLink}
    ${!filter || filter === "names" ? joinPanel(plan) : ""}
    ${visible.map(todo => `<article class="item job-desk-question ${todo.severity === "blocks" ? "blocks" : "warn"}" data-todo="${escapeHtml(todo.id)}" data-todo-kind="${escapeHtml(todo.kind)}"${todo.room?.room_id ? ` data-question-room="${escapeHtml(todo.room.room_id)}"` : ""}>
      <h2>${todo.room?.room_id ? `<button type="button" class="job-question-select">${escapeHtml(todo.title)}</button>` : escapeHtml(todo.title)}</h2>
      ${todo.detail ? `<p class="job-todo-detail">${escapeHtml(todo.detail)}</p>` : ""}
      ${todo.impact?.kw != null && Number.isFinite(Number(todo.impact.kw)) ? `<p class="job-todo-impact" data-todo-impact>${escapeHtml(todo.impact.text || `${fmt(todo.impact.kw)} kW`)}</p>` : ""}
      <div class="job-todo-actions">${actionControls(todo, projectId, summary.uses)}</div><p class="job-todo-message" data-todo-message role="status"></p>
    </article>`).join("")}
    ${folded ? `<p class="job-folded-rooms">${folded} ${folded === 1 ? "room is" : "rooms are"} counted once the load is updated.</p>` : ""}
    ${resultEvidence(plan, hasUpdate && summary.answer?.rooms_not_counted?.length > 0)}
    <details class="job-desk-done"><summary>${done.length} ${done.length === 1 ? "room has" : "rooms have"} nothing to check</summary><ul>${done.map(room => `<li><a href="#/job/${encodeURIComponent(projectId)}/rooms/${encodeURIComponent(room.room_id)}">${escapeHtml(room.display_name || room.name)}</a></li>`).join("")}</ul></details>`;
}

export async function renderDesk(project, projectId, roomId = "") {
  const plan = await getJson(`/api/job-plan${query(projectId)}`);
  const status = plan.status || {};
  const model = !plan.room_use_options && (plan.rooms || []).some(room => room.state === "needs_use")
    ? await getJson(`/api/ai-preliminary-model${query(projectId)}&view=workspace`) : {};
  const uses = Object.entries(plan.room_use_options || model.room_scope?.uses || {}).filter(([id]) => id !== "not_a_room");
  const room = (plan.rooms || []).find(room => room.room_id === roomId);
  const pages = (plan.pages || []).filter(page => (plan.outlines || []).some(outline => outline.page === page.page && outline.points?.length >= 3));
  let pageNumber = (plan.outlines || []).find(outline => outline.room_id === roomId)?.page ?? pages[0]?.page;
  let selectedRoom = roomId;
  let view = "questions";
  let summary = getLastSummary(projectId);
  let summaryError = "";
  let editor = {};

  const drawing = () => {
    const page = pages.find(page => page.page === pageNumber);
    const askRooms = new Set((summary?.todos || []).map(todo => todo.room?.room_id).filter(Boolean));
    const source = page ? `From ${[page.drawing_number, page.title].filter(Boolean).join(" ") || `page ${page.page}`}. Scale ${page.declared_scale || "unknown"}.` : "The drawings have no room outlines yet.";
    return `<div class="job-desk-sheet-head">${pages.length > 1 ? `<div class="job-desk-tabs" role="tablist" aria-label="Floor">${pages.map(page => `<button type="button" role="tab" data-desk-floor="${page.page}" aria-selected="${page.page === pageNumber}">${escapeHtml(page.level_name || page.title || `Page ${page.page}`)}</button>`).join("")}</div>` : ""}<p class="job-desk-source" data-plan-source>${escapeHtml(source)}${page?.calibration_warning ? ` <span class="job-plan-calibration-warning">${escapeHtml(page.calibration_warning)}</span>` : ""}</p></div>
      <div class="job-desk-drawing">${page ? renderPage(plan, page, { selectedRoom, askRooms, windows: plan.windows || [], desk: true }) : '<p class="job-muted">No room outlines are available yet.</p>'}</div>
      <ul class="job-desk-legend" aria-label="Plan legend"><li><i></i>Read and checked</li><li><i class="ask"></i>Archie needs your eye</li><li><i class="not-cooled"></i>Not cooled</li><li><i class="missing"></i>Window in the schedule, not on a wall</li></ul>`;
  };
  const paneContent = () => roomId ? `<a class="job-back-questions" href="#/job/${encodeURIComponent(projectId)}/rooms">Back to questions</a>${room ? roomDetails(plan, room, status, uses, { ...editor, desk: true }) + resultEvidence(plan, summary?.todos?.some(todo => todo.kind === "update_load" && todo.actions?.some(action => action.type === "recalculate")) && summary?.answer?.rooms_not_counted?.length > 0) : '<p class="job-muted">This room is no longer in the saved room list.</p>'}`
    : `<div class="job-desk-tabs" role="tablist" aria-label="View"><button type="button" role="tab" data-desk-view="questions" aria-selected="${view === "questions"}">Questions</button><button type="button" role="tab" data-desk-view="rooms" aria-selected="${view === "rooms"}">All rooms</button></div>${view === "rooms" ? needsYou(plan, projectId) + allRooms(plan) + resultEvidence(plan) : summaryError ? `<p role="alert">The questions couldn't load: ${escapeHtml(summaryError)}</p>` : questions(summary, projectId, plan)}`;
  return {
    status, statusLine: null,
    content: `<div class="job-desk" data-review-desk><section class="job-desk-sheet job-room-plan" data-desk-plan aria-label="Drawing">${drawing()}</section><aside class="job-desk-pane" data-desk-pane aria-label="Things to check">${paneContent()}</aside></div>`,
    bind() {
      const desk = document.querySelector("[data-review-desk]");
      const left = desk.querySelector("[data-desk-plan]");
      const pane = desk.querySelector("[data-desk-pane]");
      const main = desk.closest("main");
      const lifecycle = new AbortController();
      const repaintPlan = () => { left.innerHTML = drawing(); };
      // Unsaved answers and areas, kept across summary refreshes and Questions/All rooms switches.
      const kept = new Map(), keptAreas = new Map();
      const keepDrafts = () => {
        for (const draft of questionDrafts(pane)) kept.set(draft.id, draft);
        pane.querySelectorAll(".job-area-need[data-room-id]").forEach(form => {
          const input = form.elements.area;
          if (input) keptAreas.set(form.dataset.roomId, { value: input.value, focused: input === document.activeElement });
        });
      };
      const restoreAreas = () => pane.querySelectorAll(".job-area-need[data-room-id]").forEach(form => {
        const saved = keptAreas.get(form.dataset.roomId), input = form.elements.area;
        if (!saved || !input) return;
        if (saved.value) input.value = saved.value;
        if (saved.focused) input.focus({ preventScroll: true });
      });
      const repaintPane = (preserveQuestions = false) => {
        if (preserveQuestions) keepDrafts();
        const scrollTop = pane.scrollTop;
        pane.innerHTML = paneContent();
        if (preserveQuestions) { restoreQuestionDrafts(pane, [...kept.values()]); restoreAreas(); }
        pane.scrollTop = preserveQuestions ? scrollTop : 0;
        if (summary) fillCounts(summary, projectId);
        bindJoins(projectId, () => window.dispatchEvent(new HashChangeEvent("hashchange")));
        if (!room) bindAreaForms(projectId, plan);
        if (room) bindRoomActions(projectId, room, plan, status, uses, {
          renderDetails(next) { editor = next; repaintPane(); },
        });
      };
      left.addEventListener("click", event => {
        const floor = event.target.closest("[data-desk-floor]");
        if (floor) {
          pageNumber = pages.find(page => String(page.page) === floor.dataset.deskFloor)?.page;
          repaintPlan();
          left.querySelector(`[data-desk-floor="${floor.dataset.deskFloor}"]`)?.focus();
        }
        const outline = event.target.closest("[data-room-id]");
        if (outline) navigate(projectId, "rooms", outline.dataset.roomId);
      });
      left.addEventListener("keydown", event => {
        if (["Enter", " "].includes(event.key) && event.target.matches("[data-room-id]")) { event.preventDefault(); navigate(projectId, "rooms", event.target.dataset.roomId); }
      });
      pane.addEventListener("click", event => {
        const tab = event.target.closest("[data-desk-view]");
        if (tab) { view = tab.dataset.deskView; repaintPane(true); pane.scrollTop = 0; pane.querySelector(`[data-desk-view="${view}"]`)?.focus(); return; }
        if (event.target.closest("[data-show-all]")) { event.preventDefault(); setSummaryFilter(projectId, ""); return; }
        const question = event.target.closest("[data-question-room]");
        if (question && !event.target.closest(".job-todo-actions, input, select, details")) {
          selectedRoom = question.dataset.questionRoom;
          pageNumber = plan.outlines?.find(outline => outline.room_id === selectedRoom)?.page ?? pageNumber;
          repaintPlan();
        }
        const button = event.target.closest("[data-room]");
        if (button && !button.dataset.bound) navigate(projectId, "rooms", button.dataset.room);
      });
      window.addEventListener("archie:summary", event => {
        if (!desk.isConnected) { lifecycle.abort(); return; }
        if (event.detail.project_id && event.detail.project_id !== projectId) return;
        summary = event.detail; summaryError = "";
        repaintPlan();
        // Summary refreshes must not discard a room editor's pending input.
        if (!roomId) repaintPane(true);
        bindSummaryActions(main, summary, projectId);
      }, { signal: lifecycle.signal });
      window.addEventListener("archie:summary-error", event => { if (desk.isConnected) { summaryError = event.detail; if (!roomId) repaintPane(); } }, { signal: lifecycle.signal });
      window.addEventListener("archie:summary-filter", event => {
        if (event.detail.projectId !== projectId || !desk.isConnected) return;
        if (roomId) { navigate(projectId, "rooms"); return; }
        view = "questions"; repaintPane();
      }, { signal: lifecycle.signal });
      for (const name of ["hashchange", "popstate"]) window.addEventListener(name, () => lifecycle.abort(), { once: true, signal: lifecycle.signal });
      repaintPane();
      if (summary) bindSummaryActions(main, summary, projectId);
    },
  };
}
