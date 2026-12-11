# Review desk redesign Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.
> Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Rebuild the job workspace as the "review desk" in `~/Documents/archie-redesign/combined/` (spec `DESIGN.md`,
mockups `mockup/index.html` and `mockup/report.html`): three stages, an always-visible load strip, the plan beside a
short list of questions, a save bar, and the report as a finished A4 page.

**Architecture:** Frontend only, in the existing plain-JS modules (`frontend/js/job/*.js`) and `frontend/css/job.css`,
plus two additive read-only backend fields (summary coverage, window marks for the plan). Every number still comes
from the saved result; nothing is calculated in the browser. Old routes keep working and land on the matching stage.

**Tech stack:** Plain ES modules, CSS custom properties, SVG; Python 3.12 backend; Playwright (headless) and
`unittest`.

**Spec:** `~/Documents/archie-redesign/combined/DESIGN.md` (owner approved building it now, 12 Dec 2026, as the one
exception to the freeze; afterwards no more big rebuilds or features).

## Global constraints

- No frameworks. Colours from the spec's token table (already the app's graphite/blueprint scheme); font stays Manrope
  (the app's licensed face, `frontend/DESIGN.md`), sizes 13/15/17/21 and 64 for the load figure.
- Graphite for everything clickable; blueprint blue `#2160A8` only for drawing lines; amber only as a bar, outline or
  soft fill, never text; red for missing or stopped.
- No calculation values or methods change. A missing value is unknown, never zero.
- Never delete, skip or loosen a test. A test of UI the redesign removes (four numbered steps, the "Check the house"
  sub-tabs) is changed deliberately, and each one is listed in the PR with its reason.
- Keep the data hooks other tests and screens rely on: `data-answer-total`, `data-answer-badge`, `data-answer-note`,
  `data-todo`, `data-todo-kind`, `data-rooms-counted`, `data-uncounted`, `.job-todo-act`, room links
  `#/job/<id>/rooms/<room_id>`.
- Headless Playwright only. No paid AI. Saved jobs under `output/` are read, never written.

## Review focus

1. A job still reading its drawings (no plan, no load): the Review and Report stages must say what is missing, not
   show an empty desk or a 0 kW.
2. A shop job (not a house): no window coverage cell judged as missing; the cell says windows aren't checked for
   shops.
3. A job with one floor, or rooms with no outline: no floor toggle; untraced rooms still listed in All rooms.
4. 390 px wide: the desk stacks (plan, then questions); the save bar doesn't cover the last question.
5. A save that fails: the question keeps its inputs and shows the error; the save bar count doesn't change.

## What is not built (needs new backend features; after the freeze)

Issued reports frozen as numbered revisions; the "Enter windows by hand" grid; separate origin/checked marks on every
value; Undo of a saved fix; new checks that create questions (a printed name no traced room carries, an area far from
the printed dimensions). Questions come from the to-dos the summary already makes.

---

### Task 1: Backend data for the strip and the plan

**Files:** Modify `backend/job_summary_service.py`, `backend/job_plan_service.py`, `backend/house_windows_service.py`.
Test `tests/test_review_desk_data.py`.

**Produces:**
- `/api/job-summary` gains `coverage`: a list of five `{key, label, tone, text}` with key in
  `rooms|names|windows|site|people`, tone in `ok|warn|stop|todo`.
  - rooms: `"{counted} of {found} cooled rooms counted"`; ok when equal and found > 0, stop when any to-do of kind
    `room_area|room_not_counted|unnamed_floor` exists, else warn.
  - names: count of to-dos of kind `split_room|outline_overlap|drawing_findings`; ok "Checked" when 0, else warn
    "{n} to confirm".
  - windows (house): `"{placed} of {in_schedule} on walls"`; ok when coverage `placed`, warn when some on walls, stop
    when none or unresolved; todo "Not read yet" when no scan. Shop: todo "Not checked for shops".
  - site: warn when a `site|weather` to-do exists ("Confirm the site"), else ok with the weather location text.
  - people: ok "Included" when state is `current|stale` and not building-only, todo "Typical values, not checked"
    when the result uses typical values, stop "Not included yet" when building-only.
- `/api/job-plan` gains `windows`: `[{mark, page, state: "placed"|"missing", trace_id, edge_index, tag: {x, y}}]` from
  `house_windows.json` (placed rows give trace and edge; missing rows give the tag position when saved).
- `house_windows_service` keeps `tag_position` on unplaced rows (no version bump: older scans lack it and simply draw
  no dash).

- [ ] Write failing tests: coverage for a house with 0/19 on walls (windows tone stop), 18/19 (warn), placed (ok);
  a shop (windows todo); a building-only result (people stop). Plan windows: a placed row maps to trace and edge; an
  unplaced row with a tag keeps x/y.
- [ ] Implement; run `python3 -m unittest tests.test_review_desk_data tests.test_job_summary_service`.
- [ ] Commit.

### Task 2: The frame: top bar and three stages

**Files:** Modify `frontend/js/job/frame.js`, `frontend/js/job/app.js`, `frontend/js/job/api.js`, `frontend/css/job.css`.
Test `frontend/tests/review-desk-frame.spec.mjs`; deliberate updates to `job-steps.spec.mjs` and step/tab lines in
other specs.

- Top bar: logo, "Jobs / {name} {address}", stages Read, Review, Report (dot: done green, current graphite, a stage
  with a problem shows a red dot), Export (disabled with the not-ready reason as its title until ready).
- Routes: `drawings` → Read; `house|rooms|operating|fix|phase1|phase2` → Review; `results|system` → Report;
  `details` keeps its own page. Old links keep working.
- No sub-tabs; Review's secondary screens (People and equipment, Edit all rooms) are reached from the strip and the
  room card.

- [ ] Failing Playwright test: three stages with the right current stage per route; Export disabled with the reason;
  no `.job-subtabs`.
- [ ] Implement; update the step tests that asserted four numbered steps (list them in the PR).
- [ ] Run `npx playwright test`; commit.

### Task 3: The load strip

**Files:** `frontend/js/job/summary.js`, `frontend/css/job.css`. Test `frontend/tests/review-desk-strip.spec.mjs`.

- Figure 64 px, hollow until ready (existing rule), unit "kW"; a pill (Ready for sizing / Not ready for sizing /
  Out of date / Updating / Not calculated); one sentence (the not-ready reason or completeness text).
- Five coverage cells from `summary.coverage`, coloured bar on top; clicking a cell filters the Questions list to it
  (`data-filter`); clicking again clears the filter.
- The "N things to check" toggle and the to-do list above the page go: the questions live in the Review pane.

- [ ] Failing test with a mocked summary: five cells with tones; hollow figure when not ready; clicking Windows filters.
- [ ] Implement; run Playwright; commit.

### Task 4: The review desk

**Files:** `frontend/js/job/rooms.js` (layout), new `frontend/js/job/desk.js` (questions and all-rooms views),
`frontend/js/job/plan.js` (status fills, window marks, selection), `frontend/css/job.css`.
Test `frontend/tests/review-desk.spec.mjs`.

- Left (about 65%): floor toggle (only with two or more floors), the source line (sheet and how the scale was
  checked, from the page data), the plan SVG and a legend (Read and checked, Archie needs your eye, Not cooled,
  Window in the schedule not on a wall).
  - Fine rooms white, rooms a question is about amber outline and soft fill, not-cooled grey, selected outlined in
    graphite. Placed windows a short blue mark on their wall edge; missing windows red dashes at their tag.
- Right (460 px): `Questions | All rooms` toggle.
  - Questions: "{n} things to check", one line "Biggest effect on the load first." Each to-do is an item: red bar for
    `blocks`, amber otherwise; title, one sentence, at most two buttons (its existing actions: area input, rename,
    cooled, use, link, retry). A saved item turns green with what was saved.
    "{m} rooms you don't need to check" collapses the cooled rooms with no to-do.
  - All rooms: compact list (name, area, kW, status) for every room, untraced ones included.
  - Selecting a room (plan or list) opens its card in the pane: name (inline rename), use, area and its source,
    height, kW, "How this was worked out" (the existing surface table) behind a details element; "Back to questions".
- Clicking a question highlights its room on the plan; clicking a room shows its questions first.

- [ ] Failing test on the sample-house fixture: plan and pane both render; a question's room is amber; clicking a
  room opens its card; All rooms lists untraced rooms; a 390 px viewport stacks.
- [ ] Implement; run Playwright; commit.

### Task 5: The save bar

**Files:** `frontend/js/job/summary.js`, `frontend/js/job/frame.js`, `frontend/css/job.css`.
Test in `review-desk-strip.spec.mjs`.

- A bar fixed to the bottom while the load is out of date or building-only: "The load hasn't been updated since the
  last change." (or the update to-do's title) with "Update the load" (runs the existing recalculation, shows
  progress, then refreshes). Saving a fix never starts a calculation by itself.
- Page content gets bottom padding so the bar covers nothing.

- [ ] Failing test: stale summary shows the bar; current hides it; the button posts one calculation request.
- [ ] Implement; run Playwright; commit.

### Task 6: The Read stage

**Files:** `frontend/js/job/drawings.js`, `frontend/css/job.css`. Test `frontend/tests/review-desk-read.spec.mjs`.

- Running: "Archie is reading the drawings. About 10 to 20 minutes; you can close this page." with pages read and the
  current step in one line.
- Stopped: "Stopped. Nothing is running." with the reason and Retry at the top of the page.
- Done: "The drawings are read." with "Go to Review".
- The stage list, AI task detail and gaps move behind "How this was worked out".

- [ ] Failing tests for running, stopped (retry button first in the main content) and done.
- [ ] Implement; run Playwright; commit.

### Task 7: The Report stage

**Files:** `frontend/js/job/results.js`, `frontend/js/job/system.js`, `frontend/css/job.css`.
Test `frontend/tests/review-desk-report.spec.mjs`.

- An A4 page (210 × 297 mm at screen scale, white sheet on grey) as in `mockup/report.html`: job and address, the
  whole-house kW, suggested system (from the existing design data when available), room table (area, peak kW, W/m²),
  design conditions, the drawings it is based on, prepared by.
- Not ready: every page stamped "Draft: not for sizing" with the not-ready reason; Export reads "Export a draft".
- Print styles: only the sheet prints. Existing result panels (hourly profile, surfaces, range, architect questions)
  follow under "Appendix".

- [ ] Failing tests: ready result shows the sheet without a stamp; not ready shows the stamp and reason.
- [ ] Implement; run Playwright; commit.

### Task 8: Jobs list, details and secondary screens in the new frame

**Files:** `frontend/js/job/jobs.js`, `editors.js`, `operating.js`, `fix.js`, `frontend/css/job.css`.

- Same top bar on Jobs (no stages) and details; People and equipment and Edit all rooms render inside Review with a
  "Back to the desk" link. Spacing and borders per the spec (rules, not shadowed cards).

- [ ] Run the existing tests for these screens; fix only layout regressions; commit.

### Task 9: Verify and hand over

- [ ] `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=. python3 tools/mandatory_smoke_gate.py` exits 0.
- [ ] `cd frontend && npx playwright test` passes.
- [ ] Headless screenshots of the latest sample-house job (copy of its folder served by a private server) at 1440 and
  390 px, beside the mockup.
- [ ] Codex read-only review of the whole branch; fix real findings test-first.
- [ ] Open one PR, unmerged, listing every deliberately changed test.
