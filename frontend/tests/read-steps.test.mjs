import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { readSteps, readHeader, pageReadingProblem, stageAction, groupedGaps } from "../js/job/read-steps.js";

const load = (name) => JSON.parse(readFileSync(new URL(`./fixtures/read-steps/${name}.json`, import.meta.url)));
const finished = () => load("finished-from-demo-job");
const states = (data) => readSteps(data).map((step) => `${step.key}:${step.state}`);

test("finished job gives four done steps", () => {
  const steps = readSteps(finished());
  assert.deepEqual(steps.map((step) => step.title), [
    "Read the pages", "Trace the rooms and windows", "Check room names and the site", "Work out each room's load"]);
  assert.deepEqual(steps.map((step) => step.state), ["done", "done", "done", "done"]);
  assert.match(steps[0].line, /^9 pages read/);
  assert.match(steps[1].line, /^\d+ rooms on 2 floors$/);   // ruling, fix round 1: was /Ground floor: \d+ rooms/
  assert.match(steps[3].line, /^Building load ready · 1 room needs an answer$/);
  assert.ok(steps.every((step) => step.retry === null));
  assert.equal(readHeader(finished()).state, "done");
  assert.equal(readHeader(finished()).title, "The drawings are read");
});

test("equipment not needed counts as done", () => {
  const data = finished();          // the real payload: nothing to find, step_state still "waiting"
  assert.equal(data.equipment.step_state, "waiting");
  assert.equal(readSteps(data)[0].state, "done");
  data.equipment = { status: "not_needed", step_state: "waiting" };
  assert.equal(readSteps(data)[0].state, "done");
  data.equipment = { status: "partial", step_state: "done" };
  assert.equal(readSteps(data)[0].state, "done");
});

test("rooms working gives trace now and check wait", () => {
  const data = load("rooms-working-derived-from-demo-job");
  assert.deepEqual(states(data), ["pages:done", "trace:now", "check:wait", "load:wait"]);
  assert.match(readSteps(data)[1].line, /First floor: tracing now/);
  assert.equal(readHeader(data).state, "running");
});

test("stopped rooms step gives a retry for /api/drawing-tasks", () => {
  const data = load("rooms-stopped-derived-from-demo-job");
  const [, trace] = readSteps(data);
  assert.equal(trace.state, "stopped");
  assert.equal(trace.retry.endpoint, "/api/drawing-tasks");
  // Phase B fix wave (finding A): the step sends the stage's own recovery action, as the stage list does (was "retry").
  assert.equal(trace.retry.action, "resume");
  assert.match(trace.line, /Nothing is lost; Archie carries on from where it stopped\.$/);
  const header = readHeader(data);
  assert.equal(header.state, "stopped");
  assert.equal(header.title, "Archie stopped");
  assert.equal(header.line, trace.line);
});

test("header minutes come from started_at", () => {
  const data = load("rooms-working-derived-from-demo-job");
  data.rooms.started_at = "2026-12-16T10:00:00+11:00";
  const now = Date.parse("2026-12-16T10:03:30+11:00");
  const header = readHeader(data, now);
  assert.equal(header.title, "Archie is reading the drawings");
  assert.match(header.line, /^Started 3 minutes ago · usually about 5 minutes\. You can close this page; it keeps going\.$/);
});

test("no AI key: the stopped reading says no key is set, not that it was refused", () => {
  const problem = "No OPENROUTER_API_KEY is set on this server, so the pages can't be read.";
  const missing = "Archie has no AI key set up, so it can't read the pages. Add a key, then try again.";
  const refused = "The AI key on this computer was refused (it may have expired). Replace the key, restart Archie, then try again.";
  assert.equal(pageReadingProblem({ problem }), missing);
  assert.equal(pageReadingProblem({ problem: "401 invalid api key" }), refused);
  assert.equal(pageReadingProblem({ problem: "boom" }), "Reading the pages stopped before it finished. Try again to continue.");
  const data = finished();
  data.reading = { ...data.reading, step_state: "failed", problem, recovery: { action: "resume", label: "Try again", reason: "" } };
  const [pages] = readSteps(data);
  assert.equal(pages.state, "stopped");
  assert.ok(pages.line.startsWith(missing));
  assert.equal(pages.retry.endpoint, "/api/page-reading");
});

test("done header: minutes run from the first started_at to the last finished_at", () => {
  const data = finished();
  const stamp = { newJob: ["job"], reading: [], rooms: [], envelope: [], supervisor: [], calculation: [] };
  for (const name of Object.keys(stamp)) {
    const target = name === "newJob" ? data.newJob.job : data[name];
    target.started_at = "2026-12-16T10:00:00+11:00";
    target.finished_at = "2026-12-16T10:01:00+11:00";
  }
  data.calculation.finished_at = "2026-12-16T10:07:20+11:00";
  data.rooms.seconds = 5;           // per-stage seconds are not summed
  assert.equal(readHeader(data).line, "Took 7 minutes. Next, check the rooms Archie wasn't sure about.");
  data.calculation.finished_at = "2026-12-16T10:00:10+11:00";
  data.reading.finished_at = data.newJob.job.finished_at = data.rooms.finished_at = data.envelope.finished_at = data.supervisor.finished_at = "2026-12-16T10:00:10+11:00";
  assert.equal(readHeader(data).line, "Took 1 minute. Next, check the rooms Archie wasn't sure about.");
});

test("done header: a span over 60 minutes leaves the time out", () => {
  const header = readHeader(finished());      // the real demo job: first start to last finish is about 22 hours
  assert.equal(header.state, "done");
  assert.equal(header.line, "Next, check the rooms Archie wasn't sure about.");
});

test("done header: missing timestamps leave the time out", () => {
  const data = finished();
  for (const payload of [data.newJob.job, data.reading, data.rooms, data.envelope, data.supervisor, data.calculation]) {
    delete payload.started_at;
    delete payload.finished_at;
  }
  assert.equal(readHeader(data).line, "Next, check the rooms Archie wasn't sure about.");
});

test("started with no preparation run reads as waiting, with a retry on the pages step", () => {
  const data = finished();
  data.newJob = { awaiting_start: false, state: "not_started", step_state: "waiting", drawings_ready: false, job: {}, preparation: {},
    recovery: { action: "resume", label: "Check and resume", reason: "" } };
  data.reading = { step_state: "waiting", status: "none" };
  for (const key of ["rooms", "envelope", "supervisor", "calculation"]) data[key] = { step_state: "waiting" };
  const [pages] = readSteps(data);
  assert.equal(pages.state, "wait");
  assert.deepEqual(pages.retry, { endpoint: "/api/new-job", action: "resume" });
  assert.equal(readHeader(data).state, "waiting");
  assert.notEqual(readHeader(data).title, "Archie stopped");
});

test("a job before Start is waiting and has no retry", () => {
  const data = finished();
  data.newJob = { awaiting_start: true, state: "not_started", step_state: "waiting", drawings_ready: false, job: {}, preparation: {} };
  data.reading = { step_state: "waiting" };
  assert.equal(readSteps(data)[0].retry, null);
  assert.match(readHeader(data).line, /Start reading/);
});

test("done header: exactly 60 minutes still shows the time, 61 does not", () => {
  const data = finished();
  for (const payload of [data.newJob.job, data.reading, data.rooms, data.envelope, data.supervisor, data.calculation]) {
    payload.started_at = "2026-12-16T10:00:00+11:00";
    payload.finished_at = "2026-12-16T10:00:00+11:00";
  }
  data.calculation.finished_at = "2026-12-16T11:00:00+11:00";
  assert.match(readHeader(data).line, /^Took 60 minutes\. /);
  data.calculation.finished_at = "2026-12-16T11:01:00+11:00";
  assert.doesNotMatch(readHeader(data).line, /Took/);
});

test("finished check step names the site's weather from the plan", () => {
  const [, , check] = readSteps(finished());
  assert.match(check.line, /^Site: Sydney weather\b/);
});

test("a stopped step sends exactly what the stage list's own control sends", () => {
  const data = finished();
  data.calculation = { ...data.calculation, step_state: "failed", readiness: { ready: true }, recovery: { label: "Try again" } };
  assert.deepEqual(readSteps(data)[3].retry, { endpoint: "/api/job-calculation", phase: "phase1_base_room", reviewer: "Job workspace" });
  const other = finished();
  other.equipment = { status: "failed", step_state: "failed", recovery: { action: "resume", label: "Try again" } };
  assert.deepEqual(readSteps(other)[0].retry, { endpoint: "/api/page-extraction", action: "resume", kinds: ["equipment_appliances"] });
  const envelope = finished();
  envelope.envelope = { status: "failed", step_state: "failed", recovery: { action: "resume", label: "Try again" } };
  const check = readSteps(envelope)[2];
  assert.deepEqual(check.retry, { endpoint: "/api/skill-workflow", action: "resume", scope: "phase1_envelope" });
  assert.equal(check.label, "Try again");
  assert.equal(check.line, "The room and site review stopped part-way. Nothing is lost; Archie carries on from where it stopped.");
  // The same function gives the stage list its control.
  assert.deepEqual(stageAction(envelope.envelope, "envelope"),
    { label: "Try again", endpoint: "/api/skill-workflow", body: { action: "resume", scope: "phase1_envelope" }, disabled: false });
});

test("finished trace line counts the traced rooms and their floors, as the plan does", () => {
  const data = finished();
  const traced = data.plan.rooms.filter((room) => room.has_outline);
  assert.equal(readSteps(data)[1].line, `${traced.length} rooms on 2 floors`);
});

test("while tracing, floors are listed from the ground up with their traced rooms", () => {
  const data = load("rooms-working-derived-from-demo-job");
  const ground = data.plan.rooms.filter((room) => room.level === "Ground" && room.has_outline).length;
  assert.equal(readSteps(data)[1].line, `Ground floor: ${ground} rooms · First floor: tracing now`);
  data.plan.rooms = [{ level: "Second", has_outline: true }, { level: "Basement", has_outline: true }, { level: "Ground", has_outline: true }];
  assert.equal(readSteps(data)[1].line, "Basement floor: 1 room · Ground floor: 1 room · Second floor: 1 room");
});

test("the check step's line names the site only: the count to confirm comes from the summary", () => {
  assert.equal(readSteps(finished())[2].line, "Site: Sydney weather");
});

// Steps that need the person: never a tick, never plain waiting; each carries the stage list's own control.
const needs = (data, key) => readSteps(data).find((step) => step.key === key);

test("Calculate now offered: the load step needs you, with the Calculate now request", () => {
  const data = finished();
  data.calculation = { status: "none", step_state: "waiting", readiness: { ready: true }, offer_start: true, offerStart: true };
  const load = needs(data, "load");
  assert.equal(load.state, "action");
  assert.equal(load.label, "Calculate now");
  assert.deepEqual(load.retry, { endpoint: "/api/job-calculation", phase: "phase1_base_room", reviewer: "Job workspace" });
  assert.match(load.line, /hasn't started/);
  const header = readHeader(data);
  assert.equal(header.state, "action");
  assert.equal(header.title, "Archie needs you");
  assert.doesNotMatch(header.line, /hasn't started/);
});

test("a stale room and site check needs you, with its Try again request", () => {
  const data = finished();
  data.envelope = { status: "stale", step_state: "waiting", recovery: { action: "resume", label: "Try again", reason: "" } };
  const check = needs(data, "check");
  assert.equal(check.state, "action");
  assert.equal(check.label, "Try again");
  assert.deepEqual(check.retry, { endpoint: "/api/skill-workflow", action: "resume", scope: "phase1_envelope" });
  assert.match(check.line, /changed/);
  assert.equal(readHeader(data).state, "action");
});

test("a queued drawing question needs you, with Check and resume", () => {
  const data = finished();
  data.rooms = { ...data.rooms, step_state: "done", waiting_tasks: 1,
    recovery: { action: "resume", label: "Check and resume", reason: "1 drawing question added after the last run is waiting to be sent." } };
  const trace = needs(data, "trace");
  assert.equal(trace.state, "action");
  assert.equal(trace.label, "Check and resume");
  assert.deepEqual(trace.retry, { endpoint: "/api/drawing-tasks", action: "resume" });
  assert.equal(trace.line, "1 drawing question added after the last run is waiting to be sent.");
  // Sent by the model check instead: nothing for the person to do.
  data.rooms.follow_up_sender = "model check";
  assert.notEqual(needs(data, "trace").state, "action");
});

test("a model check stopped at its limit needs you, with Fix the remaining rooms", () => {
  const data = finished();
  data.supervisor = { ...data.supervisor, step_state: "done", stopped_at_limit: true, gaps_remaining: 4 };
  const check = needs(data, "check");
  assert.equal(check.state, "action");
  assert.equal(check.label, "Fix the remaining rooms");
  assert.equal(check.retry, null);
  assert.equal(check.next, "fix");
  assert.match(check.line, /4 gaps/);
});

test("waiting with steps already done never says Archie hasn't started", () => {
  const data = finished();
  data.calculation = { status: "none", step_state: "waiting", readiness: { ready: false } };
  const header = readHeader(data);
  assert.equal(header.state, "waiting");
  assert.doesNotMatch(`${header.title} ${header.line}`, /hasn't started reading/);
});

// --- Phase B fix wave ---
test("B: Calculate now follows the hinted offer, even over a done (stale) calculation", () => {
  const data = finished();
  data.calculation = { status: "done", step_state: "done", readiness: { ready: true }, offer_start: true, offerStart: true };
  const load = readSteps(data)[3];
  assert.equal(load.state, "action");
  assert.equal(load.label, "Calculate now");
  assert.deepEqual(load.retry, { endpoint: "/api/job-calculation", phase: "phase1_base_room", reviewer: "Job workspace" });
  data.calculation.offerStart = false;     // the raw field alone (Phase 1 already complete) offers nothing
  assert.notEqual(readSteps(data)[3].state, "action");
});

test("C: a waiting part that carries a recovery action shows it, never 'Nothing needs you now'", () => {
  const data = finished();
  data.rooms = { status: "none", step_state: "waiting", waiting_tasks: 1, recovery: { action: "resume", label: "Check and resume", reason: "" } };
  const trace = readSteps(data)[1];
  assert.equal(trace.state, "action");
  assert.deepEqual(trace.retry, { endpoint: "/api/drawing-tasks", action: "resume" });
  assert.doesNotMatch(readHeader(data).line, /Nothing needs you now/);
  const other = finished();
  other.supervisor = { status: "none", step_state: "waiting", recovery: { action: "resume", label: "Check and resume", reason: "" } };
  const check = readSteps(other)[2];
  assert.equal(check.state, "wait");               // the next step, not an alarm: its line and its own control show
  assert.equal(check.label, "Check and resume");
  assert.deepEqual(check.retry, { endpoint: "/api/phase1-supervisor", action: "resume" });
  assert.match(check.line, /Check and resume/);
  assert.equal(readSteps(other)[3].retry, null);   // only the first waiting step offers it
  assert.doesNotMatch(readHeader(other).line, /Nothing needs you now/);
});

test("E: a group with a working part reads as now, with the stopped part's note and control", () => {
  const data = finished();
  data.reading = { ...data.reading, step_state: "done", partial: true, recovery: { action: "resume", label: "Try again", reason: "" } };
  data.equipment = { status: "running", step_state: "active" };
  const pages = readSteps(data)[0];
  assert.equal(pages.state, "now");
  assert.match(pages.note, /Nothing is lost/);
  assert.deepEqual(pages.retry, { endpoint: "/api/page-reading", action: "resume" });
  assert.equal(readHeader(data).state, "running");
});

test("G: the model-limit step counts gaps as the stage list does", () => {
  const data = finished();
  const gap = (room, kind) => ({ room, kind, message: kind });
  const exceptions = [gap("Storage", "roof"), gap("Storage", "roof"), gap("Storage", "unknown_walls"), gap("Store", "room_use"), gap("Kitchen", "room_area")];
  data.supervisor = { status: "done", step_state: "done", stopped_at_limit: true, gaps_remaining: 5, exceptions };
  assert.equal(groupedGaps(exceptions).reduce((sum, row) => sum + row.count, 0), 4);
  assert.match(readSteps(data)[2].line, /with 4 gaps still open/);
});

test("I: a model check at its limit or a queued question, with all else done, reads as done with what to look at", () => {
  const data = finished();
  data.supervisor = { ...data.supervisor, step_state: "done", stopped_at_limit: true, gaps_remaining: 2 };
  const header = readHeader(data);
  assert.equal(header.state, "done");
  assert.equal(header.title, "The drawings are read");
  assert.match(header.line, /Next, fix the rooms the model check left open\.$/);
  assert.equal(readSteps(data)[2].next, "fix");
  const queued = finished();
  queued.rooms = { ...queued.rooms, step_state: "done", waiting_tasks: 1, recovery: { action: "resume", label: "Check and resume", reason: "" } };
  assert.equal(readHeader(queued).state, "done");
  assert.match(readHeader(queued).line, /Next, send the drawing question that is waiting\.$/);
});

test("a stopped preparation says the recovery reason, not the raw error", () => {
  const data = finished();
  data.newJob = { step_state: "failed", drawings_ready: false, error: "Traceback: boom", recovery: { action: "resume", label: "Try again", reason: "Reading the PDF stopped when the server restarted." } };
  const pages = readSteps(data)[0];
  assert.match(pages.line, /^Reading the PDF stopped when the server restarted\. /);
  assert.doesNotMatch(pages.line, /Traceback/);
});

test("a soft ask never hides an unfinished sibling: its control wins and the read isn't done", () => {
  const data = finished();
  data.envelope = { status: "not_started", step_state: "waiting", recovery: { action: "resume", label: "Check and resume", reason: "" } };
  data.supervisor = { status: "done", step_state: "done", stopped_at_limit: true, gaps_remaining: 1 };
  const header = readHeader(data);
  assert.notEqual(header.state, "done");
  assert.notEqual(header.title, "The drawings are read");
  const check = readSteps(data)[2];
  assert.equal(check.label, "Check and resume");
  assert.deepEqual(check.retry, { endpoint: "/api/skill-workflow", action: "resume", scope: "phase1_envelope" });
});

test("header says this computer's usual read time, and 5 minutes without one", () => {
  const data = load("rooms-working-derived-from-demo-job");
  data.rooms.started_at = "2026-12-16T10:00:00+11:00";
  const now = Date.parse("2026-12-16T10:03:30+11:00");
  data.newJob = { ...(data.newJob || {}), usual_minutes: 9 };
  assert.match(readHeader(data, now).line, / · usually about 9 minutes\. /);
  data.newJob.usual_minutes = 1;
  assert.match(readHeader(data, now).line, / · usually about 1 minute\. /);
  data.newJob.usual_minutes = "x";
  assert.match(readHeader(data, now).line, / · usually about 5 minutes\. /);
});
