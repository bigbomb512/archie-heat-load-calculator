import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { readSteps, readHeader, pageReadingProblem } from "../js/job/read-steps.js";

const load = (name) => JSON.parse(readFileSync(new URL(`./fixtures/read-steps/${name}.json`, import.meta.url)));
const finished = () => load("finished-from-demo-job");
const states = (data) => readSteps(data).map((step) => `${step.key}:${step.state}`);

test("finished job gives four done steps", () => {
  const steps = readSteps(finished());
  assert.deepEqual(steps.map((step) => step.title), [
    "Read the pages", "Trace the rooms and windows", "Check room names and the site", "Work out each room's load"]);
  assert.deepEqual(steps.map((step) => step.state), ["done", "done", "done", "done"]);
  assert.match(steps[0].line, /^9 pages read/);
  assert.match(steps[1].line, /Ground floor: \d+ rooms/);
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
  assert.equal(trace.retry.action, "retry");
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

test("no AI key: the stopped reading uses the existing AI-key message", () => {
  const problem = "No OPENROUTER_API_KEY is set on this server, so the pages can't be read.";
  const key = "The AI key on this computer was refused (it may have expired). Replace the key, restart Archie, then try again.";
  assert.equal(pageReadingProblem({ problem }), key);
  assert.equal(pageReadingProblem({ problem: "boom" }), "Reading the pages stopped before it finished. Try again to continue.");
  const data = finished();
  data.reading = { ...data.reading, step_state: "failed", problem, recovery: { action: "resume", label: "Try again", reason: "" } };
  const [pages] = readSteps(data);
  assert.equal(pages.state, "stopped");
  assert.ok(pages.line.startsWith(key));
  assert.equal(pages.retry.endpoint, "/api/page-reading");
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
