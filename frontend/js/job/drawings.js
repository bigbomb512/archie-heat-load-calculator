import { getJson, sendJson, escapeHtml } from "./api.js";
import { planSvg, lineLegend } from "./plan.js";
import { stepOf, working, stopped, stateOf, pageReadingProblem, readSteps, readHeader as readHeaderOf } from "./read-steps.js";
import { getLastSummary } from "./summary.js";
import { activityMarkup, updateActivity, bindActivity } from "./activity.js";

const query = (projectId) => `?project_id=${encodeURIComponent(projectId)}`;
// Finished, but something is left for the person: drawing questions nobody has sent, or a model check that stopped
// at its limit with gaps remaining. Such a step never shows the done tick.
const queuedQuestions = (data) => Number(data?.waiting_tasks) || 0;
const stoppedAtLimit = (data) => Boolean(data?.stopped_at_limit) && stepOf(data) === "done";
const needsAction = (data, kind) =>
  kind === "rooms" ? stateOf(data) === "done" && queuedQuestions(data) > 0 && !data?.follow_up_sender
    : kind === "supervisor" ? stoppedAtLimit(data) : false;
const plural = (count, one, many = `${one}s`) => `${count} ${count === 1 ? one : many}`;

const pageOf = (target) => {
  const match = String(target || "").match(/page-(\d+)/);
  return match ? ` on page ${match[1]}` : "";
};

function duration(seconds) {
  const value = Math.max(0, Math.round(Number(seconds) || 0));
  if (value < 60) return `${value} s`;
  const minutes = Math.floor(value / 60);
  const rest = value % 60;
  return rest ? `${minutes} min ${rest} s` : `${minutes} min`;
}

// What the drawing-task job is doing right now, from the progress it saves before and after each AI call.
function drawingTaskProgress(data) {
  if (!data?.current_task_label) {
    return data?.step_label ? `${data.step_label}.` : "Getting the drawing tasks ready.";
  }
  const parts = [
    `${data.current_task_label}${pageOf(data.current_target)}: task ${data.task_number} of ${data.tasks_in_round} in round ${data.rounds || 1}.`,
  ];
  if (Number.isFinite(Number(data.request_seconds)) && data.request_seconds !== null) {
    const limit = Number(data.request_limit_s);
    parts.push(
      `Waiting for the AI for ${duration(data.request_seconds)}${limit && data.request_seconds >= 60 ? ` (it stops waiting at ${duration(limit)})` : ""}.`,
    );
  }
  const answered = Number(data.answered) || 0;
  if (answered) parts.push(`${answered} task${answered === 1 ? "" : "s"} answered so far.`);
  return parts.join(" ");
}

// Drawing tasks the AI couldn't answer because a call failed (not because of anything on the drawing).
const CALL_FAILURES = new Set(["connection", "timeout", "service_error"]);
const callFailures = (data) =>
  (data?.unresolved || []).filter((row) => CALL_FAILURES.has(row.kind));

function unansweredLine(data) {
  const failed = callFailures(data);
  const connection = failed.filter((row) => row.kind === "connection").length;
  const named = failed.map((row) => `${row.label}${pageOf(row.target)}`).join("; ");
  const why = data?.connection_stopped
    ? "the connection to the AI service kept failing, so the calls were stopped"
    : connection === failed.length
      ? "the connection to the AI service failed"
      : "the AI's calls failed or timed out";
  const notTried = Number(data?.not_tried) || 0;
  return `${failed.length} drawing task${failed.length === 1 ? "" : "s"} got no answer because ${why}: ${named}.${notTried ? ` ${notTried} more ${notTried === 1 ? "was" : "were"} not tried.` : ""} Nothing was concluded about the drawings. Try again to send them again.`;
}

// The failed envelope step(s), by name and reason, and what is redone on retry.
function envelopeFailureLine(data) {
  const steps = data?.failed_steps || [];
  if (!steps.length) {
    return "The room and site review stopped part-way. Its saved findings are kept.";
  }
  const named = steps.map((row) => `${row.label}: ${row.reason}.`).join(" ");
  const uses = [...new Set(steps.flatMap((row) => row.uses_it || []))];
  return `${named} The other steps finished and are kept. Try again redoes ${steps.map((row) => row.label.toLowerCase()).join(" and ")}${uses.length ? `, and ${uses.join(", ").toLowerCase()} if ${steps.length === 1 ? "its" : "their"} answer changes` : ""}.`;
}

function stageLine(data, kind, status, plan) {
  if (stepOf(data) === "stopping") return data.recovery?.reason || "Waiting for the current AI request to finish or time out, then resuming unfinished work.";
  if (kind === "rooms" && data?.follow_up_sender && queuedQuestions(data)) {
    const count = queuedQuestions(data);
    return `${plural(count, "follow-up drawing question")} will be sent by the ${data.follow_up_sender}.`;
  }
  if (kind !== "calculation" && data?.recovery?.label === "Check and resume" && data?.recovery?.reason && !working(data)) return data.recovery.reason;
  if (kind === "pages") {
    if (stopped(data)) {
      return pageReadingProblem(data);
    }
    const read = Number(data?.pages_read ?? data?.read ?? 0);
    const total = Number(data?.page_count ?? data?.total ?? 0);
    if (stateOf(data) === "done" && data?.partial) return `${read} of ${total} pages read. Some pages could not be read; finished pages are kept.`;
    if (stateOf(data) === "done") {
      return total ? `${total} of ${total} pages read.` : "Every page has been read.";
    }
    return total
      ? `${read} of ${total} pages read.`
      : "Reading the drawing pages.";
  }
  if (kind === "equipment") {
    return stepOf(data) === "done"
      ? `${data.findings?.length || 0} equipment items found.`
      : "Looking for equipment in the drawing set.";
  }
  if (kind === "rooms") {
    if (stateOf(data) === "active") return drawingTaskProgress(data);
    if (stateOf(data) === "done" && callFailures(data).length) return unansweredLine(data);
    if (stateOf(data) === "done" && data?.recovery?.label === "Try again") return data.recovery.reason;
    if (stopped(data)) {
      return "Tracing the rooms stopped before it finished. What it found so far is kept.";
    }
    const traced = (plan.rooms || []).filter((room) => room.has_outline);
    const stillFinding = (plan.rooms || []).filter(
      (room) => room.state === "finding_area",
    );
    const names = traced.map((room) => room.display_name || room.name);
    if (names.length) {
      const found = `${names.join(", ")} traced.`;
      return stillFinding.length
        ? `${found} Working out the area of ${stillFinding.map((room) => room.display_name || room.name).join(", ")}.`
        : found;
    }
    return stepOf(data) === "done"
      ? "The room outlines are ready."
      : "Reading the room labels and plan outlines.";
  }
  if (kind === "envelope") {
    if (data?.status === "needs_review") {
      return "Room names and site details have been reviewed.";
    }
    if (working(data)) {
      return "Reviewing room names and site details.";
    }
    if (stopped(data)) return envelopeFailureLine(data);
    if (data?.status === "stale") {
      return "Finished, but the drawings or inputs changed afterwards. Try again to work them out from the current drawings; the earlier result is kept until then.";
    }
    return stepOf(data) === "done"
      ? "Room names and site details have been reviewed."
      : "Reviewing room names and site details.";
  }
  if (kind === "supervisor") {
    if (stoppedAtLimit(data)) return supervisorLimitLine(data);
    const copy = working(data) ? data.step_label || "Checking the building model."
      : stepOf(data) === "done" ? data.outcome === "needs_information"
        ? "The model checks finished, but no cooled room has enough supported inputs yet. See the remaining exceptions."
        : "The model checks are finished; remaining uncertainties are listed with the result."
      : stopped(data) ? "Checking the building model stopped. Resume to keep the saved answers."
      : data?.recovery?.reason || "Starts after the room and site review.";
    const cycle = Number(data?.cycle) || 0;
    const gaps = `${Number(data?.gaps_found) || 0} gaps found · ${Number(data?.gaps_fixed) || 0} fixed`;
    return `${copy}${cycle ? ` ${gaps}.` : ""}`;
  }
  if (kind === "calculation") {
    const partial = plan.phase1_report?.phase1_coverage?.partial_label;
    if (status.phase1_complete) return partial ? `Saved building loads are available. ${partial}.` : "Saved building loads are available.";
    const reportReason = plan.phase1_report?.blocked_reasons?.[0];
    const leftOut = plan.phase1_report?.phase1_coverage?.rooms_left_out || [];
    if (reportReason) return String(reportReason);
    if (leftOut.length) {
      return `Calculated with ${leftOut.map((room) => room.label || room.name).join(", ")} left out.`;
    }
    if (working(data)) {
      return data?.step_label || "Calculating each room’s building load.";
    }
    if (data?.offerStart) {
      return "The building load hasn't started. Calculate now runs it from the saved drawing evidence.";
    }
    if (data?.readiness?.ready && stepOf(data) !== "done" && !stopped(data)) return "Starting the building load calculation.";
    if (data?.readiness?.reasons?.length) return data.readiness.reasons.join(" ");
    if (stopped(data)) {
      return data?.error || data?.problem || "The building load calculation stopped. Try again to continue.";
    }
    if (stepOf(data) === "done") {
      return "The drawings changed since the last calculation. The building load is recalculated when the drawing review finishes.";
    }
    return "Starts on its own when the drawing review finishes.";
  }
  if (status.phase1_complete) return "Saved building loads are available.";
  return "The building load calculation has not started yet.";
}

const LIMIT_WHY = {
  cycle_limit: (data) => `It stopped at its limit of ${plural(Number(data.max_cycles) || 3, "investigation cycle")}`,
  // Runs saved before max_attempts was recorded asked twice.
  attempt_limit: (data) => `It stopped after asking about each gap ${({ 1: "once", 2: "twice", 3: "three times" })[Number(data.max_attempts) || 2] || `${Number(data.max_attempts)} times`}`,
  no_progress: () => "It stopped because its last cycle changed nothing",
};

function supervisorLimitLine(data) {
  // Counted as listed below (the same check for two rooms of one name is one line), so the two numbers agree.
  const listed = groupedGaps(data.exceptions).reduce((sum, row) => sum + row.count, 0);
  const left = listed || Number(data.gaps_remaining) || 0;
  const why = (LIMIT_WHY[data.stop_reason] || LIMIT_WHY.attempt_limit)(data);
  const counts = `${Number(data.gaps_found) || 0} gaps found · ${Number(data.gaps_fixed) || 0} fixed`;
  return `${why} with ${plural(left, "gap")} still open (${counts}). The building load uses labelled estimates for these until you fix them.`;
}

function investigationLine(data) {
  const cycle = Number(data?.cycle) || 0;
  // The gaps found and fixed are on the stage line already.
  const parts = cycle ? [`Investigation cycle ${cycle} of ${data.max_cycles || 3}`] : [];
  if (data?.spend) parts.push(`US$${Number(data.spend.cost_usd || 0).toFixed(4)} spent${data.spend.unpriced_calls ? " (some calls have no reported price)" : ""}`);
  return parts.join(" · ");
}

// What each kind of gap asks the person to check, worded as something to look at (never as a finding).
const GAP_KINDS = {
  room_area: "outline and area", room_use: "how it is used", roof: "what is above",
  unknown_walls: "what its unknown walls face", unanswered: "a drawing check that wasn't answered",
  storefront_glass: "the shopfront glass", ceiling_height: "ceiling height",
  internal_perimeter: "which walls face outside", zero_load: "whether it has an outside wall, roof or glass",
  zero_tenancy: "whether the tenancy has an outside wall, roof or glass",
  omitted_room: "why it is missing from the result", missing_room: "floor that no traced room covers",
};

// The remaining gaps, one line per room with what to check there; exact repeats are dropped.
export function groupedGaps(rows) {
  const rooms = new Map();
  const seen = new Set();
  for (const row of rows || []) {
    const room = String(row.room || "Other");
    const what = GAP_KINDS[row.kind] || String(row.message || "").trim();
    const key = `${room}|${what}`;
    if (!what) continue;
    const entry = rooms.get(room) || { room, checks: [], pages: new Set(), count: 0 };
    for (const page of row.pages || []) entry.pages.add(page);
    rooms.set(room, entry);
    if (seen.has(key)) continue;      // the same check for the same room: listed once, its pages kept
    seen.add(key);
    entry.checks.push(what);
    entry.count += 1;
  }
  return [...rooms.values()].sort((a, b) => b.count - a.count || a.room.localeCompare(b.room));
}

// Disclosures inside the stage list stay open across the five-second redraws.
const openDetails = new Set();
let detailsWatched = false;
function watchDetails() {
  if (detailsWatched || typeof document === "undefined") return;
  detailsWatched = true;
  document.addEventListener("toggle", (event) => {
    const key = event.target?.dataset?.stageDetails;
    if (!key) return;
    if (event.target.open) openDetails.add(key);
    else openDetails.delete(key);
  }, true);
}

function gapsMarkup(data) {
  const groups = groupedGaps(data?.exceptions);
  if (!groups.length) return "";
  const total = groups.reduce((sum, row) => sum + row.count, 0);
  const key = `${data.recovery_project_id || ""}:gaps`;
  const pages = (row) => {
    const list = [...row.pages].sort((a, b) => a - b);
    return list.length && list.length <= 4 ? ` (page${list.length === 1 ? "" : "s"} ${list.join(", ")})` : "";
  };
  return `<details class="job-stage-details" data-stage-details="${escapeHtml(key)}" data-supervisor-exceptions ${openDetails.has(key) ? "open" : ""}>
    <summary>${escapeHtml(`${plural(total, "gap")} left in ${plural(groups.length, "room")}`)}</summary>
    <ul class="job-note">${groups.map((row) => `<li><strong>${escapeHtml(row.room)}:</strong> ${escapeHtml(row.checks.join("; "))}${escapeHtml(pages(row))}</li>`).join("")}</ul></details>`;
}

const m2 = (value) => `${Number(value).toFixed(1)} m²`;
export function areaChangeLine(changes) {
  const parts = (changes || []).map((row) => row.before_m2 == null ? `${row.room} area found: ${m2(row.after_m2)}`
    : row.after_m2 == null ? `${row.room} area removed (was ${m2(row.before_m2)})`
    : `${row.room} area updated ${Number(row.before_m2).toFixed(1)} → ${m2(row.after_m2)}`);
  return parts.length ? `${parts.join("; ")} by the model check.` : "";
}

function stage(title, data, kind, status, plan, retryEndpoint = "") {
  const state =
    kind === "calculation"
      ? status.phase1_complete
        ? "done"
        : working(data) || data?.readiness?.ready && !data.offerStart && !stopped(data) && stepOf(data) !== "done"
          ? "active"
          : "waiting"
      : needsAction(data, kind)
        ? "attention"
        : stateOf(data) === "done" && data?.recovery?.label === "Try again"
        ? "unfinished"
        : stateOf(data);
  const copy = stageLine(data, kind, status, plan);
  const startNow = kind === "calculation" && data?.offerStart
    ? `<button class="job-button secondary" data-calculate-now>Calculate now</button><p class="job-note" role="status"></p>` : "";
  const retry = stageRecovery(data, retryEndpoint, kind);
  const exceptions = kind === "supervisor" ? gapsMarkup(data) : "";
  const areaLine = kind === "supervisor" ? areaChangeLine(data?.area_changes) : "";
  const areaNote = areaLine ? `<p class="job-caption" data-area-changes>${escapeHtml(areaLine)}</p>` : "";
  const nextStep = kind === "supervisor" && stoppedAtLimit(data) && data.recovery_project_id
    ? `<a class="job-button secondary" data-next-step href="#/job/${encodeURIComponent(data.recovery_project_id)}/fix">Fix the remaining rooms</a>` : "";
  const problem =
    kind === "rooms" && data?.last_problem && stateOf(data) === "active"
      ? `<p class="job-caption" data-stage-problem>${escapeHtml(data.last_problem)}</p>`
      : "";
  const notNeeded = kind === "rooms" ? (data?.not_needed_tasks || []).map((row) => row.fallback
    ? `<p class="job-caption" data-task-not-needed><strong>${escapeHtml(row.label)}:</strong> ${escapeHtml(row.reason || "")}</p>`
    : `<p class="job-caption" data-task-not-needed><strong>${escapeHtml(row.label)}: Not needed.</strong> ${escapeHtml(row.reason || "")}</p>`).join("")
    + (data?.not_answered_tasks || []).map((row) =>
      `<p class="job-caption" data-task-not-answered><strong>${escapeHtml(row.label)}: Not answered.</strong> The checker refused the AI's reply twice${row.reason ? ` (${escapeHtml(row.reason)})` : ""}; the room keeps the area its other steps found.</p>`).join("") : "";
  // Finished with parts it couldn't do: marked like a step that needs you, so it doesn't read as not started.
  const icon = state === "done" ? "✓" : state === "attention" || state === "unfinished" ? "!" : "";
  const flag = state === "attention" ? `<span class="job-stage-flag">Needs your action</span>`
    : state === "unfinished" ? `<span class="job-stage-flag">Finished with gaps</span>` : "";
  return `<li class="job-stage ${state}" data-stage="${kind}"><span class="job-stage-icon" aria-hidden="true">${icon}</span><span><strong>${title}</strong>${flag}<p>${escapeHtml(copy)}</p>${areaNote}${problem}${notNeeded}${exceptions}${retry}${nextStep}${startNow}</span></li>`;
}

const recoveryNotes = new Map();
const pendingRequests = new Set();

function stageRecovery(data, endpoint, kind) {
  return kind === "calculation"
    ? stopped(data) && data?.readiness?.ready && endpoint
      ? `<button class="job-button secondary" data-retry="${endpoint}">Try again</button><p class="job-note" role="status"></p>` : ""
    : recoveryButton(data, endpoint, kind);
}

function recoveryButton(data, endpoint, kind) {
  const control = data?.recovery;
  if (!endpoint || !control?.label) return "";
  const key = `${data.recovery_project_id}:${endpoint}`;
  const busy = pendingRequests.has(key);
  const disabled = busy || !control.action;
  return `<button class="job-button secondary" data-recover="${endpoint}" data-action="${control.action || ""}" data-kind="${kind}" data-run-id="${escapeHtml(data.job_id || data.run_id || data.recovery_run_id || "")}" ${disabled ? "disabled" : ""}>${escapeHtml(busy ? "Requesting recovery…" : control.label)}</button><p class="job-note" role="status">${escapeHtml(recoveryNotes.get(key) || "")}</p>`;
}

// Preparation may be owned by the initial analysis job or by its page-preparation child.
function preparationStage(newJob) {
  if (!newJob) return "";
  const ready = newJob.drawings_ready && stepOf(newJob) === "done";
  const state = ready ? "done" : working(newJob) ? "active" : "waiting";
  const line = ready ? `${Number(newJob.pages) || "Drawing"} pages ready.`
    : stepOf(newJob) === "stopping" ? newJob.recovery?.reason || "Waiting for preparation to stop, then resuming."
    : stepOf(newJob) === "active" ? newJob.step_label || "Reading the PDF."
    : newJob.error || newJob.recovery?.reason || "Prepare the drawing set to continue.";
  return `<li class="job-stage ${state}" data-preparation-stage><span class="job-stage-icon" aria-hidden="true">${ready ? "✓" : ""}</span><span><strong>Prepare the drawing set</strong><p data-preparation-line>${escapeHtml(line)}</p>${ready ? "" : recoveryButton(newJob, "/api/new-job", "preparation")}</span></li>`;
}

function facts(status, plan) {
  // Each room once: separate rooms of one name are numbered ("Ensuite (1)") and other levels' are shown with their level.
  const named = [...new Set((plan.rooms || []).map((room) => room.display_name || room.name))];
  const weather =
    status.weather_location ||
    status.weather_ai_pick ||
    status.weather_suggestion;
  const weatherWhy = status.weather_location
    ? "Selected for this job"
    : status.weather_ai_pick
      ? `Picked by the AI${status.weather_ai_why ? `: ${status.weather_ai_why}` : ""}`
      : weather
        ? "Suggested from the site details"
        : "Not identified yet";
  const site = status.address || status.found_site || "Not identified yet";
  // A house has no tenancy: what is over each room follows from its level (top floor under the roof).
  const aboveTerm = status.dwelling ? "What is above the rooms" : "Above the tenancy";
  const above = status.dwelling
    ? status.above_summary || "Worked out from the floor levels once they are read"
    : status.above && status.above !== "not_sure"
      ? status.above.replaceAll("_", " ")
      : "Not identified yet";
  return `<dl class="job-facts">
    <div><dt>Site</dt><dd>${escapeHtml(site)}</dd></div>
    <div><dt>Weather</dt><dd>${escapeHtml(weather || "Not identified yet")}<small class="job-caption">${escapeHtml(weatherWhy)}</small></dd></div>
    <div><dt>Rooms named on the drawings</dt><dd>${escapeHtml(named.length ? named.join(", ") : "Still reading the drawing set")}</dd></div>
    <div><dt>${escapeHtml(aboveTerm)}</dt><dd>${escapeHtml(above)}</dd></div>
  </dl>`;
}

function statusSentence(data, status, plan) {
  if (status.phase1_complete)
    return "The building loads are worked out.";
  const order = [
    ["pages", data.reading],
    ["equipment", data.equipment],
    ["rooms", data.rooms],
    ["envelope", data.envelope],
    ["supervisor", data.supervisor],
    ["calculation", data.calculation],
  ];
  // Report the active prerequisite before downstream waiting states.
  const unfinished = ([kind, value]) => {
    if (kind === "calculation") return !status.phase1_complete;
    if (kind === "rooms" && stateOf(value) === "done" && callFailures(value).length) return true;
    if (needsAction(value, kind)) return true;
    return value && stateOf(value) !== "done";
  };
  const current =
    order.find(([, value]) => stateOf(value) === "active" || value?.recovery?.label === "Try again") ||
    order.find(unfinished);
  if (!current) return "The drawing review is ready to continue.";
  const [kind, value] = current;
  if (kind === "rooms" && stateOf(value) === "done" && callFailures(value).length) {
    return `Some drawing tasks got no answer because ${value.connection_stopped || callFailures(value).every((row) => row.kind === "connection") ? "the connection to the AI service failed" : "the AI's calls failed"}. Try again under Trace the rooms and walls.`;
  }
  if (stopped(value) && value?.recovery?.label === "Try again") {
    if (kind === "pages") return pageReadingProblem(value);
    return kind === "envelope"
      ? `${(value.failed_steps || []).map((row) => row.label).join(" and ") || "Working out the walls, roof and floor"} stopped. Try again to continue; finished steps are kept.`
      : kind === "calculation" ? "The building load calculation stopped. Try again under Calculate each room’s building load."
      : "A drawing step stopped. Try again to continue.";
  }
  const copy = stageLine(value, kind, status, plan);
  if (kind === "pages")
    return `${copy} You can close this page and come back later.`;
  if (kind === "rooms" && needsAction(value, kind)) return `${copy} Check and resume under Trace the rooms and walls sends it.`;
  if (kind === "supervisor" && needsAction(value, kind)) return `${copy} Fix the remaining rooms, or continue with the estimates.`;
  return `${copy}${anyWorking(data) ? " The review keeps going if you leave." : ""}`;
}

const preparing = (newJob) => Boolean(newJob && (!newJob.drawings_ready || working(newJob) || stopped(newJob)));
const REFRESH_MS = 5000;
let watchGeneration = 0;
// Calculation availability comes from the server, never from a browser timer.
function withCalculationHints(projectId, data, status) {
  return { ...data, calculation: { ...(data.calculation || {}),
    offerStart: !status.phase1_complete && data.calculation?.readiness?.ready === true && data.calculation?.offer_start === true } };
}

const confirmedStages = new Map();
async function fetchStages(projectId) {
  const entries = [
    ["reading", `/api/page-reading${query(projectId)}`],
    ["equipment", `/api/page-extraction${query(projectId)}&kind=equipment_appliances`],
    ["rooms", `/api/drawing-tasks${query(projectId)}`],
    ["envelope", `/api/skill-workflow${query(projectId)}`],
    ["supervisor", `/api/phase1-supervisor${query(projectId)}`],
    ["calculation", `/api/job-calculation${query(projectId)}`],
    ["newJob", `/api/new-job${query(projectId)}`],
  ];
  const responses = await Promise.allSettled(entries.map(([, url]) => getJson(url)));
  const data = { ...(confirmedStages.get(projectId) || {}) };
  data.refreshProblem = responses.some((reply) => reply.status === "rejected");
  responses.forEach((reply, index) => {
    if (reply.status === "fulfilled") {
      const name = entries[index][0];
      const previous = data[name];
      const next = { ...reply.value, recovery_project_id: projectId };
      const previousRun = previous?.job_id || previous?.run_id;
      const nextRun = next.job_id || next.run_id;
      if (stepOf(previous) === "stopping" && stepOf(next) === "active" && previousRun && previousRun === nextRun) return;
      const key = `${projectId}:${entries[index][1].split("?")[0]}`;
      if (stepOf(previous) === "stopping" && stepOf(next) === "active") recoveryNotes.set(key, "Resumed unfinished work.");
      if (next.recovery?.label === "") recoveryNotes.delete(key);
      data[name] = next;
    }
  });
  confirmedStages.set(projectId, data);
  return data;
}

function stagesMarkup(data, status, plan) {
  return `${preparationStage(data.newJob)}
        ${stage("Read every page", data.reading, "pages", status, plan, "/api/page-reading")}
        ${stage("Find equipment", data.equipment, "equipment", status, plan, "/api/page-extraction")}
        ${stage("Trace the rooms and walls", data.rooms, "rooms", status, plan, "/api/drawing-tasks")}
        ${stage("Review room names and site", data.envelope, "envelope", status, plan, "/api/skill-workflow")}
        ${stage("Check the building model", data.supervisor, "supervisor", status, plan, "/api/phase1-supervisor")}
        ${stage("Calculate each room’s building load", data.calculation, "calculation", status, plan, "/api/job-calculation")}`;
}

// Which stages are finished and which one is working; when this changes, the plan and facts are re-read too.
function stageShape(data) {
  const kinds = ["reading", "equipment", "rooms", "envelope", "supervisor", "calculation"];
  const shape = kinds.map((kind) => `${kind}:${data[kind]?.status || ""}:${stepOf(data[kind])}:${JSON.stringify(data[kind]?.recovery || {})}:${JSON.stringify(data[kind]?.readiness || {})}:${JSON.stringify([data[kind]?.cycle, data[kind]?.gaps_found, data[kind]?.gaps_fixed, data[kind]?.exceptions, data[kind]?.spend, data[kind]?.not_needed_tasks, data[kind]?.not_answered_tasks, data[kind]?.waiting_tasks, data[kind]?.stopped_at_limit, data[kind]?.area_changes])}:${data[kind]?.offerStart || false}`);
  shape.push(`prep:${stepOf(data.newJob)}:${JSON.stringify(data.newJob?.recovery || {})}`, `working:${anyWorking(data)}`);
  return shape.join("|");
}

function anyWorking(data) {
  if (stepOf(data.newJob) === "active") return true;
  if (data.refreshProblem || data.calculation?.readiness?.ready && !["done", "failed"].includes(stepOf(data.calculation))) return true;
  return ["reading", "equipment", "rooms", "envelope", "supervisor", "calculation"].some(
    (kind) => stateOf(data[kind]) === "active",
  );
}


function sentenceFor(data, status, plan) {
  if (data.refreshProblem) return "Unable to refresh status. Showing the last confirmed progress; checking again shortly.";
  const newJob = data.newJob;
  if (preparing(newJob)) {
    return stepOf(newJob) === "stopping" ? "Restarting preparation; waiting for in-flight work to stop."
      : stopped(newJob)
      ? "Preparing the drawing set stopped. Try again to continue."
      : stepOf(newJob) === "active"
        ? "Archie is reading the PDF. You can close this page; it keeps going."
        : "Read the PDF to start this job.";
  }
  return statusSentence(data, status, plan);
}

// --- Read page layout A (mockup read-page-plan.png): four plain steps, the plan, the AI detail behind one link. ---

const ICONS = { done: "✓", stopped: "!", now: "", wait: "" };
const tracedRooms = (plan) => (plan.rooms || []).filter((room) => room.has_outline);

// read-steps works from the stage payloads plus the plan (rooms per floor, the site's weather). A job whose saved
// Phase 1 load exists but whose stage files say nothing (older jobs) reads as finished, as it did before the four steps.
function readState(data, plan, status) {
  const input = { ...data, plan };
  let steps = readSteps(input);
  let header = readHeaderOf(input);
  if (status.phase1_complete && header.state === "waiting") {
    steps = steps.map((step) => step.state === "done" ? step : { ...step, state: "done", line: "", retry: null });
    header = { state: "done", title: "The drawings are read", line: "Next, check the rooms Archie wasn't sure about." };
  }
  return { steps, header };
}

function stepsMarkup(steps) {
  return steps.map((step, index) => {
    // A waiting step says what it waits for only when it is next; later ones are just their title.
    const showLine = step.state !== "wait" || step.retry || steps[index - 1]?.state === "now";
    const stoppedNow = step.state === "stopped";
    const line = stoppedNow ? `<p class="job-read-note" role="status">${escapeHtml(step.line)}</p>`
      : showLine && step.line ? `<p class="job-read-line">${escapeHtml(step.line)}</p>` : "";
    let button = "";
    if (step.retry) {
      const { endpoint, ...body } = step.retry;
      button = `<button class="job-button job-read-retry" data-step-retry="${escapeHtml(endpoint)}" data-retry-body="${escapeHtml(JSON.stringify(body))}">${stoppedNow ? "Try again" : "Carry on"}</button><p class="job-note" role="status"></p>`;
    }
    return `<li class="job-read-step ${step.state}" data-read-step="${step.key}"${stoppedNow ? " data-stopped" : ""}><span class="job-read-icon ${step.state}" aria-hidden="true">${ICONS[step.state]}</span><span class="job-read-text"><strong>${escapeHtml(step.title)}</strong>${line}${button}</span></li>`;
  }).join("");
}

function headerMarkup(header, steps, data, plan, projectId) {
  const done = steps.filter((step) => step.state === "done").length;
  const stoppedStep = steps.find((step) => step.state === "stopped");
  // The stopped step says why in the step panel; the header names it, so the reason isn't printed twice.
  const line = header.state === "stopped" && stoppedStep
    ? `“${stoppedStep.title}” stopped. Nothing is running now.` : header.line;
  const refresh = data.refreshProblem ? `<p class="job-read-refresh">Couldn't check the progress just now; trying again.</p>` : "";
  const title = `<div class="job-read-title"><h1>${escapeHtml(header.title)}</h1><p data-read-line>${escapeHtml(line)}</p>${refresh}</div>`;
  if (header.state === "done") {
    const rooms = tracedRooms(plan).length;
    return `<header class="job-read-status done" data-read-status data-read-state="done">${title}
      <div class="job-read-facts" data-read-facts>
        <span><b>${rooms}</b>${rooms === 1 ? "room" : "rooms"}</span>
        <span data-read-windows hidden><b></b>windows on walls</span>
        <span data-read-to-check hidden><b></b>to check</span>
      </div>
      <a class="job-button" href="#/job/${encodeURIComponent(projectId)}/rooms">Go to Review</a></header>`;
  }
  const bar = header.state === "running"
    ? `<div class="job-read-bar" data-read-bar role="progressbar" aria-label="Steps finished" aria-valuemin="0" aria-valuemax="4" aria-valuenow="${done}"><i style="width:${done * 25}%"></i></div>` : "";
  return `<header class="job-read-status ${header.state}" data-read-status data-read-state="${header.state}">${title}${bar}</header>`;
}

// The done facts that the summary card counts (windows on walls, things to check) come from the same summary, so the
// two never disagree.
function fillFacts(summary) {
  const host = document.querySelector("[data-read-facts]");
  if (!host || !summary) return;
  const windows = (summary.coverage || []).find((cell) => cell.key === "windows");
  const match = String(windows?.text || "").match(/^(\d+ of \d+) on walls$/);
  const windowsFact = host.querySelector("[data-read-windows]");
  windowsFact.hidden = !match;
  if (match) windowsFact.querySelector("b").textContent = match[1];
  const total = Number(summary.counts?.total);
  const check = host.querySelector("[data-read-to-check]");
  check.hidden = !Number.isFinite(total);
  if (Number.isFinite(total)) check.querySelector("b").textContent = String(total);
}

// The running stage's own restart (the only stop the server has): ends the in-flight work, then carries on.
const STOPPABLE = [["newJob", "/api/new-job", "preparation"], ["reading", "/api/page-reading", "pages"],
  ["equipment", "/api/page-extraction", "equipment"], ["rooms", "/api/drawing-tasks", "rooms"],
  ["envelope", "/api/skill-workflow", "envelope"], ["supervisor", "/api/phase1-supervisor", "supervisor"]];
function stopMarkup(header, data) {
  if (header.state !== "running") return "";
  const found = STOPPABLE.find(([name]) => stepOf(data[name]) === "active" && data[name]?.recovery?.action === "restart");
  if (!found) {
    // Asked to stop: the button stays, disabled, until the old work has ended and the step carries on.
    const stopping = STOPPABLE.find(([name]) => stepOf(data[name]) === "stopping");
    if (!stopping) return "";
    const note = recoveryNotes.get(`${data[stopping[0]].recovery_project_id}:${stopping[1]}`) || "";
    return `<button class="job-button secondary job-read-stop" disabled>Restarting…</button><p class="job-note" role="status">${escapeHtml(note)}</p>`;
  }
  const [name, endpoint, kind] = found;
  const busy = pendingRequests.has(`${data[name].recovery_project_id}:${endpoint}`);
  return `<button class="job-button secondary job-read-stop" data-read-stop="${endpoint}" data-kind="${kind}" data-run-id="${escapeHtml(data[name].job_id || data[name].run_id || "")}" ${busy ? "disabled" : ""}>Stop and restart</button><p class="job-note" role="status"></p>`;
}

// Floors are the plan pages with outlines, in the plan's order; a floor whose rooms have no outline yet while tracing
// runs is shown as a tab that can't be opened.
const floorWord = (text) => String(text || "").toLowerCase().replace(/\b(floor|level)\b/g, "").replace(/\s+/g, " ").trim();
function floorsOf(plan, tracing) {
  const outlines = plan.outlines || [];
  const floors = (plan.pages || [])
    .filter((page) => outlines.some((outline) => outline.page === page.page && outline.points?.length >= 3))
    .map((page) => ({ page: page.page,
      label: page.level_name || outlines.find((outline) => outline.page === page.page && outline.level)?.level || `Page ${page.page}` }));
  const busy = [];
  if (tracing) {
    const levels = new Map();
    for (const room of plan.rooms || []) {
      const level = String(room.level || "").trim();
      if (!level) continue;
      levels.set(level, (levels.get(level) || false) || Boolean(room.has_outline));
    }
    for (const [level, traced] of levels) {
      if (!traced && !floors.some((floor) => floorWord(floor.label) === floorWord(level))) busy.push(level);
    }
  }
  return { floors, busy };
}

const selectedFloors = new Map();
function planMarkup(plan, header, steps, projectId) {
  const tracing = steps.find((step) => step.key === "trace")?.state === "now";
  const { floors, busy } = floorsOf(plan, tracing);
  const chosen = floors.some((floor) => floor.page === selectedFloors.get(projectId)) ? selectedFloors.get(projectId) : floors[0]?.page;
  const rooms = tracedRooms(plan);
  const area = rooms.reduce((sum, room) => sum + (Number.isFinite(Number(room.area_m2)) ? Number(room.area_m2) : 0), 0);
  const total = rooms.length ? `${rooms.length} ${rooms.length === 1 ? "room" : "rooms"}${area > 0 ? ` · ${Math.round(area)} m²` : ""}` : "";
  const tabs = floors.length + busy.length > 1
    ? `<div class="job-read-tabs" role="tablist" aria-label="Floors">${floors.map((floor) =>
      `<button type="button" class="job-read-tab" role="tab" data-floor-tab="${floor.page}" aria-selected="${floor.page === chosen}">${escapeHtml(floor.label)}</button>`).join("")}${busy.map((level) =>
      `<button type="button" class="job-read-tab busy" role="tab" aria-selected="false" disabled>${escapeHtml(`${level} · tracing…`)}</button>`).join("")}</div>` : "";
  let index = 0;
  const drawing = planSvg(plan).replace(/<figure class="job-plan-page">/g, () => {
    const floor = floors[index++];
    return `<figure class="job-plan-page" data-floor="${floor?.page ?? ""}"${floor && floor.page !== chosen ? " hidden" : ""}>`;
  });
  return `<div class="job-read-plan-head"><h2 id="found-title">${header.state === "done" ? "What Archie found" : "Found so far"}</h2>${total ? `<span class="job-caption" data-plan-total>${escapeHtml(total)}</span>` : ""}</div>
      ${tabs}
      <div class="job-read-drawing">${drawing}</div>
      <div class="job-plan-key">${lineLegend({ short: true })}</div>`;
}

function bindFloorTabs(projectId) {
  document.querySelectorAll("[data-floor-tab]").forEach((tab) => {
    tab.addEventListener("click", () => {
      const page = Number(tab.dataset.floorTab);
      selectedFloors.set(projectId, page);
      document.querySelectorAll("[data-floor-tab]").forEach((other) => other.setAttribute("aria-selected", String(other === tab)));
      document.querySelectorAll(".job-read-plan .job-plan-page[data-floor]").forEach((figure) => {
        figure.hidden = Number(figure.dataset.floor) !== page;
      });
    });
  });
}

// One request per endpoint at a time: a step's Try again and the stage list's own retry share the lock.
const sameEndpoint = (endpoint) => [...document.querySelectorAll("[data-retry], [data-step-retry]")]
  .filter((other) => (other.dataset.retry || other.dataset.stepRetry) === endpoint);

async function recover(projectId, button, { endpoint, action, kind, runId }) {
  const key = `${projectId}:${endpoint}`;
  if (pendingRequests.has(key)) return;
  pendingRequests.add(key);
  button.disabled = true;
  button.textContent = action === "restart" ? "Requesting restart…" : "Checking…";
  try {
    const reply = await sendJson(endpoint, { project_id: projectId, action,
      ...(action === "restart" && runId ? { expected_run_id: runId } : {}),
      ...(kind === "envelope" ? { scope: "phase1_envelope" } : {}),
      ...(kind === "equipment" ? { kinds: ["equipment_appliances"] } : {}) });
    const name = { preparation: "newJob", pages: "reading", equipment: "equipment", rooms: "rooms", envelope: "envelope", supervisor: "supervisor" }[kind];
    const saved = confirmedStages.get(projectId) || {};
    confirmedStages.set(projectId, { ...saved, [name]: { ...reply, recovery_project_id: projectId } });
    recoveryNotes.set(key, reply.recovery?.reason || (stepOf(reply) === "stopping"
      ? "Restart requested. Waiting for in-flight work to finish or time out."
      : reply.deduplicated ? "This step is already running." : "Resumed unfinished work; checking progress."));
  } catch (error) {
    recoveryNotes.set(key, error.message);
  } finally {
    pendingRequests.delete(key);
    window.dispatchEvent(new HashChangeEvent("hashchange"));
  }
}

function bindStageButtons(projectId, container) {
  if (!container) return;
  container.querySelector("[data-calculate-now]")?.addEventListener("click", async (event) => {
    const button = event.currentTarget;
    button.disabled = true;
    try {
      await sendJson("/api/job-calculation", { project_id: projectId, phase: "phase1_base_room", reviewer: "Job workspace" });
      window.dispatchEvent(new HashChangeEvent("hashchange"));
    } catch (error) {
      button.disabled = false;
      const note = button.parentElement?.querySelector(".job-note");
      if (note) note.textContent = error.message;
    }
  });
  container.querySelectorAll("[data-recover]").forEach((button) => {
    button.addEventListener("click", () => recover(projectId, button, { endpoint: button.dataset.recover,
      action: button.dataset.action, kind: button.dataset.kind, runId: button.dataset.runId }));
  });
  container.querySelectorAll("[data-read-stop]").forEach((button) => {
    button.addEventListener("click", () => recover(projectId, button, { endpoint: button.dataset.readStop,
      action: "restart", kind: button.dataset.kind, runId: button.dataset.runId }));
  });
  const retry = async (button, endpoint, body) => {
    const same = sameEndpoint(endpoint);
    if (button.disabled) return;
    same.forEach((other) => (other.disabled = true));
    try {
      await sendJson(endpoint, body);
      window.dispatchEvent(new HashChangeEvent("hashchange"));
    } catch (error) {
      same.forEach((other) => (other.disabled = false));
      const note = button.parentElement?.querySelector(".job-note");
      if (note) note.textContent = error.message;
    }
  };
  container.querySelectorAll("[data-retry]").forEach((button) => {
    button.addEventListener("click", () => {
      const endpoint = button.dataset.retry;
      retry(button, endpoint, endpoint === "/api/job-calculation"
        ? { project_id: projectId, phase: "phase1_base_room", reviewer: "Job workspace" }
        : { project_id: projectId, action: "retry", ...(endpoint === "/api/page-extraction" ? { kind: "equipment_appliances" } : {}) });
    });
  });
  // A step's Try again posts exactly the retry read-steps gives for it.
  container.querySelectorAll("[data-step-retry]").forEach((button) => {
    button.addEventListener("click", () => retry(button, button.dataset.stepRetry,
      { project_id: projectId, ...JSON.parse(button.dataset.retryBody || "{}") }));
  });
}

// While any stage is working, re-read the stage statuses every few seconds and redraw the steps in place. Nothing is
// started or restarted here, and a finished read never moves the person to another screen. It stops when the person
// leaves this screen, when a newer redraw starts its own watch, or after completion; waiting stages continue polling so
// external recovery is visible. Stage changes redraw the whole screen, plan included.
function watchStages(projectId, data, status, plan) {
  const generation = ++watchGeneration;
  if (status.phase1_complete && !anyWorking(data)) return;
  const hash = location.hash;
  const list = document.querySelector(".job-stage-list");
  let shape = stageShape(data);
  const stillHere = () =>
    generation === watchGeneration && location.hash === hash && list && document.contains(list);
  const tick = async () => {
    if (!stillHere()) return;
    const next = withCalculationHints(projectId, await fetchStages(projectId), status);
    if (!stillHere()) return;
    if (stageShape(next) !== shape) {
      window.dispatchEvent(new HashChangeEvent("hashchange"));
      return;
    }
    shape = stageShape(next);
    const { steps, header } = readState(next, plan, status);
    list.innerHTML = stagesMarkup(next, status, plan);
    bindStageButtons(projectId, list);
    const stepList = document.querySelector("[data-read-steps]");
    if (stepList) {
      stepList.innerHTML = stepsMarkup(steps);
      bindStageButtons(projectId, stepList);
    }
    const top = document.querySelector("[data-read-status]");
    if (top) top.outerHTML = headerMarkup(header, steps, next, plan, projectId);
    const stop = document.querySelector("[data-read-stop-slot]");
    if (stop) {
      stop.innerHTML = stopMarkup(header, next);
      bindStageButtons(projectId, stop);
    }
    updateActivity(document.querySelector("[data-ai-activity]"), next, projectId);
    const sentence = document.querySelector(".job-status");
    if (sentence) sentence.textContent = sentenceFor(next, status, plan);
    if (!status.phase1_complete || anyWorking(next)) setTimeout(tick, REFRESH_MS);
  };
  setTimeout(tick, REFRESH_MS);
}

export async function renderDrawings(project, projectId) {
  const [plan, stages] = await Promise.all([
    getJson(`/api/job-plan${query(projectId)}`),
    fetchStages(projectId),
  ]);
  const status = plan.status || {};
  const data = withCalculationHints(projectId, stages, status);
  const { steps, header } = readState(data, plan, status);
  const detailOpen = openDetails.has("read-detail");
  // The AI detail: today's full stage list with its own controls, how it was worked out, and the site block.
  const content = `<div class="job-read-page job-progress-panel" data-read-page="${header.state}">
    ${headerMarkup(header, steps, data, plan, projectId)}
    <div class="job-read-grid">
    <section class="job-panel job-read-steps" aria-label="Steps">
      <ol class="job-read-step-list" data-read-steps>${stepsMarkup(steps)}</ol>
      <div class="job-read-foot">
        <details class="job-read-detail" data-read-detail data-stage-details="read-detail" ${detailOpen ? "open" : ""}>
          <summary>What the AI is doing</summary>
          <div class="job-read-detail-body">
            ${header.state === "done" ? "" : `<p class="job-status" role="status">${escapeHtml(sentenceFor(data, status, plan))}</p>`}
            <ol class="job-stage-list">
              ${stagesMarkup(data, status, plan)}
            </ol>
            <details class="job-how" data-how-worked-out data-stage-details="how-worked-out" ${openDetails.has("how-worked-out") ? "open" : ""}>
              <summary>How this was worked out</summary>
              ${investigationLine(data.supervisor) ? `<p class="job-caption">${escapeHtml(investigationLine(data.supervisor))}</p>` : ""}
              <section class="job-activity" data-ai-activity aria-label="AI activity">${activityMarkup(data, projectId)}</section>
            </details>
            ${facts(status, plan)}
          </div>
        </details>
        <div class="job-read-stop-slot" data-read-stop-slot>${stopMarkup(header, data)}</div>
      </div>
    </section>
    <section class="job-panel job-found-panel job-read-plan" aria-labelledby="found-title">
      ${planMarkup(plan, header, steps, projectId)}
    </section>
    </div>
  </div>`;
  const onSummary = (event) => fillFacts(event.detail);
  return {
    content,
    status,
    // The header carries the state; no second status line above it.
    statusLine: null,
    plan,
    bind: () => {
      watchDetails();
      bindActivity(document.querySelector("[data-ai-activity]"), projectId);
      bindStageButtons(projectId, document.querySelector(".job-progress-panel") || document);
      bindFloorTabs(projectId);
      if (header.state === "done") {
        fillFacts(getLastSummary(projectId));
        window.removeEventListener("archie:summary", fillFactsListener);
        fillFactsListener = onSummary;
        window.addEventListener("archie:summary", fillFactsListener);
      }
      watchStages(projectId, data, status, plan);
    },
  };
}
let fillFactsListener = null;
