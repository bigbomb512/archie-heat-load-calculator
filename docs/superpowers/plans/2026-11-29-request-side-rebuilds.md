# Fast Status Requests While a Job Runs: Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.
> **Execution (user decision 2026-11-29):** every coding task is done by a Codex agent. Claude reviews each diff, runs the checks Codex's sandbox can't, commits and opens the PR.

**Goal:** `/api/job-status` (and the other screens built from the model view) stays under 1 s while a job runs. Today the first request after a job rewrites its files takes 11–14 s on Turramurra.

**Architecture:** Builds on PR #55, where jobs run in a child process. The server currently pays for two things on the first request after a child changes files: (1) content fingerprints of the changed JSON files (`ai_preliminary.fingerprint`: parse, normalise and `json.dumps` each 70–80 MB file) and (2) rebuilding the model view (`ai_preliminary_service._response`). Both move into the child, at the end of each run, and are saved beside the job's files. The server reuses them whenever the saved file stamps still match, and falls back to computing them exactly as today otherwise. **Fingerprint values don't change**, so no saved job shows as out of date because of this.

**Tech Stack:** Python 3.12 standard library.

**Spec:** No separate spec. Evidence below, measured 29 Nov 2026 on a copy of Turramurra with the branch of PR #55.

## Evidence

- Branch of #55, full recalculation: `/api/projects` p95 0.051 s, but `/api/job-status` p95 1.219 s and max **11.299 s**.
- Warm process, then the 32 files a calculation rewrites get new timestamps: one `job_service.status` call takes **14.30 s** (0.28 s before). By own time: `json` encode 3.2 s and `ai_preliminary.normalise` 3.5 s cumulative (fingerprinting), `json` decode 2.9 s (re-reading big files), `deepcopy` 2.5 s, `geometry_resolution.add_witness` 0.7 s.
- `ai_preliminary_service._file_fingerprint` already memoises per process by `(mtime_ns, size, inode, use_saved)`, but each process starts empty, and a server request is the first to see a child's new file.
- `certificate_constructions.read_job` (`pdftotext`, about 3.6 s) is memoised by the PDF and page-file stamps, which a calculation doesn't change. It's a once-per-process cost and is out of scope.

## Global Constraints

- Codex command as in the previous plan (`codex exec --ignore-user-config -m gpt-6-sol -s workspace-write … -C <worktree>`). Claude runs git, the smoke gate, Playwright and anything needing localhost.
- Every task ends with `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=. python3 tools/mandatory_smoke_gate.py` exiting 0.
- Never delete, skip or loosen a test or change an existing expectation. Never touch `output/`. **No calculation value, method or fingerprint value changes.**
- A saved helper file is only ever a cache. If it's missing, unreadable, from another code version, or its stamps don't match, the server computes exactly as today.
- Turramurra on a copy after the last task: **14.481 kW, 16 of 22 rooms**.

## Review Focus

1. **A stale cache must never be served.** If a file changes after its fingerprint was saved (new mtime, size or inode), the saved value is ignored. Test in Task 1.
2. **Two processes writing the cache at once** (the child finishing while the server saves a miss) must leave a valid file, never a half-written one. Test in Task 1.
3. **A code change that alters the model view** must not serve a view saved by older code. The saved view carries a version and the code's fingerprint rule version (`MODEL_RULES_VERSION` or equivalent). Test in Task 2.
4. **A job folder copied or moved elsewhere** (as in our scratch copies) must not reuse entries keyed by the old absolute path. Key entries by file name within the folder, not by absolute path. Test in Task 1.
5. **A run that fails part-way** writes no view, or one that the next request ignores because the stamps no longer match. Test in Task 2.

---

### Task 1: File fingerprints saved beside the job and warmed by the worker

**Files:**
- Modify: `backend/ai_preliminary_service.py` (`_file_fingerprint`)
- Create: `backend/fingerprint_cache.py`
- Modify: `backend/job_runner.py` (`BackgroundJob._run`: after a run ends `done`, in a worker process, call the warm hook)
- Test: `tests/test_fingerprint_cache.py` (new)

**Interfaces:**
- `fingerprint_cache.CACHE_NAME = ".fingerprints.cache"` in the job folder: `{"version": 1, "entries": {"<file name relative to the job folder>|<use_saved>": [mtime_ns, size, inode, fingerprint]}}`.
- `fingerprint_cache.lookup(path: Path, use_saved: bool) -> str | None` returns the saved fingerprint only when the stamps match.
- `fingerprint_cache.store(path: Path, use_saved: bool, fingerprint: str) -> None` does a read-merge-write under an `fcntl` lock on a file in the system temp folder (named from a hash of the job folder path) and an atomic replace. Entries are capped at 2,000.
- `fingerprint_cache.warm(root: Path) -> int` fingerprints every `*.json` in the folder whose stamps aren't in the cache, through `ai_preliminary_service._file_fingerprint` for both `use_saved` values that the code uses, and returns the count.
- `_file_fingerprint` order: the in-memory memo, then `lookup`, then compute and `store`. Values are unchanged.

- [ ] **Step 1: Write the failing tests.**
  - `test_a_saved_fingerprint_is_reused_only_while_the_file_is_unchanged`
  - `test_two_processes_storing_at_once_leave_a_valid_cache` (two subprocesses × 200 stores)
  - `test_a_copied_job_folder_does_not_reuse_entries_from_another_path`
  - `test_the_saved_value_equals_ai_preliminary_fingerprint` (identical values)
  - `test_a_worker_run_warms_the_fingerprints_of_files_it_changed` (with `ARCHIE_JOB_WORKER=1`, a fixture job writes a JSON file; after the run, `lookup` returns its fingerprint)
- [ ] **Step 2: Run them and see them fail.** `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=. python3 -m unittest tests.test_fingerprint_cache`.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run the tests and the smoke gate (Claude).** Check that no existing test sees `.fingerprints.cache` as an unexpected file. If one does, tell Claude; don't change the test.
- [ ] **Step 5: Commit** `Fingerprints saved beside the job and warmed by the worker`.

### Task 2: The model view saved by the worker and reused by the server

**Files:**
- Modify: `backend/ai_preliminary_service.py` (`get` / `_response` for `response_view="workspace"` with `check_freshness=True`, the view `job_service.status` and `job_plan_service` ask for)
- Modify: `backend/job_runner.py` (the warm hook from Task 1 also saves the view)
- Test: `tests/test_saved_model_view.py` (new)

**Interfaces:**
- `ai_preliminary_service.VIEW_CACHE_NAME = ".workspace_view.cache"` holds `{"version": 1, "rules": <the module's existing model-rules version constant>, "signature": <job_files.signature(root) as a list>, "view": <the response>}`.
- `ai_preliminary_service.save_workspace_view(web, project) -> bool` builds the view as today and saves it with the signature taken **before** building. If the signature changed while building, it doesn't save.
- In `get(..., "workspace", check_freshness=True)`: when the saved file's version and rules match and its signature equals `job_files.signature(root)`, return the saved `view`. Otherwise compute as today.

- [ ] **Step 1: Write the failing tests.**
  - `test_a_saved_view_is_returned_while_no_file_changed` (assert `_response` isn't called)
  - `test_any_changed_file_makes_the_server_build_the_view_again`
  - `test_a_view_saved_by_older_rules_is_ignored`
  - `test_a_view_is_not_saved_when_a_file_changes_while_it_is_built`
  - `test_the_saved_view_equals_the_built_view` (on a small fixture job: `json.dumps` of both, sorted keys, equal)
- [ ] **Step 2: Run them and see them fail.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run the tests and the smoke gate (Claude).**
- [ ] **Step 5: Commit** `The workspace view is saved by the worker and reused while nothing changed`.

### Task 2c: Read-only screens don't rebuild the view while a job runs (added 29 Nov after the end-to-end run)

**Why:** in the end-to-end Mosman run (#52–#55 combined), a `/api/job-status` took **22.65 s**, and others 0.3–2.3 s, while the building-model
check ran in its child. Stack samples showed each poll rebuilding the view (`_response → _stale_reasons → _current_sources`). Tasks 1–2
warm the caches only when a run ends, but a long run rewrites files many times along the way.

**Files:** `backend/ai_preliminary_service.py`, `backend/job_service.py` (`status`), `backend/job_plan_service.py` (`_get`), `backend/job_runner.py`;
Test: `tests/test_saved_model_view.py` (extend).

**Interfaces:**
- `ai_preliminary_service.get(web, project, response_view, check_freshness, while_running="build")`. With `while_running="saved"`: when
  `job_runner.folder_busy(root)` is true and a saved view exists (inputs key matching, any signature), return it with `"view_updating": True`
  added. Otherwise behave as before. Only `job_service.status` and `job_plan_service._get` pass `"saved"`. POST and action paths keep the
  default, so they always build.
- `job_runner.folder_busy(root: Path) -> bool` is true when any `*_job.json` or `skill_workflow_control.json` in the folder has status
  queued/running/stopping with a live `pid` or `worker_pid` that isn't this process.
- In a worker, `BackgroundJob.step()` refreshes the saved view (and warms fingerprints) when the step changes, at most once every 30 s per
  run, never failing the run if the save fails.

- [ ] Tests:
  - `test_status_returns_the_saved_view_marked_updating_while_another_process_runs_a_job` (assert `_response` isn't called)
  - `test_actions_still_build_the_view_while_a_job_runs`
  - `test_no_saved_view_while_a_job_runs_builds_as_before`
  - `test_a_worker_step_change_refreshes_the_saved_view_at_most_every_30_s`
- [ ] Run them and see them fail, implement, run them and the smoke gate (Claude), then commit.

### Task 3: Measure and check (Claude)

- [ ] **Step 1:** `tools/bench_request_latency.py` on Turramurra and Mosman copies, with the server on this branch. Pass when `/api/job-status` max ≤ 1 s and `/api/projects` max ≤ 1 s during the calculation.
- [ ] **Step 2:** Turramurra recalculated on a copy: **14.481 kW, 16 of 22 rooms**. Smoke gate and full Playwright suite pass.
- [ ] **Step 3:** Open the PR, based on `fix/jobs-out-of-process` (#55), with the before and after table.

## Results (29 Nov 2026)

Tasks 1, 2 and 2c are done, plus four fixes found by measuring. Each was coded by Codex and reviewed, measured and checked by Claude:
liveness-based busy check, a signature without job-progress files, a view key on only the project fields the view reads, and jobs-list
facts refreshed first and used while a job runs. Measured with `tools/bench_request_latency.py`, two full calculations per job on copies:

| Job, run | `/api/projects` p95 / max | `/api/job-status` p95 / max |
|---|---|---|
| Turramurra, main (threads) | — / 4.8 s (Mosman) | — / 7.1–11.3 s |
| Turramurra, #55 only | 0.051 / 1.857 s | 1.219 / 11.299 s |
| Turramurra, this branch, run 1 | 0.074 / 0.524 s | 0.056 / 10.367 s |
| Turramurra, this branch, run 2 | 0.081 / 0.539 s | 0.033 / **0.060 s** |
| Mosman, this branch, run 1 | 0.097 / 0.551 s | 0.386 / 5.217 s |
| Mosman, this branch, run 2 | 0.100 / 0.681 s | 0.088 / **0.090 s** |

- **Target met on run 2** (normal use with a saved view): every request under 1 s during a full calculation.
- **Run 1 is slow once per job after a code update.** The saved view's key includes a stamp of the code, so a view built by older code is
  never served; the first poll rebuilds it. This is deliberate (correct over fast) and happens once per job per update.
- Turramurra: **14.481 kW, 16 of 22 rooms**, unchanged. Smoke gate: 239 checks passed.
