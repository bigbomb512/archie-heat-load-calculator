# Background Jobs Out of the Server Process: Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.
> **This plan's execution (user decision 2026-11-29):** every coding task is done by a Codex agent (command in Global Constraints). Claude reviews each task's diff, runs the checks Codex's sandbox can't (smoke gate, Playwright, anything that binds localhost), commits, and opens the PRs.

**Goal:** The web server answers requests as quickly while a job runs as it does when idle. Today `/api/projects` takes 0.03 s idle and up to 4.5 s during a recalculation.

**Architecture:** `BackgroundJob` (`backend/job_runner.py`) starts each run in a child Python process (`python -m backend.job_worker …`) instead of a server thread. Each job's work becomes a module-level function that the child imports by name. Everything a run needs is already file-based: its progress, the stop request and the owner's process ID are in the job file, and the file locks already cover "another local server process". The server only starts, reads and stops runs. Project saves get a cross-process file lock. A switch (`ARCHIE_JOBS_OUT_OF_PROCESS`) keeps the thread mode for tests and as a fallback.

**Tech Stack:** Python 3.12 standard library (`subprocess`, `fcntl`, `signal`, `sys._current_frames`); no new dependencies.

**Spec:** No separate spec. The evidence is below, measured on 29 Nov 2026 on the Mosman test server (a copy of job `193-raglan-st_-mosman-cc-rev_d-20260313-1795937660`).

## Evidence (why this design)

- Idle: `/api/projects` 0.03–0.08 s, `/api/job-status` 0.22 s, `/api/job-summary` 1.7–1.9 s.
- During a full recalculation (no AI calls): `/api/projects` up to 4.56 s and `/api/job-status` up to 3.8 s, with the server at 80–95 % of one core. A stack dump showed the calculation thread in `json.loads` (`ai/certificate_constructions.py:70 read_job`, called from `ai_preliminary_service._assemble`) while the main thread waited in `select`. So the background thread holds the interpreter lock (GIL) with pure-Python work. It isn't a lock wait and it isn't the request's own reads.
- The second `kill -USR1` stack dump crashed the server (exit 139, dump cut off mid-write). `faulthandler.register(SIGUSR1, all_threads=True)` (`backend/web_app.py`, `_register_stack_dump`) isn't safe while other threads are in C code.
- Threads that do the heavy work: the `BackgroundJob` users `calculation_service`, `phase1_supervisor_service`, `drawing_tasks_service`, `new_job_service`, `page_preparation_service`, `page_inventory_service` and `page_extraction_service`; also `skill_workflow_service`'s `_CONTROL` and its raw `threading.Thread` worker (line ~4639), and `assumption_range_service._start` (raw thread; runs 6 full calculations on copies).
- `web_app.update_project` is a read-modify-write of `output/web_projects.json` behind a `threading.RLock` only. Two processes could lose each other's change.
- Safe across processes as they are: `BackgroundJob` job files (pid, `restart_requested`, `fcntl` lock per job file); `ai_preliminary_service._file_fingerprint` memo (keyed by `stat`); `_CALL_MEMO` (a contextvar, per call).

## Global Constraints

- Coding agent command, from the worktree root, prompt on stdin:
  `env -u OPENROUTER_API_KEY -u ANTHROPIC_API_KEY -u OPENAI_API_KEY -u DEEPSEEK_API_KEY codex exec --ignore-user-config -m gpt-6-sol -s workspace-write -c web_search='"disabled"' --disable browser_use --disable computer_use --disable in_app_browser --disable apps -C <worktree> - < prompt.md`
- Codex can't commit, rebase or bind localhost. Claude runs git, `tools/mandatory_smoke_gate.py` and Playwright.
- Every task ends with `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=. python3 tools/mandatory_smoke_gate.py` exiting 0. Run `cd frontend && npx playwright test` if a frontend file changed.
- Never delete, skip or loosen a test, or change an existing test's expectation. Never touch `output/`. No calculation values or methods change.
- Thread mode stays the library default: `ARCHIE_JOBS_OUT_OF_PROCESS` unset or `"0"` means threads, exactly as today. Only `backend.web_app.main()` turns it on (Task 6), so existing tests that pass fake `web` objects keep running in-process.
- Turramurra calculation check after Tasks 4–6: recalculate a copy of `output/web_review/*-1794567651` with the branch's server. Expected **14.481 kW, 16 of 22 rooms** (main, measured 29 Nov 2026).

## Review Focus

1. **A worker that dies** (killed, crash, segfault) must show as "interrupted" with "Try again", never "running" forever. This is checked by pid liveness. Test in Task 3.
2. **"Restart this step" during an out-of-process run:** the child sees `restart_requested`, stops at its next checkpoint, and the replacement run starts. There must be no second child running the same job at the same time. Test in Task 3.
3. **A job started by a job** (`maybe_start_phase1` after a run finishes) runs from inside a child. It must start its own child, not a thread in a process that is about to exit. Test in Task 3.
4. **Two processes saving the same project at once** must keep both changes. Test in Task 1.
5. **The server restarting while a child runs:** the run keeps going and the new server shows it as running (pid alive, `pid != os.getpid()`). Test in Task 3.

---

### Task 1: Project saves are safe across processes; the stack dump can't crash the server

**Files:**
- Modify: `backend/web_app.py` (`update_project`, `_register_stack_dump`)
- Test: `tests/test_project_store_lock.py` (new), `tests/test_stack_dump.py` (new)

**Interfaces:**
- Produces: `web_app.update_project(project, removed=())`, same signature, now also holding an exclusive `fcntl.flock` on `PROJECTS_FILE.with_suffix(".lock")` around load-merge-save. Produces `web_app._write_stack_dump(handle) -> None`, which writes each thread's name, id and `traceback.format_stack(frame)` from `sys._current_frames()`.

- [ ] **Step 1: Write the failing tests**
  - `test_two_processes_saving_one_project_keep_both_changes`: point `web_app.PROJECTS_FILE` at a temp file in two child processes (each `subprocess.run([sys.executable, "-c", script])`, with the script patching `backend.web_app.PROJECTS_FILE`). Each child calls `update_project({"id": "p", f"field_{n}": i})` 200 times for `i in range(200)`. Assert the final record has `field_0 == 199` and `field_1 == 199`.
  - `test_stack_dump_lists_every_thread_by_name`: start a thread named `"probe-worker"` that waits on an `Event`, call `_write_stack_dump(io.StringIO())`, and assert the text contains `"probe-worker"` and `"test_stack_dump_lists_every_thread_by_name"`.
- [ ] **Step 2: Run them and see them fail.** `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=. python3 -m unittest tests.test_project_store_lock tests.test_stack_dump`. Expected: the lock test loses updates (a field below 199); the dump test fails with `AttributeError: _write_stack_dump`.
- [ ] **Step 3: Implement.** Add the file lock inside `update_project` (keep the thread lock too). Replace `faulthandler.register` with `signal.signal(SIGUSR1, handler)`. The handler calls `_write_stack_dump(_STACK_DUMP_HANDLE)` and flushes; a Python-level handler runs in the main thread between bytecodes, so it can't crash the process. Keep the docstring's `kill -USR1 <pid>` usage.
- [ ] **Step 4: Run the tests and the smoke gate.** Both new tests pass; the smoke gate exits 0.
- [ ] **Step 5: Commit** `Project saves lock across processes; stack dump is safe under load`.

### Task 2: A module-level work function for every job

**Files:**
- Modify: `backend/calculation_service.py`, `backend/phase1_supervisor_service.py`, `backend/drawing_tasks_service.py`, `backend/new_job_service.py`, `backend/page_preparation_service.py`, `backend/page_inventory_service.py`, `backend/page_extraction_service.py`
- Test: `tests/test_job_work_entries.py` (new)

**Interfaces:**
- Produces, in each of the 7 modules: `def run_job(web, project_id: str, step, fields: dict) -> dict | None`. It's the body of today's nested `work`, reading every value the closure captured from `fields`. Each module's `_JOB.start(...)` call passes `work=lambda web, project_id, step: run_job(web, project_id, step, fields)` with the **same `fields` dict it writes to the job file**. So a value the closure used must be added to `fields` if it isn't there. Known case: `calculation_service.start` must add `"include": include` (the `_include_map(data)` result) and `"reviewer": reviewer`. Behaviour is unchanged: thread mode still runs the same code.

- [ ] **Step 1: Write the failing test.** `test_every_job_has_a_module_level_run_job_using_only_its_fields`: for each of the 7 modules, assert `callable(module.run_job)`. Then for `calculation_service`, patch `_JOB.start` to capture `(fields, work)`, call `calculation_service.start(web_stub, project_stub, {"phase": "full", "reviewer": "QA", "include": {"room-a": False}})`, and assert `fields["include"] == {"room-a": False}` and `fields["reviewer"] == "QA"`. Then do the same capture for `phase1_supervisor_service.start` and `drawing_tasks_service.start`, asserting each captured `fields` is JSON-serialisable (`json.dumps(fields)` doesn't raise).
- [ ] **Step 2: Run it and see it fail.** Expected: `AttributeError: module 'backend.calculation_service' has no attribute 'run_job'`.
- [ ] **Step 3: Implement** the 7 `run_job` functions as described above. Move the closures' bodies; don't change what they do.
- [ ] **Step 4: Run** `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=. python3 -m unittest tests.test_job_work_entries` plus each touched module's existing test file (`tests/test_calculation_service.py`, `tests/test_phase1_supervisor*.py`, `tests/test_drawing_tasks*.py`, `tests/test_new_job*.py`, `tests/test_page_*.py`), then the smoke gate. All pass.
- [ ] **Step 5: Commit** `Each background job's work is a module-level run_job`.

### Task 3: BackgroundJob can run a job in a child process

**Files:**
- Create: `backend/job_worker.py`
- Modify: `backend/job_runner.py` (`BackgroundJob.__init__`, `start`, `status`, `request_restart`, `_create`, `_run`)
- Test: `tests/test_job_worker.py` (new), `tests/fixtures_job_worker.py` (new; module-level fixture jobs)

**Interfaces:**
- Consumes: `run_job(web, project_id, step, fields)` (Task 2).
- Produces:
  - `job_runner.out_of_process_enabled() -> bool`: `os.environ.get("ARCHIE_JOBS_OUT_OF_PROCESS") == "1"`.
  - `BackgroundJob(file_name, steps, thread_name, interrupted_message, entry: str | None = None)`. `entry` is `"module:attribute"` naming this module-level `BackgroundJob` instance (for example `"backend.calculation_service:_JOB"`), and the job's module must define `run_job`.
  - `BackgroundJob.start(...)` unchanged, but when `entry` is set and `out_of_process_enabled()`, it spawns `[sys.executable, "-m", "backend.job_worker", "--job", entry, "--project-id", project["id"], "--review-dir", project["review_dir"], "--job-id", job_id]` with `cwd` set to the repo root, `start_new_session=True`, and stdout/stderr appended to `<review_dir>/<file_name stem>.log`. It records `"worker_pid"` in the job file and **does not** add the key to `self.running`.
  - `BackgroundJob.run_in_this_process(web, project, job_id) -> None`: writes `pid = os.getpid()` into the job file, then runs `_run` synchronously with `work = lambda web, pid_, step: module.run_job(web, pid_, step, fields_from_job_file)`. If `_run` created a replacement (a restart), it runs that replacement in the same loop, not in a new thread.
  - `job_worker.main(argv: list[str]) -> int`: imports `backend.web_app` as `web`, sets `project = web.project_by_id(project_id) or {"id": project_id, "review_dir": review_dir}`, resolves `entry`, and calls `run_in_this_process`. Returns 0, or 1 when the job file's `job_id` doesn't match `--job-id`.
  - In a child process (`ARCHIE_JOB_WORKER=1`, set by `main`), a finished run's chained `maybe_start_phase1` starts the next job as **another child**, never a thread.
  - `status()` counts a run as alive when its `pid` or its `worker_pid` is a live process.

- [ ] **Step 1: Write the failing tests** in `tests/test_job_worker.py`, using `tests/fixtures_job_worker.py`, which defines module-level `BackgroundJob` instances `QUICK_JOB`, `SLOW_JOB` and `CRASH_JOB` with `entry` set, plus `run_job` functions selected by `fields["kind"]`. All tests set `ARCHIE_JOBS_OUT_OF_PROCESS=1` and use a temp review dir:
  - `test_a_job_runs_in_another_process_and_finishes`: `QUICK_JOB.start` returns at once. Poll `status()` until `status == "done"` (timeout 20 s). The job file's `pid != os.getpid()`. `fields` written by the child (`{"ran_in": pid}`) show the child's pid.
  - `test_a_killed_worker_shows_interrupted_with_try_again`: start `SLOW_JOB` (it loops `checkpoint()` and sleeps for 60 s), `os.kill(worker_pid, SIGKILL)`, and assert `status()["status"] == "interrupted"` and `recovery["label"] == "Try again"` within 5 s.
  - `test_restart_stops_the_child_and_runs_one_replacement`: start `SLOW_JOB`, call `start(..., action="restart")`, and assert the first child exits within 10 s and exactly one new `job_id` runs. At no point are two live pids recorded for this job file.
  - `test_a_job_started_inside_a_worker_starts_its_own_worker`: a `QUICK_JOB` whose `run_job` starts `SLOW_JOB`. Assert `SLOW_JOB`'s pid is neither the test's pid nor `QUICK_JOB`'s child pid, and that it's still alive after `QUICK_JOB`'s child exits.
  - `test_a_new_server_process_sees_a_running_child`: start `SLOW_JOB`, then create a **new** `BackgroundJob` instance for the same file (empty `running` set, like a restarted server) and assert its `status()["status"] == "running"`.
  - `test_thread_mode_is_unchanged_without_the_switch`: with `ARCHIE_JOBS_OUT_OF_PROCESS` unset, `QUICK_JOB` records `pid == os.getpid()` and runs in a thread named `QUICK_JOB.thread_name`.
- [ ] **Step 2: Run them and see them fail.** `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=. python3 -m unittest tests.test_job_worker`. Expected: `TypeError` on the `entry` argument.
- [ ] **Step 3: Implement** the interfaces above. Read `fields` back from the job file in the child; don't pass them on the command line.
- [ ] **Step 4: Run** `tests.test_job_worker`, all `tests/test_job_runner*.py`, then the smoke gate. All pass. (Claude runs these if Codex's sandbox can't spawn processes.)
- [ ] **Step 5: Commit** `BackgroundJob can run a job in a child process`.

### Task 4: The seven jobs and the drawing review run out of process

**Files:**
- Modify: the 7 modules from Task 2 (add `entry="<module>:_JOB"` to each `BackgroundJob(...)`), `backend/skill_workflow_service.py` (`_CONTROL` gets `entry`; the raw worker thread near line 4639 becomes a `run_job` started through `_CONTROL`)
- Test: `tests/test_job_work_entries.py` (extend)

**Interfaces:**
- Consumes: Task 3's `entry` and `run_in_this_process`.
- Produces: in out-of-process mode, no `threading.Thread` is started by these 8 modules for their main work. The `ThreadPoolExecutor`s *inside* a run stay; they now live in the child.

- [ ] **Step 1: Write the failing test.** `test_every_job_names_its_entry`: for each of the 8 module-level `BackgroundJob` instances, assert `job.entry == f"{module.__name__}:{attribute}"`, and that importing the entry resolves to the same object.
- [ ] **Step 2: Run it and see it fail.** Expected: `entry is None`.
- [ ] **Step 3: Implement.** For `skill_workflow_service`, move `_run_worker`'s arguments (`run_id`, `source_fp`, `catalog`) into the `_CONTROL` job's `fields`, which must be JSON-serialisable. If `catalog` isn't, store what's needed to rebuild it.
- [ ] **Step 4: Run** the test, `tests/test_skill_workflow*.py`, then the smoke gate. All pass.
- [ ] **Step 5: Commit** `Jobs and the drawing review name their worker entry`.

### Task 5: The uncertainty-range calculation runs out of process

**Files:**
- Modify: `backend/assumption_range_service.py` (`_start`, `_RUNNING`)
- Test: `tests/test_assumption_range_service.py` (extend; create it if it's missing)

**Interfaces:**
- Produces: `assumption_range_service._JOB = BackgroundJob("assumption_range_job.json", [("cases", "Working out the range")], "assumption-range", "The range calculation stopped before it finished.", entry="backend.assumption_range_service:_JOB")` and `run_job(web, project_id, step, fields)` wrapping `_run_logged`. `_start(project) -> bool` keeps its contract: it returns False when a run is already going for that folder.

- [ ] **Step 1: Write the failing test.** `test_range_runs_as_a_background_job_and_refuses_a_second_start`: with `_run_logged` patched to wait on an `Event`, `_start(project)` returns True; a second `_start` returns False; after the event is set, `_JOB.status(project)["status"] == "done"`.
- [ ] **Step 2: Run it and see it fail.** Expected: `AttributeError: _JOB`.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the test and the smoke gate. Both pass.
- [ ] **Step 5: Commit** `The range calculation is a background job`.

### Task 6: The server runs jobs out of process; prove the latency

**Files:**
- Modify: `backend/web_app.py` (`main`: `os.environ.setdefault("ARCHIE_JOBS_OUT_OF_PROCESS", "1")` before the server starts)
- Create: `tools/bench_request_latency.py`
- Docs: `docs/superpowers/plans/2026-11-29-background-jobs-out-of-process.md` (tick the steps; add the measured numbers)

**Interfaces:**
- Produces: `tools/bench_request_latency.py --port N --project-id ID --seconds 60`, which starts a full calculation through `POST /api/job-calculation`, requests `/api/projects` and `/api/job-status` every 0.5 s until the job ends, and prints `p50`, `p95` and `max` for each plus the job's final status. Exit 0 when the job is `done`.

- [ ] **Step 1: Baseline (Claude).** Run the bench against a **main** server on a re-pointed copy of the Mosman job. Record p95/max (expected: seconds, as measured 29 Nov).
- [ ] **Step 2: Implement** the `main()` switch and the bench tool (Codex).
- [ ] **Step 3: Measure (Claude)** on the branch server with the same copy. Pass when `/api/projects` p95 ≤ 0.3 s and max ≤ 1 s while the calculation runs, and the calculation ends `done`.
- [ ] **Step 4: Calculation check (Claude).** Recalculate a Turramurra copy on the branch server: **14.481 kW, 16 of 22 rooms**. Run the smoke gate and the full Playwright suite: both pass.
- [ ] **Step 5: End-to-end (Claude).** On a fresh copy of the Mosman PDF with `ARCHIE_AI_PROVIDER=codex_cli`, run the whole job as on 29 Nov. Every stage must start and finish by itself, each job file's `pid` must differ from the server's, and no request may take over 1 s at any point. This run also checks PR #53's corner change with real AI calls: report the corner-call count and refusals against 29 Nov (33 calls, 7 rooms refused twice).
- [ ] **Step 6: Commit and open the PR** `Run background jobs in a child process`, with the before/after latency table, the Turramurra figure and the Mosman run summary.

## Results (29 Nov 2026)

Tasks 1–5 and Task 6 Steps 1–4 are done (each coded by Codex, then reviewed and checked by Claude). Measured with
`tools/bench_request_latency.py` during a full recalculation, with no AI calls, on copies of the jobs:

| Job | Server | `/api/projects` p50 / p95 / max | `/api/job-status` p50 / p95 / max |
|---|---|---|---|
| Mosman | main (threads) | 0.047 / 2.162 / 4.783 s | 0.727 / 3.884 / 7.089 s |
| Mosman | branch, run 1 | 0.021 / 1.124 / 1.796 s | 0.341 / 2.415 / 5.260 s |
| Mosman | branch, run 2 | 0.025 / 0.072 / 1.632 s | 0.408 / 0.592 / 2.773 s |
| Turramurra | branch | 0.018 / 0.051 / 1.857 s | 0.251 / 1.219 / 11.299 s |

- The calculation ran in its own process (Mosman: job pid 18335, server pid 18323).
- Turramurra on the branch: **14.481 kW, 16 of 22 rooms**, the same as main.
- Smoke gate: 236 checks passed. Playwright: 105 passed.
- **Target not fully met.** `/api/projects` p95 is now ≤ 0.3 s, but the max is still 1.6–1.9 s, and `/api/job-status` reached 11.3 s on
  Turramurra. Stack samples put the remaining time in the request handlers themselves: after the child rewrites the job's files, the server
  rebuilds its model view on the next request (`equipment_catalogue.candidates → normalise`,
  `ai_preliminary_service._stale_reasons → job_files.signature`, `value_resolution.validate_value_resolution`), and those rebuilds compete
  for the server's interpreter lock with other requests. A follow-up plan handles that; it isn't caused by background threads.
- Step 5 (an end-to-end Mosman run with AI) is still to do.
