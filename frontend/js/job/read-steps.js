// The Read page's seven stage payloads (preparation, page reading, equipment, rooms, envelope, supervisor,
// calculation) as four plain steps, plus the header line. Pure functions: no DOM, no network.

// Where each step is comes from the server (job_runner.step_state): waiting, active, stopping, done or failed,
// whatever word the step's own file uses.
export const stepOf = (data) => String(data?.step_state || "waiting");
export const working = (data) => ["active", "stopping"].includes(stepOf(data));
export const stopped = (data) => stepOf(data) === "failed";

export function stateOf(data) {
  if (data?.status === "not_needed") return "done";
  if (stepOf(data) === "done") return "done";
  if (data?.enabled === false) return "waiting";
  return working(data) ? "active" : "waiting";
}

// A refused, missing or expired AI key, or an account out of credit, stops every page; say so in plain words
// instead of the provider's raw error. Anything else gets the fallback.
export function plainProblem(data, fallback) {
  const problem = String(data?.problem || data?.error || "");
  if (/\bno\b[^.]*api[ _]?key[^.]*\bset\b|api[ _]?key (is )?(not set|missing)/i.test(problem) && !/\b401\b|refused|invalid|expired/i.test(problem)) {
    return "Archie has no AI key set up, so it can't read the pages. Add a key, then try again.";
  }
  if (/\b401\b|api[ _]?key|invalid_token|unauthori[sz]ed/i.test(problem)) {
    return "The AI key on this computer was refused (it may have expired). Replace the key, restart Archie, then try again.";
  }
  if (/\b402\b|credit|insufficient/i.test(problem)) {
    return "The AI account is out of credit. Add credit, then try again.";
  }
  return fallback;
}

export const pageReadingProblem = (data) =>
  plainProblem(data, "Reading the pages stopped before it finished. Try again to continue.");

const SAFE = "Nothing is lost; Archie carries on from where it stopped.";
const plural = (count, one, many = `${one}s`) => `${count} ${count === 1 ? one : many}`;
// "about N minutes": this computer's usual read (the server's usual_minutes, first-run plan Task 6.5); 5 without one.
export function usualRead(value) {
  const count = Number(value);
  return `about ${plural(Number.isInteger(count) && count > 0 ? count : 5, "minute")}`;
}

// "done" | "now" | "wait" | "stopped" for one stage payload ("action" is decided by needsYou below).
function partState(data, kind) {
  if (!data) return "wait";
  if (data.status === "not_needed") return "done";
  const step = stepOf(data);
  if (step === "failed") return "stopped";
  if (step === "active" || step === "stopping") return "now";
  if (kind === "equipment" && ["none", "partial"].includes(data.status)) return "done";   // nothing to find is not unfinished
  if (step === "done") return data.recovery?.label === "Try again" ? "stopped" : "done";
  if (kind === "calculation" && data.readiness?.ready && !data.offer_start && !data.offerStart) return "now";
  return "wait";
}

function preparationState(newJob) {
  if (!newJob) return "done";
  if (newJob.drawings_ready && stepOf(newJob) === "done") return "done";
  if (stepOf(newJob) === "failed") return "stopped";
  if (working(newJob)) return "now";
  return "wait";
}

const GROUPS = [
  { key: "pages", title: "Read the pages", parts: ["preparation", "reading", "equipment"] },
  { key: "trace", title: "Trace the rooms and windows", parts: ["rooms"] },
  { key: "check", title: "Check room names and the site", parts: ["envelope", "supervisor"] },
  { key: "load", title: "Work out each room's load", parts: ["calculation"] },
];
const ENDPOINTS = {
  preparation: "/api/new-job", reading: "/api/page-reading", equipment: "/api/page-extraction",
  rooms: "/api/drawing-tasks", envelope: "/api/skill-workflow", supervisor: "/api/phase1-supervisor",
  calculation: "/api/job-calculation",
};
const PHASE1 = { phase: "phase1_base_room", reviewer: "Job workspace" };
const RECOVER_EXTRAS = { envelope: { scope: "phase1_envelope" }, equipment: { kinds: ["equipment_appliances"] } };

// The one control each stage offers, used by both the stage list and the step panel so they can't drift:
// { label, endpoint, body, disabled } or null. The calculation offers Calculate now (only when the page's hint says
// so) or, stopped and ready, Try again with the Phase 1 body; every other stage offers its own recovery action.
export function stageAction(payload, part) {
  if (!payload) return null;
  const endpoint = ENDPOINTS[part];
  if (part === "calculation") {
    if (payload.offerStart) return { label: "Calculate now", endpoint, body: { ...PHASE1 }, disabled: false };
    if (stepOf(payload) === "failed" && payload.readiness?.ready) return { label: "Try again", endpoint, body: { ...PHASE1 }, disabled: false };
    return null;
  }
  const control = payload.recovery;
  if (!control?.label) return null;
  const runId = payload.job_id || payload.run_id || payload.recovery_run_id || "";
  return { label: control.label, endpoint, disabled: !control.action,
    body: { action: control.action, ...(control.action === "restart" && runId ? { expected_run_id: runId } : {}),
      ...(RECOVER_EXTRAS[part] || {}) } };
}
const asRetry = (action) => (action && !action.disabled ? { endpoint: action.endpoint, ...action.body } : null);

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
// Gaps left as the stage list counts them (listed lines), or the saved count when none are listed.
export const gapsLeft = (data) => groupedGaps(data?.exceptions).reduce((sum, row) => sum + row.count, 0) || Number(data?.gaps_remaining) || 0;

const payloadOf = (data, part) => (part === "preparation" ? data?.newJob : data?.[part]);
const stateOfPart = (data, part) => (part === "preparation" ? preparationState(data?.newJob) : partState(data?.[part], part));

// A started job whose preparation has not made a run yet (Start was just pressed): waiting, never stopped.
const startedWithoutRun = (newJob) => Boolean(newJob && !newJob.awaiting_start && !newJob.drawings_ready
  && stepOf(newJob) === "waiting" && !newJob.job?.job_id && !newJob.preparation?.job_id);

function stoppedReason(data, part) {
  const payload = payloadOf(data, part);
  const reason = {
    preparation: () => plainProblem(payload, payload?.recovery?.reason || "Preparing the drawing set stopped."),
    reading: () => pageReadingProblem(payload),
    equipment: () => plainProblem(payload, "Finding the equipment stopped."),
    rooms: () => plainProblem(payload, "Tracing the rooms stopped before it finished."),
    envelope: () => {
      const steps = payload?.failed_steps || [];
      return steps.length ? `${steps.map((row) => row.label).join(" and ")} stopped.` : "The room and site review stopped part-way.";
    },
    supervisor: () => plainProblem(payload, "Checking the building model stopped."),
    calculation: () => plainProblem(payload, "Working out the building load stopped."),
  }[part]();
  return `${reason} ${SAFE}`;
}

// What the stage list asks the person to do in each part, as the step panel shows it: never a tick, never plain
// waiting. Its control is the stage's own (stageAction), or the Fix link the stage list shows. "soft" asks leave the
// load worked out (a queued drawing question, a model check stopped at its limit): the read still counts as done.
function needsYou(data, part) {
  const payload = payloadOf(data, part);
  if (!payload || part === "preparation" || working(payload) || stepOf(payload) === "failed") return null;
  const action = stageAction(payload, part);
  if (part === "calculation") {
    if (!payload.offerStart) return null;
    return { line: "The building load hasn't started. Calculate now works it out from the saved drawing evidence.", action, soft: false };
  }
  if (part === "rooms" && Number(payload.waiting_tasks) > 0 && !payload.follow_up_sender && ["done", "waiting"].includes(stepOf(payload))) {
    const count = Number(payload.waiting_tasks);
    return { line: payload.recovery?.reason || `${plural(count, "drawing question")} ${count === 1 ? "is" : "are"} waiting to be sent.`,
      action, soft: true };
  }
  if (part === "supervisor" && stepOf(payload) === "done" && payload.stopped_at_limit) {
    const left = gapsLeft(payload);
    return { line: `The model check stopped at its limit with ${left ? plural(left, "gap") : "gaps"} still open. The load uses labelled estimates for them until you fix them.`,
      action: null, next: "fix", label: "Fix the remaining rooms", soft: true };
  }
  if (stepOf(payload) === "waiting" && payload.recovery?.label === "Try again") {
    // Finished before, but out of date now (a "stale" run): it waits for the person, not for an earlier step.
    const line = part === "envelope"
      ? "The drawings or inputs changed after the room names and site were checked. Try again to check them again; the earlier result is kept until then."
      : "The drawings or inputs changed after this ran. Try again to run it again; the earlier result is kept until then.";
    return { line, action, soft: false };
  }
  return null;
}

const roomsByLevel = (plan) => {
  const levels = new Map();
  for (const room of plan?.rooms || []) {
    const level = String(room.level || "").trim() || "Floor";
    const entry = levels.get(level) || { total: 0, traced: 0 };
    entry.total += 1;
    if (room.has_outline) entry.traced += 1;
    levels.set(level, entry);
  }
  return levels;
};
// Floors from the bottom up (basement, ground, first, ...); anything else keeps its place after them.
const FLOOR_ORDER = [/basement|cellar/i, /lower ground/i, /ground/i, /\bfirst\b|level 1\b/i, /\bsecond\b|level 2\b/i, /\bthird\b|level 3\b/i];
const floorRank = (level) => {
  const rank = FLOOR_ORDER.findIndex((pattern) => pattern.test(level));
  return rank < 0 ? FLOOR_ORDER.length : rank;
};
const levelName = (level) => (/^(floor|level)$/i.test(level) ? "Floor" : /floor|level|roof/i.test(level) ? level : `${level} floor`);

function pagesLine(data, state) {
  const reading = data.reading || {};
  const total = Number(reading.page_count ?? reading.total) || 0;
  const read = Number(reading.pages_read ?? reading.read ?? reading.pages_done) || 0;
  if (state === "done") {
    const schedule = (reading.pages || []).some((page) => /schedule/i.test(page.page_type || ""));
    return `${plural(total || read, "page")} read${schedule ? " · schedule found" : ""}`;
  }
  if (state === "now") {
    if (stepOf(data.reading) !== "waiting" && working(data.reading) && total) return `Reading page ${Math.min(read + 1, total)} of ${total}`;
    return data.newJob?.step_label || reading.step_label || "Reading the PDF";
  }
  return "Starts when you press Start reading";
}

function traceLine(data, state) {
  if (state === "wait") return "Starts after the pages are read";
  const levels = roomsByLevel(data.plan);
  if (levels.size && state === "done") {
    const traced = [...levels.values()].filter((count) => count.traced > 0);
    if (traced.length) {
      const rooms = traced.reduce((sum, count) => sum + count.traced, 0);
      return `${plural(rooms, "room")} on ${plural(traced.length, "floor")}`;
    }
  }
  if (levels.size) {
    return [...levels].sort(([a], [b]) => floorRank(a) - floorRank(b)).map(([level, count]) => {
      const name = levelName(level);
      // Rooms with an outline, so the count agrees with the plan beside it.
      return count.traced === 0 && state === "now" ? `${name}: tracing now` : `${name}: ${plural(count.traced, "room")}`;
    }).join(" · ");
  }
  if (state === "now") {
    const rooms = data.rooms || {};
    return rooms.current_task_label ? `${rooms.current_task_label}${rooms.current_target ? ` (${String(rooms.current_target).replace("page-", "page ")})` : ""}` : "Tracing now";
  }
  return `${plural(Number(data.rooms?.answered) || 0, "drawing check")} answered`;
}

function checkLine(data, state) {
  if (state === "wait") return "Starts after the rooms are traced";
  if (state === "now") return data.supervisor && working(data.supervisor) ? (data.supervisor.step_label || "Checking the building model") : "Checking room names and the site";
  const site = data.plan?.status?.weather_location || data.plan?.status?.weather_ai_pick || "";
  // The names still to confirm are counted by the job summary (the page adds them), so one number shows per screen.
  return site ? `Site: ${site} weather` : "Room names and the site are checked";
}

function loadLine(data, state) {
  if (state === "wait") return "Starts when the checks finish";
  if (state === "now") return data.calculation?.step_label || "Working out the load";
  const left = (data.calculation?.readiness?.exceptions || []).length;
  return `Building load ready${left ? ` · ${left === 1 ? "1 room needs an answer" : `${left} rooms need an answer`}` : ""}`;
}

export function readSteps(data) {
  const parts = GROUPS.map((group) => group.parts.map((part) => stateOfPart(data, part)));
  const anyRunning = parts.some((states) => states.includes("now"));
  let progressed = false;     // a done step came before: the first waiting step after it shows its line and control
  return GROUPS.map((group, index) => {
    const states = parts[index];
    const asks = group.parts.map((part) => needsYou(data, part));
    // A soft ask (the load is worked out) counts only when every other part of the group is done; an unfinished
    // sibling wins, with its own control.
    const ask = asks.find((item, at) => item && (!item.soft || states.every((value, other) => other === at || value === "done")));
    const stoppedPart = group.parts[states.indexOf("stopped")];
    const state = states.includes("now") ? "now" : stoppedPart ? "stopped" : ask ? "action"
      : states.every((value) => value === "done") ? "done" : "wait";
    let line = state === "action" ? ask.line
      : { pages: pagesLine, trace: traceLine, check: checkLine, load: loadLine }[group.key](data, state);
    let note = null;
    let action = null;
    let next = null;
    let label = null;
    let soft = false;
    if (stoppedPart) {
      // Stopped, or (E) stopped beside a part that is still working: its reason and its own control.
      action = stageAction(payloadOf(data, stoppedPart), stoppedPart);
      if (state === "stopped") line = stoppedReason(data, stoppedPart);
      else note = stoppedReason(data, stoppedPart);
    } else if (state === "action") {
      ({ action, next = null, label = null, soft } = ask);
    } else if (group.key === "pages" && state === "wait" && startedWithoutRun(data.newJob)) {
      // Start was pressed but preparation has no run yet: not stopped, but its own Check and resume covers it.
      line = "Getting ready to read the pages";
      action = stageAction(data.newJob, "preparation");
    } else if (state === "wait" && progressed && !anyRunning) {
      // C: nothing is running and this is the next step; if it carries a recovery action, offer it.
      const part = group.parts[states.indexOf("wait")];
      const offered = stageAction(payloadOf(data, part), part);
      if (offered && !offered.disabled) {
        action = offered;
        line = payloadOf(data, part)?.recovery?.reason || `This step should start by itself; if it doesn't, use ${offered.label}.`;
      }
    }
    if (state === "wait") progressed = false;
    if (state === "done") progressed = true;
    return { key: group.key, title: group.title, state, line, note, retry: asRetry(action), label: label || action?.label || null,
      disabled: Boolean(action?.disabled), next, soft };
  });
}

const startedAt = (value) => {
  const time = Date.parse(value || "");
  return Number.isFinite(time) ? time : null;
};
const minutes = (count) => plural(Math.max(1, Math.round(count)), "minute");

export function readHeader(data, now = Date.now()) {
  const steps = readSteps(data);
  const stopped = steps.find((step) => step.state === "stopped");
  if (steps.some((step) => step.state === "now")) {
    const starts = [data.newJob?.job, data.reading, data.rooms, data.envelope, data.supervisor, data.calculation]
      .filter((payload) => partState(payload, "") === "now" || payload === data.newJob?.job && working(data.newJob))
      .map((payload) => startedAt(payload?.started_at)).filter((time) => time !== null);
    const first = starts.length ? Math.min(...starts) : null;
    const ago = first === null ? "" : Math.floor(Math.max(0, now - first) / 60000);
    const started = first === null ? "Started a moment ago" : ago < 1 ? "Started less than a minute ago" : `Started ${plural(ago, "minute")} ago`;
    return { state: "running", title: "Archie is reading the drawings",
      line: `${started} · usually ${usualRead(data.newJob?.usual_minutes)}. You can close this page; it keeps going.` };
  }
  if (stopped) return { state: "stopped", title: "Archie stopped", line: stopped.line };
  if (steps.some((step) => step.state === "action" && !step.soft)) {
    // The step says what is needed; the header only says that something is.
    return { state: "action", title: "Archie needs you", line: "One step needs you before Archie can carry on." };
  }
  // I: the load is worked out; a soft ask (a model check at its limit, a waiting drawing question) is named as next.
  const soft = steps.find((step) => step.state === "action" && step.soft);
  if (steps.every((step) => step.state === "done" || step.state === "action" && step.soft)) {
    const stages = [data.newJob?.job, data.reading, data.rooms, data.envelope, data.supervisor, data.calculation];
    const starts = stages.map((payload) => startedAt(payload?.started_at)).filter((time) => time !== null);
    const ends = stages.map((payload) => startedAt(payload?.finished_at)).filter((time) => time !== null);
    const span = starts.length && ends.length ? Math.max(...ends) - Math.min(...starts) : null;
    // Wall-clock from the first start to the last finish; over 60 minutes (a later recalculation) or no timestamps: left out.
    const took = span !== null && span >= 0 && span <= 60 * 60000 ? `Took ${minutes(span / 60000)}. ` : "";
    const next = !soft ? "check the rooms Archie wasn't sure about." : soft.next === "fix"
      ? "fix the rooms the model check left open." : "send the drawing question that is waiting.";
    return { state: "done", title: "The drawings are read", line: `${took}Next, ${next}` };
  }
  if (!data.newJob?.awaiting_start && steps.some((step) => step.state === "done")) {
    const offered = steps.find((step) => step.retry);
    return { state: "waiting", title: "Waiting to carry on", line: offered
      ? "Some steps are done; the next one should start by itself."
      : "Some steps are done; the next one hasn't begun yet. Nothing needs you now." };
  }
  return { state: "waiting", title: "Waiting to read the drawings",
    line: data.newJob?.awaiting_start ? "Archie starts when you press Start reading." : "Archie hasn't started reading yet." };
}
