# First run, Review page, pilot bugs and tracing: Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make Archie's first run deliberate and clear (no AI until the user presses Start), make the Review page ask only what changes the load, fix the bugs found while filming the demo, make the plan drawing clean, and make the read faster, then design leaner tracing.

**Architecture:** Eight phases, each shipped as its own PR, in the order below. Phases 1–3 and 5–6 are designed and can be built straight from this plan. Phase 4 needs a 10-minute design check with the user before building (proposals are written in). Phases 7–8 change how rooms are traced and need their own design (brainstorming) before any code; this plan gives their questions, evidence and evaluation method only.

**Tech Stack:** Python 3.12 backend (`backend/web_app.py` HTTP server, background jobs via `backend/job_runner.BackgroundJob`), plain ES-module front end (`frontend/js/job/*.js`, `frontend/css/job.css`, Manrope, CSS variables), Playwright browser tests (`frontend/tests/*.spec.mjs`), node unit tests (`frontend/tests/*.test.mjs`), Python unittest (`tests/test_*.py`).

**Spec:** No separate spec file. The design decisions were made with the user on 16 Dec 2026 and are recorded in "Decisions already made" below. Mockups for reference (local only, deleted at the end, see Task 0.2):
`.superpowers/brainstorm/33570-1797420434/content/check-layout.html` (option A chosen),
`.superpowers/brainstorm/33570-1797420434/content/read-page-plan.png` (Read page, three states),
`.superpowers/brainstorm/33570-1797420434/content/review-1-desk.png`, `review-2-fix-rooms-windows.png`, `review-3-job-details.png` (current Review pages).

## Status (18 Dec 2026)

| Phase | PR | State |
|---|---|---|
| 0: set-up, mockups deleted | — | Done (`.superpowers` deleted 18 Dec with the user's OK) |
| 1: Start button, check screen, upload (A) | #102 | Merged 17 Dec |
| 2: Read page (B) | #103 | Merged 17 Dec |
| 3: six pilot bugs (C) | #104 | Merged 17 Dec |
| 4: Review page asks only what changes the load (D) | #105 | Merged 18 Dec |
| 5: clean plan drawing (E) | #106 | Merged 18 Dec (the architect's drawing shows under the plan by default) |
| 6.1, 6.5: timeline tool, "Usually about N minutes" (F) | #107 | Merged 18 Dec. Fresh paid run 18 Dec (main 05d07fc, sample plan): the estimate showed "Usually about 5 minutes"; the read took 8 min 57 s, 58 AI calls, US$0.096 (14 Dec: 4 min 50 s). Most of the extra time is Study's corners asked 7 times: each answer outlined the same space as Family and was rejected, and Study ended with no outline |
| 6.2, 6.3: earlier tracing, earlier names-and-site | #110 | Dropped (reasons under Phase 6) |
| 6.4: less thinking on corner picks | #111 | Replay tool merged; setting left alone by the user's decision, not run |
| 7: trace only what the load needs | #108, #112 | Measured with free checks on 8 drawing sets; nothing changed in the app. Cooled rooms need their real outlines. Uncooled rooms as area-matched boxes, cut back from cooled rooms, keep the load on 7 of 8 sets (132 Old South Head Rd +0.6%); the 26 Jun set is −2.4%, cause not pinned down. Not built, by the user's decision (18 Dec): on the sample house only 2 of 13 corner questions were for uncooled rooms (about 15% of corner picking), and rough neighbours can lower a cooled room's load (a robe over its size limit, a balcony box taking an outside wall's sun) |
| 8: wall-network tracing | #109 | Stopped after measuring (outcome in `2026-12-18-wall-network.md`) |

The tasks' checkboxes below were left as written; this table is the record of what shipped.

---

## Decisions already made (16 Dec 2026, with the user)

1. Feature freeze lifted for this work.
2. Uploading a PDF no longer starts the AI. The free local read (page titles, types, previews; about 8 s) runs on upload; the AI starts only when the user presses **Start reading**.
3. A new **check screen** sits between upload and reading, layout **A**: a grid of page previews (click to skip a page) on the left; a side panel on the right with the site address and the Start button.
4. Site address on the check screen (option **B**): default "Let Archie find it on the drawings"; alternative "Type it in". A typed address counts as confirmed.
5. Read page layout **A**: four plain steps on the left, the plan filling in on the right, the AI detail behind one "What the AI is doing" link; finished state with one **Go to Review** button and no automatic jump; a stopped step shows a plain reason and **Try again**.
6. Proposals the user saw and did not object to (treat as decided, flag in the PR): pages Archie already discards start skipped; AI cost isn't shown to the contractor; a job left before Start shows "Not started" in Jobs; large PDFs fold the pages Archie won't read under "Other pages (N)"; upload page restyled light; Stop button on the Read page; the plan key overlap and duplicated room list are fixed.
7. The "31 drawing findings haven't been reviewed" item is noise (page identities, revision marks, naming notes; none changes the load). Proposed removal: Phase 4.
8. Most of the load comes from windows (48%) and sun on roof/walls (22%); exact room outlines matter little. Leaner tracing (cooled rooms only, rectangles) and wall-network tracing are separate designs: Phases 7–8.

## Global Constraints

- Python 3.12+ only (README floor); nothing newer.
- No new front-end frameworks (no React, Tailwind). Use the CSS variables in `frontend/css/job.css` / `frontend/DESIGN.md` and the Manrope font already shipped.
- Never delete, skip or loosen a test, or change what an existing test expects, to make it pass. If an old-layout test must change because the layout changed on purpose, list each one in the PR with the reason (as PR #96 did).
- No paid AI calls (OpenRouter, Anthropic, OpenAI, DeepSeek, Codex on client drawings) without the user's explicit OK for that run. Tasks that need one say so.
- Never modify `output/` (saved jobs). Work on `cp -c -R` copies in a scratch folder.
- Never merge, push to main, force-push, or delete branches/worktrees. Each phase ends with a PR that waits for the user's OK.
- Before every commit on a phase: `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=. python3 tools/mandatory_smoke_gate.py` exits 0, and if any frontend file changed, `cd frontend && npx playwright test` passes, and `node --test frontend/tests/*.test.mjs` passes.
- If a change touches `ai/`, backend calculation code or `config/`: re-run the Turramurra recalculation on a copy (reference 15.22 kW since PR #99) and the sample house (17.45 kW, `sample_house_da_set-1797250720` copy in `archie-wt/plan-drawing/output`); explain any change over 1% in the PR.
- Every PR is reviewed with the `archie-pr-review` skill (Claude pass, then Codex read-only pass, every finding proven before fixing).
- Copy: plain words, one reason per message, no repeated sentence on a screen, no internal task names ("P0_outline_corners", "skills") in anything a contractor sees.
- Commit messages end with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`; PR bodies end with `🤖 Generated with [Claude Code](https://claude.com/claude-code)`.
- Repo is public: no business, partner or client details in commits, PRs or docs.

## Review Focus

1. **Jobs uploaded before this change** (no `start_status` field) must open exactly as today: never on the check screen, never blocked, no "Not started" badge. Test in Task 1.1 and Task 1.4.
2. **Start pressed twice** (double click, two tabs, or Start then reload) must start one run, not two, and must not re-save the page choice over a run in progress. Test in Task 1.2 and Task 1.5.
3. **Every floor plan page skipped** must be refused with "Choose at least one floor plan to read." and start nothing. Test in Task 1.2.
4. **Server restarted between upload and Start** (or during the 8-second local read): the job comes back on the check screen; an interrupted local read offers "Read the PDF again", not an AI start. Test in Task 1.1.
5. **A PDF with many pages or pages with no readable title** (scans): every page still appears with a fallback label "Page N", the grid folds the not-read pages, and Start works. Test in Task 1.5.

---

## File map

| File | Responsibility | Phases |
|---|---|---|
| `backend/job_start_service.py` (new) | The check-screen data and the Start action: hold, page choice, typed address, starting the AI chain once | 1 |
| `backend/new_job_service.py` | Upload-time local read; stops before AI and page preparation when the job awaits Start | 1 |
| `backend/web_app.py` | `analyse_project(start_ai=...)`, upload marks `start_status`, routes `/api/job-check`, `/api/job-start`, `/api/page-thumbnail`, `/api/plan-image` | 1, 5 |
| `backend/page_inventory_service.py` | Page reading reads only the chosen pages | 1 |
| `frontend/js/job/jobs.js` | Upload page markup/restyle; navigates to `check` after the local read | 1 |
| `frontend/js/job/check.js` (new) | Check screen render and bind | 1 |
| `frontend/js/job/app.js` | `check` route; routes an awaiting job to `check` | 1 |
| `frontend/js/job/drawings.js` | Read page: four steps, header states, plan panel, detail disclosure | 2 |
| `frontend/js/job/read-steps.js` (new) | Pure mapping of the seven stage payloads to four plain steps (unit-testable) | 2 |
| `frontend/css/job.css` | Upload, check, Read page styles; plan key layout fix; plan image layer | 1, 2, 5 |
| `backend/room_join_service.py`, `backend/need_answers_service.py` | Join validates before saving | 3 |
| `frontend/js/job/summary.js`, `frontend/js/job/desk.js` | Refresh after the full load | 3 |
| `backend/job_summary_service.py`, `backend/result_status_service.py` | No error item during analysis; findings item removed | 3, 4 |
| `backend/assumption_range_service.py`, `backend/calculation_service.py` | Full load never waits behind range runs | 3 |
| `frontend/js/job/results.js` | Report sections stop showing "Loading…" for 12 s | 3 |
| `backend/plan_tidy.py` (new) | Display-only tidy of room shapes | 5 |
| `backend/job_plan_service.py`, `frontend/js/job/plan.js` | Tidied shapes, plan image underneath | 5 |
| `tools/run_timeline.py` (new) | Stage and AI-call timeline of a job (offline) | 6 |
| `backend/drawing_tasks_service.py`, `backend/page_extraction_service.py`, `backend/ai_provider.py` | Earlier tracing start, overlap with skills, per-task reasoning | 6 |

---

## Phase 0: Set-up and housekeeping

### Task 0.1: Branch per phase

- [ ] **Step 1:** Phase 1 uses the existing worktree `~/Documents/GitHub/archie-wt/first-run` (branch `feature/first-run`, from main 5f73767, `frontend/node_modules` symlinked). Each later phase gets its own branch from the then-current main and its own worktree under `~/Documents/GitHub/archie-wt/`, made with `git worktree add -b <branch> ../archie-wt/<name> origin/main` and `ln -s ../../new-logo/frontend/node_modules frontend/node_modules`.
- [ ] **Step 2:** For running the app on a real job, copy the demo job: `cp -c -R ~/Documents/GitHub/archie-wt/plan-drawing/output <worktree>/output` and rewrite `output/web_projects.json` `review_dir` paths to the new worktree (the absolute paths are stored). Start servers with `PYTHONPATH=. env -u OPENROUTER_API_KEY -u OPENAI_API_KEY -u ANTHROPIC_API_KEY -u DEEPSEEK_API_KEY python3 backend/web_app.py --port <free port>` so nothing can call a paid model.

### Task 0.2: Delete the mockups at the end

- [ ] **Step 1:** After the last phase that uses them (Phase 2), stop the mockup server: `bash <brainstorming skill>/scripts/stop-server.sh ~/Documents/GitHub/archie-wt/first-run/.superpowers/brainstorm/33570-1797420434`.
- [ ] **Step 2:** With the user's OK, `rm -rf ~/Documents/GitHub/archie-wt/first-run/.superpowers` (ignored by git via `.git/info/exclude`; nothing tracked is affected).

---

## Phase 1 (PR A): No AI until Start: upload page, check screen

### Task 1.1: Hold new jobs after the local read

**Files:**
- Modify: `backend/web_app.py` (`upload_pdf` at ~line 633; `analyse_project` at ~line 891)
- Modify: `backend/new_job_service.py` (`run_job`, `start`, `status`)
- Test: `tests/test_new_job_service.py`

**Interfaces:**
- Produces: project field `start_status` with values `"awaiting_start"` (set by `upload_pdf` on every new upload) or `"started"`. A project without the field is treated as `"started"` (older jobs).
- Produces: `web_app.awaiting_start(project: dict) -> bool` (True only when `project.get("start_status") == "awaiting_start"`).
- Produces: `web_app.analyse_project(project, review_dir=None, *, app=None, persist_project=True, start_ai: bool = True)`; with `start_ai=False` it skips `skill_workflow_service.start_after_analysis` and `page_inventory_service.start_after_analysis` and changes nothing else.
- Produces: `new_job_service.run_job(...)` for an awaiting job runs only the `analyse` step with `start_ai=False` and returns `{"awaiting_start": True}` without starting page preparation. `new_job_service.status()` adds `"awaiting_start": bool`.

- [ ] **Step 1: Write the failing tests** in `tests/test_new_job_service.py`:
  - `test_awaiting_job_reads_pdf_without_ai`: a fake `web` whose `analyse_project` records its `start_ai` argument; project `{"start_status": "awaiting_start", ...}`; after `run_job`, assert `start_ai is False`, page preparation `start` not called, return value `{"awaiting_start": True}`.
  - `test_old_job_without_start_status_runs_as_before`: same fake, project without `start_status`; assert `start_ai is True` (or default) and page preparation started with `default_pages(...)`.
  - `test_upload_marks_new_job_awaiting_start`: post a small PDF through the upload handler (existing upload test pattern in `tests/test_web_app*.py`); assert the saved project has `start_status == "awaiting_start"`.
  - `test_interrupted_local_read_restarts_local_read_only`: awaiting job whose new-job run is `interrupted`; `start(web, project, {"action": "retry"})` re-runs analysis with `start_ai=False`.
- [ ] **Step 2: Run** `PYTHONPATH=. python3 -m pytest tests/test_new_job_service.py -v`. Expected: the four new tests FAIL (unknown `start_ai`, missing field).
- [ ] **Step 3: Implement** the interfaces above. In `analyse_project`, guard only the two `start_after_analysis` calls with `if start_ai:`. In `run_job`, read `awaiting_start(current)` before the analyse step and return early after it.
- [ ] **Step 4: Run** the test file again. Expected: PASS, and the existing tests in the file still PASS.
- [ ] **Step 5: Commit** `git commit -m "New jobs read the PDF locally and wait for Start"`.

### Task 1.2: The Start action and the check data

**Files:**
- Create: `backend/job_start_service.py`
- Modify: `backend/web_app.py` (GET `/api/job-check`, POST `/api/job-start`, both through the same `security` checks and `product_error` handling as `/api/new-job`)
- Modify: `backend/page_inventory_service.py` (`run_job`: render and read only the chosen pages)
- Test: `tests/test_job_start_service.py` (new), `tests/test_page_inventory_service.py` (existing or new)

**Interfaces:**
- Consumes: `web_app.awaiting_start`, `new_job_service.default_pages(web, project)`, `web.analysis_response(project)["sheets"]`, `page_preparation_service.start(web, project, {"pages": [...], "requested_by": ...})`, `job_service.save_job_setup(project, data)`, `page_inventory_service.start_after_analysis`, `skill_workflow_service.start_after_analysis`, `web_app.selected_pages(project)`.
- Produces: `job_start_service.check(web, project) -> dict`:
  ```
  {"state": "reading" | "ready" | "failed" | "started",
   "error": str,
   "page_count": int,
   "pages": [{"page": int, "title": str, "label": str, "purpose": str,
              "read": bool, "thumbnail": str}],   # thumbnail = "/api/page-thumbnail?project_id=..&page=N"
   "address_found": ""}                          # always "" in Phase 1 (the AI finds it later)
  ```
  `label` is the plain page kind ("Ground floor plan" from the title when it names a floor, else "Floor plan", "Site plan", "Elevations", "Section", "Roof plan", "Window & door schedule", "Cover page", fallback "Page N"); `purpose` is one short phrase: floor plan "rooms and windows", site plan "north and site", schedule "glass sizes", elevation "heights", section "ceilings", roof plan "roof", other "not needed". `read` starts True for the pages `default_pages` picks, False for the rest.
- Produces: `job_start_service.start(web, project, data: dict) -> dict` where `data = {"pages": [int, ...], "site_address": str | None}`; returns `check(...)` after starting. Rules:
  - not awaiting (already started): return `check(...)` and start nothing (double click, second tab).
  - local read not finished: `ValueError("Archie is still reading the PDF. Try again in a few seconds.")`
  - `pages` empty or none of them a floor plan: `ValueError("Choose at least one floor plan to read.")`
  - page numbers not in the PDF: `ValueError("Page N isn't in this PDF.")`
  - otherwise, in this order: save `start_status = "started"` first (so a second request returns early); if `site_address` is a non-blank string, save it with `job_service.save_job_setup(project, {"address": ...})` and write `confirmed_address` into `site_location_resolution.json` the way the Job details save confirms it; start page preparation with the decisions for the chosen pages (same row shape as `default_pages`, chosen pages only); then `page_inventory_service.start_after_analysis` and `skill_workflow_service.start_after_analysis`.
- Produces: `GET /api/page-thumbnail?project_id=&page=` serving the PNG from the packet's `thumbnails` list for that page only (path taken from `packet.json`, never from the request), 404 otherwise.

- [ ] **Step 1: Write the failing tests** in `tests/test_job_start_service.py` with a fake `web` (pattern of `tests/test_new_job_service.py`):
  - `test_check_lists_pages_with_plain_labels`: sheets for pages 1–9 as in the sample house (cover discarded, 3–4 floor plans); assert page 1 `read is False` and `label == "Cover page"`, page 3 `label == "Ground floor plan"` and `purpose == "rooms and windows"`, page 9 `purpose == "glass sizes"`.
  - `test_check_while_reading`: new-job run `running`; assert `state == "reading"` and `pages == []`.
  - `test_start_refuses_without_floor_plan`: `pages=[2, 9]`; assert `ValueError` text `"Choose at least one floor plan to read."` and no preparation/AI start recorded.
  - `test_start_starts_once`: two `start` calls; assert preparation started once, page reading started once, skills started once, second call returns `state == "started"`.
  - `test_start_saves_chosen_pages_only`: `pages=[3, 4, 9]`; assert preparation received exactly pages 3, 4, 9.
  - `test_typed_address_is_confirmed`: `site_address="12 Smith St, Pennant Hills NSW 2120"`; assert saved address equals it and `site_location_resolution.json` has `confirmed_address` equal to it.
  - `test_blank_address_leaves_it_to_archie`: `site_address="  "`; assert `save_job_setup` not called.
  - `test_started_old_job_check_says_started`: project without `start_status`; assert `check(...)["state"] == "started"`.
- [ ] **Step 2: Write the failing test** in the page inventory test file: `test_page_reading_reads_only_selected_pages`: with `reviewed_decisions.json` listing pages 3 and 4 of a 9-page PDF, `run_job` renders/sends only pages 3 and 4 (assert on the fake provider's image count / page list). If page reading already respects the selection, keep the test (it pins the behaviour) and note it in the PR.
- [ ] **Step 3: Run** `PYTHONPATH=. python3 -m pytest tests/test_job_start_service.py tests/test_page_inventory_service.py -v`. Expected: FAIL (module missing).
- [ ] **Step 4: Implement** `backend/job_start_service.py`, the two routes, the thumbnail route, and the page-reading selection.
- [ ] **Step 5: Run** the tests. Expected: PASS.
- [ ] **Step 6: Commit** `git commit -m "Start action: chosen pages, optional typed address, one run"`.

### Task 1.3: Upload page restyle and navigation to the check screen

**Files:**
- Modify: `frontend/js/job/jobs.js` (`uploadMarkup`, `renderNewJob` `xhr.onload`)
- Modify: `frontend/css/job.css` (`.job-drop` and its states)
- Test: `frontend/tests/new-job.spec.mjs` (existing upload spec; if none, create it)

**Interfaces:**
- Consumes: `/api/upload` (unchanged), `/api/new-job` (now returns `awaiting_start: true` for new uploads), `navigate(projectId, step)` from `api.js`.
- Produces: after upload, navigate to `#/job/<id>/check` (not `drawings`).

- [ ] **Step 1: Write the failing Playwright test** `upload goes to the check screen, not the read`: stub `/api/upload` → `{id: "job-1"}`, `/api/new-job` → `{awaiting_start: true, status: "running"}`; drop a PDF; expect URL hash `#/job/job-1/check`; expect no request to `/api/page-reading` or `/api/drawing-tasks` POST.
- [ ] **Step 2: Write the failing Playwright test** `upload page has no dark panel`: expect the computed `background-color` of `#job-drop` to be the page's light surface (`rgb(255, 255, 255)`) and the "Back to Jobs" link to sit inside the header area (`.job-header a[href="#/jobs"]` visible).
- [ ] **Step 3: Run** `cd frontend && npx playwright test new-job.spec.mjs`. Expected: FAIL.
- [ ] **Step 4: Implement.** Copy: title "New job"; lede "Drop the architect's drawing set as one PDF. Archie reads it on this computer first; nothing goes to the AI until you press Start."; drop zone: white surface, 1.5 px dashed `--line` border, 12 px radius, the existing sheet icon, "Drop the PDF here" / "or click to choose it from your Downloads"; drag state border `--ink`; progress bar `--ink` on `--soft`. Status line after upload: "Reading the PDF… about 10 seconds".
- [ ] **Step 5: Run** the spec. Expected: PASS. Run the whole Playwright suite; list any old-layout test that changed and why.
- [ ] **Step 6: Commit** `git commit -m "Upload page: light drop area; goes to the check screen"`.

### Task 1.4: Check screen

**Files:**
- Create: `frontend/js/job/check.js`
- Modify: `frontend/js/job/app.js` (route `check`; an awaiting job opened at any other step is sent to `check`)
- Modify: `frontend/js/job/frame.js` (step strip shows "Check" as the first step only for jobs that went through it, i.e. `status.start_status` present)
- Modify: `frontend/css/job.css` (`.job-check-*`)
- Test: `frontend/tests/check-screen.spec.mjs` (new)

**Interfaces:**
- Consumes: `GET /api/job-check`, `POST /api/job-start` (Task 1.2), `GET /api/page-thumbnail`.
- Produces: `renderCheck(projectId) -> {content, bind, status}` following the shape the other `render*` functions return in `app.js`.

Layout (mockup option A, `check-layout.html`): heading "Check the drawings before Archie starts"; line "N pages found. Nothing has been sent to the AI yet." (the second sentence in `--desk-ok`). Left: "Pages Archie will read" with "R of N · click a page to skip it"; a 4-column grid of cards (preview, label, "Page N · purpose", a tick square top-right); a skipped card is at 55% opacity with an empty tick and its purpose replaced by "Skipped". Pages with `read: false` at load fold under a `<details>` "Other pages (K)" when K > 4. Right: a sticky panel: "Site address", two radio options "Let Archie find it on the drawings" (hint "You confirm it later") and "Type it in" (shows a text input, placeholder "e.g. 12 Smith St, Pennant Hills NSW"); the **Start reading** button full width; hint "Usually about 5 minutes. You can close this page; Archie keeps going." (Phase 6 replaces the fixed text with a measured one).

- [ ] **Step 1: Write the failing Playwright tests** (stub the two endpoints with the payload shapes from Task 1.2; note in the spec file which real behaviour each stub mirrors, per the archie-pr-review "mocked endpoints" rule):
  - `shows every page with its label and skips the cover`: 9 cards; card for page 1 has class `skipped`; text "8 of 9".
  - `clicking a page skips it and updates the count`: click page 6 card; text "7 of 9"; then Start posts `pages` without 6.
  - `typed address is sent; default sends none`: Start with default → request body `site_address` null; choose "Type it in", type "12 Smith St", Start → body `site_address == "12 Smith St"`.
  - `start shows the error when no floor plan is left`: stub POST → 400 `{"error": "Choose at least one floor plan to read."}`; the message shows under the button; the button is enabled again.
  - `double click sends one start`: click Start twice quickly; exactly one POST.
  - `while the PDF is still being read the screen waits`: first GET `state: "reading"`, second `ready`; the screen shows "Reading the PDF…" then the grid, without a reload.
  - `after start goes to the Read page`: POST returns `state: "started"`; URL becomes `#/job/<id>/drawings`.
  - `old job never shows the check screen`: project status without `start_status`; visiting `#/job/<id>/check` redirects to `drawings`.
- [ ] **Step 2: Run** `cd frontend && npx playwright test check-screen.spec.mjs`. Expected: FAIL.
- [ ] **Step 3: Implement** `check.js`, the route, the frame step, and the CSS.
- [ ] **Step 4: Run** the spec, then the full suite. Expected: PASS.
- [ ] **Step 5: Commit** `git commit -m "Check screen: page previews, optional address, Start reading"`.

### Task 1.5: Jobs list shows "Not started"; edge cases

**Files:**
- Modify: the Jobs list status source (`backend` job list facts used by `/api/projects`; find where "Where it is" text is built, e.g. `grep -rn "Where it is\|stage_label" backend frontend/js/job/jobs.js`)
- Modify: `frontend/js/job/jobs.js` (row link for an awaiting job goes to `check`)
- Test: the job list Python test file and `frontend/tests/check-screen.spec.mjs`

- [ ] **Step 1: Write the failing tests:**
  - Python `test_job_list_says_not_started_for_awaiting_job`: "Where it is" text is "Not started" and the row's link step is `check`.
  - Python `test_job_list_old_job_unchanged`: project without `start_status` gives the same text as on main.
  - Playwright `many pages fold the unread ones`: 40 pages, 6 read; grid shows 6 cards and a closed "Other pages (34)".
  - Playwright `pages without a title get a plain label`: page with empty title and type "other" shows "Page 7".
  - Playwright `start from a second tab after the first started`: POST returns `state: "started"` immediately; navigates to `drawings` with no error text.
- [ ] **Step 2: Run** them. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** them, the smoke gate, the full Playwright suite and node tests. Expected: all PASS, smoke gate exit 0.
- [ ] **Step 5: Run the app on the copied demo job and a fresh upload of the public sample PDF with AI keys unset**: check that upload → check screen in about 10 s, that no file `ai_usage.jsonl` appears in the new job folder before Start, and that Start with no key shows the existing "AI key" message on the Read page. Take screenshots for the PR.
- [ ] **Step 6: Commit**, push `feature/first-run`, open **PR A** ("No AI until Start: check screen and upload page"), run `archie-pr-review` on it, wait for the user's OK.

---

## Phase 2 (PR B): Read page redesign

### Task 2.1: Four plain steps from the seven stage payloads

**Files:**
- Create: `frontend/js/job/read-steps.js`
- Test: `frontend/tests/read-steps.test.mjs` (node)

**Interfaces:**
- Consumes: the `data` object `drawings.js` already assembles (`data.newJob, reading, equipment, rooms, envelope, supervisor, calculation`) and its existing helpers `stateOf`, `stepOf`, `working`, `stopped` (move them into `read-steps.js` and import them back into `drawings.js`, so there is one copy).
- Produces: `readSteps(data) -> Array<{key: "pages"|"trace"|"check"|"load", title: string, state: "done"|"now"|"wait"|"stopped", line: string, retry: {endpoint: string, action: string} | null}>` and `readHeader(data) -> {state: "running"|"done"|"stopped"|"waiting", title: string, line: string}`.
  - `pages` = preparation + reading + equipment; `trace` = rooms; `check` = envelope + supervisor; `load` = calculation.
  - A group is `done` when all its parts are done **or not needed** (equipment "not needed"/partial counts as done: fixes the stuck "Find equipment"); `stopped` when any part is stopped or failed; `now` when any part is working; else `wait`.
  - Titles: "Read the pages", "Trace the rooms and windows", "Check room names and the site", "Work out each room's load".
  - Lines (examples, from payload counts): "8 pages read · window schedule found"; "Ground floor: 13 rooms · First floor: tracing now"; "Site: Sydney weather · 2 names to confirm"; "Building load ready · 1 room needs an answer". Stopped line: the payload's plain error plus "Nothing is lost; Archie carries on from where it stopped."
  - Header: running "Archie is reading the drawings" / "Started N minutes ago · usually about 5 minutes. You can close this page; it keeps going."; done "The drawings are read" / "Took N minutes. Next, check the rooms Archie wasn't sure about."; stopped "Archie stopped" / the stopped step's reason.
- [ ] **Step 1: Write the failing node tests** with payloads captured from the demo job's real stage endpoints (save them as fixtures under `frontend/tests/fixtures/read-steps/*.json`, taken from the copied job with the server running, addresses replaced by "1 Example St"): `finished job gives four done steps`; `equipment not needed counts as done`; `rooms working gives trace now and check wait`; `stopped rooms step gives a retry for /api/drawing-tasks`; `header minutes come from started_at`.
- [ ] **Step 2: Run** `node --test frontend/tests/read-steps.test.mjs`. Expected: FAIL.
- [ ] **Step 3: Implement** `read-steps.js`.
- [ ] **Step 4: Run.** Expected: PASS.
- [ ] **Step 5: Commit** `git commit -m "Read page steps: seven stages become four plain steps"`.

### Task 2.2: Read page layout

**Files:**
- Modify: `frontend/js/job/drawings.js` (`stagesMarkup`, `readHeader`, the found-so-far panel and the site/room-list blocks)
- Modify: `frontend/css/job.css`
- Test: `frontend/tests/read-page.spec.mjs` (new); existing drawings specs

Layout (mockup `read-page-plan.png`): header (title, line, a 6 px progress bar showing done groups / 4 while running); left panel 400 px with the four steps, a footer with the "What the AI is doing ▸" `<details>` (contains today's full stage list, the site details block and "Rooms named on the drawings"), and **Stop** (uses the existing stop/restart action of the running stage); right panel "Found so far" (running) / "What Archie found" (done) with floor tabs (a floor still being traced shows "· tracing…"), the plan, and the plan key in one row under the plan. Done state: header row with three facts (rooms, "X of Y windows on walls", "N to check") and **Go to Review**. No automatic navigation.

- [ ] **Step 1: Write the failing Playwright tests:** `finished job shows one status and one Go to Review` (exactly one element with text "The drawings are read"; no text "The building loads are worked out."; exactly one link "Go to Review"); `room list appears once` (text "Rooms named on the drawings" only inside the closed details); `plan key doesn't overlap the site block` (bounding boxes of `.job-plan-key` and the next block don't intersect); `running job shows the current step spinning and Stop`; `stopped step shows Try again that posts the retry`; `page does not navigate on finish` (status flips to done during the test; URL stays `drawings`).
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the spec and the full suite; adapt old Read-page tests only where the layout changed on purpose, listing each in the PR.
- [ ] **Step 5:** Screenshot the copied demo job's Read page at 1440×900 and compare with the mockup PNG; fix visible differences.
- [ ] **Step 6: Commit**, open **PR B**, run `archie-pr-review`, wait for OK. Then do Task 0.2.

---

## Phase 3 (PR C): Pilot bugs found while filming

Each task starts with superpowers:systematic-debugging: reproduce on a copy, find the cause, then the failing test, then the fix. Causes below are what's known; confirm before fixing.

### Task 3.1: A failed "Join into one room" leaves half its changes saved

Known: `room_join_service.join` calls `quick_fix_service.save` before `need_answers_service` (`_room` lookup at `need_answers_service.py:137`) raises "Choose the room this answer is for." (400), so the save stays.
- [ ] **Step 1:** Reproduce on a copy of the demo job (rooms Wir, Wir (1), Wir (2)): POST the join; record the 400 and the diff of `quick_fixes.json` before/after.
- [ ] **Step 2: Failing test** in `tests/test_room_join_service.py`: `test_failed_join_changes_nothing`: arrange the need-answers step to raise; assert `quick_fixes.json` bytes unchanged and the error message returned.
- [ ] **Step 3: Failing test** `test_join_of_three_pieces_succeeds`: the Wir case (three pieces, one name) joins and returns the joined room.
- [ ] **Step 4: Fix:** validate everything (room ids, answer target) before any save; resolve the answer's room by the joined room's id, not its old label; if a later step still fails, restore the previous `quick_fixes.json` content.
- [ ] **Step 5:** Run tests; commit `git commit -m "Join into one room saves all or nothing"`.

### Task 3.2: The page never refreshes after "Work out the full load"

Known: after the full load finishes (~25 s) the page stays on the building-only figure and "0 of 15 counted" until reload; `/api/job-summary` is already correct.
- [ ] **Step 1:** Find the button's handler (`grep -rn "full load" frontend/js/job`), and check whether it calls `runCalculation` and `refreshPage()` (`summary.js:163–177`).
- [ ] **Step 2: Failing Playwright test** `full load refreshes the figure when it finishes`: `/api/job-calculation` POST → `{status: "queued"}`, GET → `running` then `done`; `/api/job-summary` returns 13.9 kW before and 17.5 kW after; expect "17.5" visible without reload. (Check the real server returns `done` in that state; per the review skill, read `calculation_service` for when it refuses.)
- [ ] **Step 3: Fix** so every path that starts the full load awaits it and then refreshes.
- [ ] **Step 4:** Run; commit.

### Task 3.3: "The summary couldn't load: Analyse the PDF before saving hourly design-day inputs" at the start of a run

Known: `web_app.py:2541` raises while the job has no packet; the summary surfaces it as an error for ~10 s.
- [ ] **Step 1: Failing test** in `tests/test_job_summary_service.py`: `test_summary_during_first_read_is_not_an_error`: project with no `packet`; `get(...)` returns a "reading" state and no error text.
- [ ] **Step 2: Fix** in `job_summary_service.get` (each source independently): a job still being read is a normal state, not an error.
- [ ] **Step 3:** Run; commit.

### Task 3.4: Desk plan doesn't mark Ens / Wir (1) as not cooled while the report map does

- [ ] **Step 1:** On the copied demo job, list each room's cooled state from `job_plan_service.get` and from the report's room map source; print the disagreements.
- [ ] **Step 2: Failing test** in `tests/test_job_plan_service.py` with the disagreeing room's saved inputs: `test_plan_and_report_agree_on_not_cooled`.
- [ ] **Step 3: Fix** so both read one source (`job_plan_service._room_state` / `quick_fix_service.cooled_choices`); don't copy the rule.
- [ ] **Step 4:** Run; commit.

### Task 3.5: Report sections show "Loading…" for about 12 s

- [ ] **Step 1:** Time each report request (`results.js` sections: unit sizes, range, architect questions, set-point comparison, heating) on the copied job with the browser's network timings in a Playwright script; record which endpoint is slow and why (first-view calculation?).
- [ ] **Step 2: Fix** the slow one by computing it when the result is saved (in the background) instead of on first view, or, if it must stay on demand, show "Working this out, about N seconds" with the measured N.
- [ ] **Step 3: Test:** Python test that saving a result schedules the precompute; Playwright test that the section text is never the bare "Loading…" after 2 s with a slow stub.
- [ ] **Step 4:** Run; commit.

### Task 3.6: The full load waits ~15 minutes behind the report's background range runs

Known: `assumption_range_service` runs one full calculation per case under `_one_range_at_a_time()` (a global file lock); the full load waited behind those runs while filming. The exact shared resource is not yet proven.
- [ ] **Step 1:** Reproduce on a copy: start a range run, then POST `/api/job-calculation` phase `full`; log when each starts/ends; find what the calculation waits on (lock, job slot, CPU pool).
- [ ] **Step 2: Failing test** `test_full_load_does_not_wait_for_range_runs` (Python): with a range run holding its lock (fake slow case), a full calculation request completes without waiting for the range run to finish (assert by ordering, not wall time).
- [ ] **Step 3: Fix** (choose after Step 1): a user's calculation pauses or stops range work (range resumes afterwards and its result is marked for the new calculation), or the two stop sharing the resource.
- [ ] **Step 4:** Run; Turramurra and sample recalculation unchanged (15.22 / 17.45 kW); commit; open **PR C**; `archie-pr-review`; wait for OK.

---

## Phase 4 (PR D): Review page asks only what changes the load

**Before building:** show the user Tasks 4.1–4.4 as a short mockup (one PNG in a fresh `.superpowers` folder) and get a yes; then write the design note into the PR body.

### Task 4.1: Remove the "N drawing findings haven't been reviewed" item

**Files:** `backend/result_status_service.py` (~lines 181–187), `backend/job_summary_service.py` (~lines 554–580), tests `tests/test_job_summary_service.py`, `tests/test_result_status_service.py`.
- [ ] **Step 1: Failing tests:** `test_review_list_has_no_drawing_findings_item` (sample-shaped findings: 9 sheet identities, 10 revision records, 7 naming notes, 3 site clues; no item with kind `drawing_findings`); `test_open_count_ignores_findings` (the "Preliminary · N open" count excludes them); `test_findings_still_listed_in_ai_detail` (the Read page's detail payload still lists them).
- [ ] **Step 2: Fix:** stop counting non-`information_needs` findings as "to find"; keep them in the AI detail. If a finding sets a calculation input (`sets_input`), it becomes its own plain question (Task 4.2), never a count.
- [ ] **Step 3:** Run; commit.

### Task 4.2: Answer on the spot instead of following links

**Files:** `backend/job_summary_service.py` (items), `frontend/js/job/summary.js` / `desk.js` (question cards), `frontend/css/job.css`.
Proposal (needs the user's yes): "Confirm the site address" shows the found address in an input with **Confirm** (posts `/api/job-setup` and confirms it, as Task 1.2 does); "Confirm the weather location" shows the dropdown with **Confirm**; both merge into one card "Site: 27 … · Weather: Sydney" when both are open; "Check the equipment" stays a link but says what's missing in one line.
- [ ] **Step 1: Failing Playwright tests:** `address confirmed from the review list` (POST body, item disappears after refresh); `weather confirmed from the review list`.
- [ ] **Step 2: Failing Python test:** `test_confirmed_address_clears_the_item`.
- [ ] **Step 3: Implement; run; commit.**

### Task 4.3: The fix table leads with what needs attention

**Files:** `frontend/js/job/fix.js`, test `frontend/tests/review-desk.spec.mjs` (or the fix page spec).
- [ ] **Step 1: Failing test** `rooms needing an answer come first and the rest fold`: sample data (Wir has no use/area); first row is Wir; the other rooms sit in a closed `<details>` "Other rooms (24)"; save still sends every changed row.
- [ ] **Step 2: Implement; run; commit.**

### Task 4.4: Job details: hide "Building type" for houses

Building type must not change the house/not-house verdict (8 Dec 2026 lesson). Proposal: hide the free-text field when `status.dwelling` is true; leave it for other buildings.
- [ ] **Step 1: Failing test** `house job details have no building type field`.
- [ ] **Step 2: Implement; run; commit;** open **PR D**; `archie-pr-review`; wait for OK.

"People, equipment: Typical values, not checked" has no clear place to change values: list it in PR D as an open question for the user, not built.

---

## Phase 5 (PR E): Clean plan drawing

### Task 5.1: Display-only tidy of room shapes

**Files:**
- Create: `backend/plan_tidy.py`
- Modify: `backend/job_plan_service.py` (apply to the drawn points only; stored traces, areas and the load are untouched; the label still shows the calculation area)
- Test: `tests/test_plan_tidy.py`

**Interfaces:**
- Produces: `plan_tidy.tidy_floor(rooms: list[dict], mm_per_px: float) -> list[dict]` where each room is `{"id": str, "points": [[x, y], ...]}` in image pixels; returns the same ids with tidied `points`.
- Rules, in order: (1) find the floor's two main directions from the longest edges (length-weighted angle histogram, 1° bins); (2) turn every edge within 4° of a main direction onto it; edges further off stay (real slanted walls); (3) merge vertices of neighbouring rooms closer than 200 mm into one shared position; (4) close gaps between parallel neighbouring edges under 300 mm (wall thickness) by moving both to the gap's centre line; (5) drop vertices that make spikes or notches under 150 mm; (6) if a room's tidied area differs from its original by more than 3%, keep the original shape for that room.
- [ ] **Step 1: Failing tests:** `test_nearly_square_room_becomes_square` (a 4 m × 3 m room with one corner 80 mm off); `test_neighbours_share_an_edge` (two rooms with a 120 mm gap end on one line); `test_real_slanted_wall_stays` (a 30° wall unchanged); `test_zigzag_between_rooms_is_removed` (the Stair/Entry case: a 100 mm notch removed); `test_large_area_change_keeps_original` (a tidy that would change area 5% returns the input).
- [ ] **Step 2: Run** `PYTHONPATH=. python3 -m pytest tests/test_plan_tidy.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement** with shapely (already used).
- [ ] **Step 4: Run.** Expected: PASS.
- [ ] **Step 5:** Run `tidy_floor` read-only over every saved job in the main checkout's `output/web_review/*/` (copy first); print how many rooms changed, the largest area change, and save before/after SVGs of the sample and Turramurra ground floors to a scratch folder for the PR.
- [ ] **Step 6: Commit.**

### Task 5.2: The architect's plan underneath

**Files:** `backend/job_plan_service.py` (each floor gets `image: {"url", "width", "height"}` for the page image its traces are in: the image `autonomous_tasks_service._p0_context(root, page)["image"]` uses); `backend/web_app.py` (`GET /api/plan-image?project_id=&page=`, path from the job's own files only); `frontend/js/job/plan.js` (`<image>` first in the SVG at 35% opacity, same coordinate space as `points_image_px`; a "Show the drawing" toggle, on by default, remembered per browser); tests in `tests/test_job_plan_service.py` and `frontend/tests/review-desk-render.test.mjs`.
- [ ] **Step 1: Failing tests:** `test_plan_floor_has_its_page_image`; node `plan draws the drawing beneath rooms` (the `<image>` is the first child, rooms above it); Playwright `toggle hides the drawing`.
- [ ] **Step 2: Implement; run.**
- [ ] **Step 3:** Screenshot the sample ground floor (desk, Read page, report map) and compare with the user's screenshot of 16 Dec: no gaps between neighbours, no zigzags, the Alfresco sliver drawn as its numbered marker only (a room narrower than 600 mm anywhere is drawn as a marker).
- [ ] **Step 4: Commit;** open **PR E**; `archie-pr-review`; wait for OK.

---

## Phase 6 (PR F): A faster read

Measured on the demo job (14 Dec): upload → building load about 5 minutes; page reading 45 s blocks tracing; tracing 7 dependent rounds, about 90 s (26 corner-snap calls, mostly thinking tokens); one 68 s names-and-site call after tracing; about 50 s of local work at the end.

### Task 6.1: A timeline tool to measure before and after

**Files:** create `tools/run_timeline.py`; test `tests/test_run_timeline.py`.
- Produces: `python3 tools/run_timeline.py <job folder>` prints each stage's start/end (from the `*_job.json` files) and every AI call (`ai_usage.jsonl`: start offset, seconds, purpose, model, output and reasoning tokens, cost), plus the total and the critical path.
- [ ] **Step 1: Failing test** on a small fixture folder: the printed total and the stage order.
- [ ] **Step 2: Implement; run; commit.** Record the demo job's timeline in the PR as the baseline.

### Task 6.2: Start tracing when the plan pages are known

Today: drawing tasks start after page reading (pass 1) and the equipment reading (`page_inventory_service.run_job` → `page_extraction_service.start_after_pass1` → skills → drawing tasks).
- [ ] **Step 1:** Read which drawing tasks use pass-1 output (grep `page_inventory` in `autonomous_tasks_service.py`); list the ones that don't.
- [ ] **Step 2: Failing test** with fake providers recording call order: `test_tracing_starts_without_waiting_for_page_reading` (the first `drawing:P0_wall_styles` call happens before the last `pass1` call finishes).
- [ ] **Step 3:** Start the drawing tasks from Start (Task 1.2) in parallel with page reading, for the chosen floor-plan pages; keep the tasks that need pass-1 output waiting for it.
- [ ] **Step 4:** Run; commit.

### Task 6.3: Names-and-site alongside the corner snaps

- [ ] **Step 1:** Find what the `rooms_and_site` skill needs from tracing (room list only, or outlines?).
- [ ] **Step 2: Failing test** `test_skills_start_once_room_names_are_known` (call order with fakes).
- [ ] **Step 3: Implement; run; commit.**

**Outcome (18 Dec 2026): Tasks 6.2 and 6.3 dropped, by the user's decision.**
- **6.2:** choosing the pages to trace (`_p0_page_selection`) depends on page reading. Page reading supplies the page types and the main plan of each level, and it rules out plan insets on elevation sheets; past wrong-page fixes rely on it (Casa Nova, house set 18). Tracing earlier would bring those mistakes back. Tracing doesn't use the equipment reading, but that reading only takes time on jobs with equipment schedules, so overlapping with it saves nothing on a typical house.
- **6.3:** the names-and-site group (`room_identity_use`) reads the room list and geometry that tracing produces (`room_use_resolution.json`, `geometry_resolution.json`). Started during tracing, it would miss rooms or rerun when tracing finishes, at the cost of another paid call.

### Task 6.4: Less thinking on corner picks (needs a paid test run: ask the user first)

- [ ] **Step 1:** With the user's OK (about US$0.05), run `tools/compare_vision_models.py` on the saved corner questions of the demo job and Casa Nova at the current setting and at a lower reasoning setting for `OUTLINES`; compare picked corners against the current answers.
- [ ] **Step 2:** Only if the lower setting picks the same corners on every saved question, set it as the default for corner picks in `ai_provider.py` (comment with the date, the jobs and the result, as the existing comments do). Otherwise keep it and record the result.
- [ ] **Step 3:** Commit.

### Task 6.5: An honest time estimate

- [ ] **Step 1: Failing tests:** check screen and Read page show "Usually about N minutes" where N is the median of the last 5 finished reads on this computer (from job files), rounded up, falling back to 5.
- [ ] **Step 2: Implement; run;** full check on a fresh run of the public sample plan (paid, about US$0.08: ask the user); record the new timeline next to the baseline; commit; open **PR F**; `archie-pr-review`; wait for OK.

---

## Phase 7 (design first): Trace only what the load needs

Not to be built from this plan. Run superpowers:brainstorming with the user, then write a spec and its own plan.

Evidence to bring: sample house 17.45 kW = glass solar 6.46 + glass conduction 2.0 + sun on roof/walls 3.89 + walls/floor/ceiling conduction 1.5 + people/lights/equipment 2.53 + infiltration/fan 1.07; 10 of 25 traced rooms aren't cooled; ±5% floor area ≈ ±0.2 kW.

Questions for the design:
1. Which inputs a cooled room needs: floor area, outside wall length per direction, windows per wall, what's above, construction. Which of these can come from printed dimensions without an outline?
2. Uncooled rooms: only a rough box and which cooled rooms they border. Is a box enough to keep windows out of the wrong room (the PR #99 bug)?
3. Rectangles: what happens to L-shaped and open-plan rooms?
4. How the contractor sees and checks it (it should read like a CAMEL+ room input sheet).
5. Evaluation without paid runs: a tool that rebuilds each saved job's room inputs the new way and recalculates on copies; pass = every saved job lands on the same unit size or one up, and no cooled room moves more than 15% (to be agreed). Turramurra and the sample house are the first two; an engineer's room-by-room calc is the real test.

## Phase 8 (design first): Wall-network tracing

Not to be built from this plan; design after Phase 5 shows how far the tidy pass gets.

Idea: each floor becomes one network of walls built from the wall lines `room_outline` already identifies (round 1 wall styles), with door gaps closed; rooms are the spaces between walls; open-plan areas split by short virtual lines placed between printed labels. Questions: how to handle raster (scanned) plans that have no vector walls; how the user drags a wall and both rooms update; how many AI calls it removes (most of the 26 corner snaps); evaluation on all saved jobs as in Phase 7.

---

## Order and size

| PR | Phase | Size | Depends on |
|---|---|---|---|
| A | 1: Start button, check screen, upload | Large (5 tasks) | — |
| B | 2: Read page | Medium | A (step strip, Start) |
| C | 3: Six pilot bugs | Medium, independent tasks | — (can go before A) |
| D | 4: Review page | Medium | user's yes on the mockup |
| E | 5: Clean plan | Medium | — |
| F | 6: Faster read | Medium; two paid runs need OK | A (Start triggers tracing) |
| — | 7, 8 | Designs | E, F results |

Recommended order: C first if a pilot job is close (it fixes what a contractor would hit), otherwise A → B → C → E → D → F, then the Phase 7 design.
