# Wall-network tracing (approach A) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Let the local wall step outline more rooms, so the AI's sketch and corner-pick calls become a fallback, without changing any load downward.

**Architecture:**
- A free measuring tool replays today's local wall step (`autonomous_tasks_service._p0_followup_packets`' local part) on copies of saved jobs, and classifies every traced room.
- Fixes to the local step follow its counts.
- A setting (off by default) lets rooms with a clear local outline skip the AI sketch and corner picks.

**Tech Stack:** Python 3.12, shapely 2, unittest.

**Spec:** `docs/superpowers/specs/2026-12-18-wall-network-design.md`

## Global Constraints
- No paid AI calls. Replays make `ai_provider.get` and `ai_provider.recorded` raise.
- Never write under `output/`. Each job is replayed on a `cp -c -R` copy with paths rewritten (`scripts/retrace_job_copy._clone`). The tool raises if the source job's file mtimes change.
- A local outline **agrees** with the accepted one at **≥ 90% overlap** (intersection over union) **and area within 5%**.
- The 8 saved drawing sets: `/private/tmp/claude-503/s/961211636115/scratchpad/lo-jobs8.txt` (one job per set).
- Scanned (raster) pages and pages without wall styles keep today's tracing.
- The new behaviour is behind a setting that's **off by default**.

## Review Focus
- **A room name printed twice on one page** (two "Bed" labels): both label points count, and a space holding two copies of the same name isn't "shared".
- **A room traced in several parts** (`part_count > 1`): compare the union of its parts with the union of the spaces its names fall in.
- **A page whose calibration or context can't be built:** that page is reported with the reason, and the rest of the job still runs.
- **A label point exactly on a wall line:** it's in no space; report "name not inside any space", never crash.
- **A replay that raises inside the app's code:** the job is reported as failed with the error, and the other jobs still run.

---

### Task 1: Measuring tool
**Files:** Create `tools/local_trace_check.py`. Test `tests/test_local_trace_check.py`.

**Interfaces:**
- Produces `classify(rooms, spaces, labels) -> dict[str, dict]`. Inputs:
  - `rooms`: `[{"name", "outline": [[x, y], …]}]`, the accepted traces, image px, parts already joined by name.
  - `spaces`: `[[[x, y], …]]`, the local step's areas.
  - `labels`: `[(name, (x, y))]`.

  It returns `{room name: {"result": one of "agrees", "differs", "no_name_on_plan", "name_not_in_space", "space_shared", "iou": float | None, "area_ratio": float | None}}`.
- Produces `replay_page(root: Path, page: int) -> dict`, which returns `{"spaces", "labels"}` or `{"skipped": reason}`. The reason is `"raster"`, `"no wall styles"`, `"no calibration"`, or the error text.
- Produces `main(argv)`, which takes job ids, plus `--output` (default: the main checkout's `output`) and `--json`.

Steps:
- [ ] Write the tests:
  - `test_a_room_inside_its_space_agrees`: a 3×4 room inside a space 1% bigger gives "agrees".
  - `test_a_space_much_bigger_than_the_room_differs`: a space 30% bigger gives "differs", with `area_ratio` 1.3.
  - `test_two_names_in_one_space_are_shared`: "Kitchen" and "Dining" points in one space give "space_shared" for both.
  - `test_the_same_name_twice_is_not_shared`: two "Bed" points in one space give "agrees".
  - `test_a_name_on_a_wall_is_in_no_space`: gives "name_not_in_space".
  - `test_a_room_without_a_printed_name`: gives "no_name_on_plan".
  - `test_names_match_however_printed`: the trace "Bed 2" matches the printed "BED 2" and "B E D 2" (reuse `room_outline`'s or `room_inference`'s name normalising if one exists; otherwise lower case with letters and digits only).
- [ ] Run `python3 -m unittest tests.test_local_trace_check` and see FAIL.
- [ ] Implement `classify`, then `replay_page`. `replay_page` follows `_p0_followup_packets` exactly:
  1. `_p0_context`;
  2. `_p0_calibration_ready`;
  3. `_p0_is_raster`;
  4. `_p0_wall_style_records` and `_page_wall_style_ids`;
  5. `_completed_wall_styles`;
  6. `_p0_walls_areas`;
  7. `_p0_label_points`.

  `main` copies each job, replays every page that has accepted traces, joins trace parts per room name, classifies, and prints per job and in total.
- [ ] Run the tests and see OK. Commit.

### Task 2: Measure the 8 drawing sets
- [ ] Run the tool on the 8 jobs, and save the output to the scratchpad.
- [ ] Record in the PR: per result, the count and the share of rooms, and for each failing result the rooms.
- [ ] **Decision point:** take the results that cover the most rooms in "name_not_in_space", "space_shared" or "differs", and read 2–3 rooms of each on the page image to find the cause. Each cause becomes one Task 3 fix: a failing test on a small drawn example, then the change in `ai/room_outline.py` or `_p0_walls_areas`, then the 8-job rerun. A fix ships only if no room moves from "agrees" to anything else.

### Task 3: Local fixes, one per cause found in Task 2
For each fix:
- [ ] A failing test on a drawn example, in `tests/test_room_outline.py`.
- [ ] The smallest change.
- [ ] Tests pass.
- [ ] Rerun Task 1's tool on the 8 jobs: "agrees" goes up and no room leaves "agrees".
- [ ] Commit.

### Task 4: Skip the AI for clear local outlines (setting off by default)
**Files:** Modify `backend/autonomous_tasks_service.py`, where the sketch packets (`P0_room_outlines`) and corner-pick packets (`P0_outline_corners`) are built. Test `tests/test_autonomous_tasks.py` or the nearest existing P0 test file.

**Interfaces:** Produces the setting `local_outlines`, read from the app's settings the way other feature switches are read (find the nearest existing switch). It's off by default.

Steps:
- [ ] Write the tests:
  - With the setting off, packets are unchanged.
  - With it on, a room whose local space holds only its name, is at least `room_outline.minimum_room_area(name)`, and is within 5% of any printed area gets no sketch or corner-pick packet. It's saved with method `enclosed_walls`, as enclosed rooms are today.
  - With it on, a room failing any of those three checks still gets its packets.
- [ ] Run and see FAIL. Implement. Run and see OK. Commit.

### Task 5: Same-load and call-count check (free)
- [ ] On copies of the 8 jobs, put the local outline into each room Task 4 would accept, then recalculate. Reuse `tools/load_only_check.py`'s worker by running it from its branch's folder, or copy its worker pattern. The load must stay the same or go up.
- [ ] Count, per job, the sketch and corner-pick calls the accepted rooms no longer need.
- [ ] Smoke gate. Codex review of the branch. Push. Open the PR with the numbers. Don't merge.

---

## Outcome (18 Dec 2026): stopped after Task 2, by the user's decision

Task 1 was built (`tools/local_trace_check.py`). Task 2 measured the 8 drawing sets, 146 traced rooms:

| Local wall step vs accepted outline | Rooms |
|---|---|
| Matches (overlap ≥ 90%, area within 5%) | 44 (30%) |
| Spaces found, shape off | 48 (33%); 37 of them overlap under 80% |
| One space over two rooms | 6 (4%) |
| Not enclosed | 48 (33%) |

Why Phase 8 stopped:
- **Every set fails for its own reason.** No common cause turned up that a few local fixes would cover.
- **The accepted outlines are a weak judge.** Many are rough AI corner picks (Turramurra's are mostly rectangles; the sample house's Bed 2 and Bed 3 are skewed), so a correct local outline can score as off-shape. Proving a fix helps would mean checking rooms by eye.

**One real bug found, not fixed (candidate for later):** walls drawn as a dark filled box under the whole building, with a white box painted on top, disappear. `room_outline.wall_geometry` drops any filled shape thicker than `MAX_FILLED_WALL_MM` (400 mm) as a floor fill. Keeping the part still showing once later filled shapes are taken away encloses every room on the sample house's ground floor. Of the 8 sets, only the sample house draws walls this way, so the fix waits for a real client drawing that needs it.

Also seen: on the sample house's upper floor, the AI's wall choice includes the wardrobe joinery fill, which swallows the walk-in robe.

Tasks 3–5 were not started.
