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

// "done" | "now" | "wait" | "stopped" for one stage payload.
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
// What a retry posts besides the project and the action: the calculation re-runs the Read page's Phase 1 load, the
// equipment search its one kind (the same bodies the stage list's own Try again buttons send).
const RETRY_EXTRAS = {
  calculation: { phase: "phase1_base_room", reviewer: "Job workspace" },
  equipment: { kinds: ["equipment_appliances"] },
};
const payloadOf = (data, part) => (part === "preparation" ? data?.newJob : data?.[part]);
const stateOfPart = (data, part) => (part === "preparation" ? preparationState(data?.newJob) : partState(data?.[part], part));

// A started job whose preparation has not made a run yet (Start was just pressed): waiting, never stopped.
const startedWithoutRun = (newJob) => Boolean(newJob && !newJob.awaiting_start && !newJob.drawings_ready
  && stepOf(newJob) === "waiting" && !newJob.job?.job_id && !newJob.preparation?.job_id);

function stoppedReason(data, part) {
  const payload = payloadOf(data, part);
  const reason = {
    preparation: () => plainProblem(payload, payload?.error || payload?.recovery?.reason || "Preparing the drawing set stopped."),
    reading: () => pageReadingProblem(payload),
    equipment: () => plainProblem(payload, "Finding the equipment stopped."),
    rooms: () => plainProblem(payload, "Tracing the rooms stopped before it finished."),
    envelope: () => {
      const steps = payload?.failed_steps || [];
      return steps.length ? `${steps.map((row) => row.label).join(" and ")} stopped.` : "Checking the room names and site stopped.";
    },
    supervisor: () => plainProblem(payload, "Checking the building model stopped."),
    calculation: () => plainProblem(payload, "Working out the building load stopped."),
  }[part]();
  return `${reason} ${SAFE}`;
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
  const toConfirm = (data.envelope?.stages || []).reduce((sum, row) => sum + (Number(row.summary?.needs_review_count) || 0), 0);
  const parts = [];
  if (site) parts.push(`Site: ${site} weather`);
  if (toConfirm) parts.push(`${plural(toConfirm, "item")} to confirm`);
  return parts.join(" · ") || "Room names and the site are checked";
}

function loadLine(data, state) {
  if (state === "wait") return "Starts when the checks finish";
  if (state === "now") return data.calculation?.step_label || "Working out the load";
  const left = (data.calculation?.readiness?.exceptions || []).length;
  return `Building load ready${left ? ` · ${left === 1 ? "1 room needs an answer" : `${left} rooms need an answer`}` : ""}`;
}

export function readSteps(data) {
  return GROUPS.map((group) => {
    const states = group.parts.map((part) => stateOfPart(data, part));
    const state = states.includes("stopped") ? "stopped" : states.every((value) => value === "done") ? "done"
      : states.includes("now") ? "now" : "wait";
    let line = { pages: pagesLine, trace: traceLine, check: checkLine, load: loadLine }[group.key](data, state);
    let retry = null;
    if (state === "stopped") {
      const part = group.parts[states.indexOf("stopped")];
      line = stoppedReason(data, part);
      retry = { endpoint: ENDPOINTS[part], action: "retry", ...(RETRY_EXTRAS[part] || {}) };
    } else if (group.key === "pages" && state === "wait" && startedWithoutRun(data.newJob)) {
      // Start was pressed but preparation has no run yet: not stopped, but the same restart covers it.
      line = "Getting ready to read the pages";
      retry = { endpoint: ENDPOINTS.preparation, action: "resume" };
    }
    return { key: group.key, title: group.title, state, line, retry };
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
      line: `${started} · usually about 5 minutes. You can close this page; it keeps going.` };
  }
  if (stopped) return { state: "stopped", title: "Archie stopped", line: stopped.line };
  if (steps.every((step) => step.state === "done")) {
    const stages = [data.newJob?.job, data.reading, data.rooms, data.envelope, data.supervisor, data.calculation];
    const starts = stages.map((payload) => startedAt(payload?.started_at)).filter((time) => time !== null);
    const ends = stages.map((payload) => startedAt(payload?.finished_at)).filter((time) => time !== null);
    const span = starts.length && ends.length ? Math.max(...ends) - Math.min(...starts) : null;
    // Wall-clock from the first start to the last finish; over 60 minutes (a later recalculation) or no timestamps: left out.
    const took = span !== null && span >= 0 && span <= 60 * 60000 ? `Took ${minutes(span / 60000)}. ` : "";
    return { state: "done", title: "The drawings are read",
      line: `${took}Next, check the rooms Archie wasn't sure about.` };
  }
  return { state: "waiting", title: "Waiting to read the drawings",
    line: data.newJob?.awaiting_start ? "Archie starts when you press Start reading." : "Archie hasn't started reading yet." };
}
