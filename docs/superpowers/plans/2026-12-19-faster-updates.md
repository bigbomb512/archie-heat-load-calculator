# Faster load updates after an edit — plan (19 Dec 2026)

**Goal:** after a contractor's Apply changes, the load update finishes much sooner, with exactly the same kW.
**Why:** the user doesn't want contractors waiting after each change. #117 made the room maths small (1.3 s); the rest
of a 32 s Turramurra update is repeated work, measured below.

## What one update does today (Turramurra copy, Kitchen +1 m², no profiler: 32.4 s)
- Draft geometry built 4 times (≈2.6–3.9 s each). Rebuilds 2 and 3 happen only because `room_use_resolution.json`
  was rewritten with nothing changed but `updated_at`; rebuild 4 because `ai_preliminary_run.json` was written.
- The stamp-only rewrite also changes that file's fingerprint, so internal gains, airflow and value resolutions are all
  rewritten with new source fingerprints, and the resolve steps' saved copies are thrown away.
- The freshness check (`_sources`, ≈3.3–4.5 s) runs again after the run file is written.
- `apply_final_policy` deep-copies the whole hourly report (several seconds under the profiler).

## Rules
- Same kW as main to the last digit on every check; no calculation value or method changes.
- Only skip work whose result is provably the same: a write whose content is unchanged, a copy nobody changes.
- Tests first; smoke gate, the room-reuse exact-match tool and the Turramurra timing before the PR. No paid calls.

## Tasks
1. **Don't rewrite unchanged resolution files.** `_write` leaves room use, ceiling, internal gains, airflow and value
   resolution files untouched when the new content equals the saved one apart from `updated_at`. Test: a second
   identical write keeps the file's mtime; a real change still writes. Measure.
2. **Geometry not rebuilt for run-file writes it doesn't read.** Only if Task 1 leaves the rebuild after
   `ai_preliminary_run.json`: key that input on the part of the run file the geometry reads. Test: an unrelated run
   field change reuses; a room-proposal change rebuilds.
3. **No needless deep copy in `apply_final_policy`.** Copy only what it changes, if the report's other parts are never
   changed afterwards. Test: the input report is unchanged after the call; result identical to before.
4. **Check and ship.** Exact-match: final report of an edited Turramurra copy byte-compared (minus time stamps) with
   main's; kW recorded; timing before/after; smoke gate; PR (unmerged), listing anything not done and why.
