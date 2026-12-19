# Faster edits: skip the work an edit can't affect

**Goal:** after a contractor edits a value (area, height, people, use, cooled, name), the updated load shows sooner,
with exactly the same kW and saved results as now.

**Approach (approved 19 Dec 2026):** no per-room rewrite of the rule code. That code is under 4 s of an update. Instead,
find the steps that redo work their inputs haven't changed, and make them reuse it. Each change is proven on job copies
to give identical kW and identical saved files once time stamps are removed.

**Rules:** no paid AI calls; `output/` is never touched (copies in the scratchpad); no test loosened; one PR per task,
merged only on the user's OK.

## Where the time goes (Turramurra copy, 19 Dec 2026)

| Contractor's wait | Time |
|---|---|
| Save the answers | 0.4 s |
| Calculation (first edit after a first run, main) | about 39 s, of which 20 s is the window step reading every page again |
| Calculation (later edits) | 14–23 s; runs are noisy, so compare medians of 3 |
| Status after the calculation | 5.3 s |
| Summary after the calculation | 2.5 s |

Inside a 14 s calculation no single step is over 3.5 s. The draft geometry is fetched 7 times, the freshness
fingerprints are worked out 6 times, the room proposal 29 times, the calculation takes 3.2 s and the writes 1.7 s.

## Tasks

### Task 1: the window step reuses its own result — done
- **Cause:** the step writes "outside" on walls that have a window, into the room outlines it fingerprints. It
  fingerprinted them *before* writing, so the next run saw changed outlines and read every page again. That run gave
  the same windows and kW and lost the `walls_taken_as_outside` list.
- **Fix:** fingerprint the outlines as saved (`house_windows_service.apply`). Test:
  `test_a_second_run_on_the_same_drawings_reuses_the_saved_windows`.
- **Proof:** first edit 39 s → 14.3 s; kW 15.2258 on main and with the fix; a re-run without an edit keeps the number.

### Task 2: the wait after the calculation (status 5.3 s, summary 2.5 s)
- Find out what the status and summary redo after a calculation. The calculation runs in its own process, so the
  server's in-memory caches go cold when it writes files. Where the calculation already worked a value out, save it in
  the job folder keyed by its inputs, as `preliminary_geometry_fingerprint.cache` already does, so the server reads it
  instead of working it out again.
- **Proof:** the status and summary payloads are identical to main's after the same edit; median of 3 runs.

### Task 3: repeated work inside the calculation
- Only if a change saves at least 2 s (median of 3) with identical outputs. Candidates: the draft geometry
  (7 fetches; built from scratch in each new process), the freshness fingerprints (6 times), the room proposal (29).
- Drop any candidate that needs a new rule about when a cache is still valid: a wrong cache shows an old load as
  current, which is worse than a slow one.

## Checks before each PR
- Smoke gate (exit 0); Playwright only if the frontend changed.
- Turramurra on a fresh copy: first run 15.2179 kW, the same as main.
- The same edit sequence on main and the branch: identical kW at every step, and identical saved files with stamps
  removed.
