# One-Pass Room Outlines: Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** On a vector house plan, each floor's rooms come from one deterministic pass (walls → enclosed areas → names from the printed labels inside them), written once by one writer. The AI answers only the wall-style choice and what the pass can't settle, so the same PDF gives the same rooms whichever model runs.

**Architecture:** A new pure module `ai/one_pass_outlines.py` composes functions that already exist in `ai/room_outline.py` (`enclosed_rooms`, `unenclosed_named_floor`, `labels_in_area`, `split_open_plan`) and, unlike `_p0_walls_areas`, keeps the names. A backend writer saves a page's whole result in one `persist_ai_determined_traces` call. Leftover questions carry the exact area polygons they show and are applied to those polygons. Two measurement gates (offline, then live) come before the switch; the new path sits behind `ARCHIE_OUTLINES=one_pass` until then.

**Tech Stack:** Python 3.12, shapely 2.2 (already used).

**Spec:** No separate spec. The design and its evidence are in this conversation's findings of 29–30 Nov 2026, summarised under Evidence.

## Evidence

- Every outline failure found on 29–30 Nov came from steps colliding, not from tracing:
  - #59: the wall-style completion added the sheet frame.
  - #61: one misplaced name rejected a floor.
  - #65: an answer was applied to areas found again after they had changed.
  - #66: a sketched-outline reply deleted outlines that the room-names step had traced.
  - Six steps can write a page's outlines: `P0_room_names`, `P0_room_outlines`, `P0_outline_corners`, `P0_unnamed_space`, the tenancy outline, and the outline checks of #58.
- `_p0_walls_areas` already finds walls (chosen styles, plus `paired_wall_geometry` when the areas are fewer than the names), closes doorways (`enclosed_rooms`, `DEFAULT_DOOR_GAP_MM = 1000`), adds unenclosed named floor, and splits open plans at the printed names. It returns polygons without names, and `P0_room_names` then asks the AI to name every numbered area.
- `_p0_label_points(root, page, context)` already gives `[(room name, (x, y))]` in page-image pixels from the text layer, with title-block text left out.
- All-luna pair on Mosman: 5.70 vs 8.61 kW. Sol pair: 9.55 vs 9.48 kW.
- Turramurra has no engineer-drawn outlines (all 34 are AI). Its reference is the room scope approved on 27 Nov (`room_scope_confirmation.json`): 16 included rooms with name, level and area, 296 m² in total.

## Global Constraints

- Scope: **vector plans of dwellings** (`house_windows_service.is_dwelling`). Raster plans and shops keep today's path unchanged.
- Codex command (from the worktree root, prompt on stdin): `env -u OPENROUTER_API_KEY -u ANTHROPIC_API_KEY -u OPENAI_API_KEY -u DEEPSEEK_API_KEY codex exec --ignore-user-config -m gpt-6-sol -s workspace-write -c web_search='"disabled"' --disable browser_use --disable computer_use --disable in_app_browser --disable apps -C <worktree> - < prompt.md`. Codex can't commit or bind localhost.
- Every task ends with `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=. python3 tools/mandatory_smoke_gate.py` exiting 0. Never delete, skip or loosen a test. Never touch `output/`; work on copies.
- Turramurra recalculated on a copy after each task that touches `ai/` or backend calculation code. With the flag **off** it must stay at **14.481 kW, 16 of 22 rooms**.
- Stored room identities (`room-use:<level>:<name>`) keep their format. The one-pass path names rooms through `room_proposal.save_use_named_rooms(..., named_on_plan=True)`, as `P0_room_names_read` does.
- Start Tasks 3–6 only after PRs #57–#66 are merged: they edit the same functions. Tasks 1–2 add new files and can start now.

## Review Focus

1. **A name printed twice on one floor** ("BED" in three bedrooms): each area keeps its own room, numbered as `_number_repeated_house_bedrooms` numbers them. Test in Task 1.
2. **A name printed outside every area** (a balcony label sitting on its balustrade line): it goes to the nearest area within `OPEN_PLAN_LABEL_REACH_MM`, else it is reported as unplaced, never dropped silently. Test in Task 1.
3. **Two names too close to split between** (an open "LIVING / DINING" label pair): the area stays whole under the first name and is listed as `ambiguous`, so a leftover question can split it. Test in Task 1.
4. **A floor whose wall-style answer isn't in yet**: the pass produces nothing for that page and no outline is written. The page waits, as today. Test in Task 4.
5. **An engineer's hand-drawn outline on the page**: the writer never replaces a reviewer trace. Test in Task 3.

---

### Task 1 (Claude): The one-pass trace of a page

**Files:** Create `ai/one_pass_outlines.py`; Test `tests/test_one_pass_outlines.py` (use the fixtures in `tests/test_room_outline.py`: `two_room_plan`, `VIEWPORT`, `MM_PER_PX`, `WALL`).

**Interfaces:**
- Produces:
  - `PageRoom = namedtuple("PageRoom", "name polygon source")`. `source` is one of `"label"`, `"split"` or `"open_floor"`.
  - `PageResult = namedtuple("PageResult", "rooms unnamed ambiguous unplaced")`. `rooms` is `list[PageRoom]`, `unnamed` is `list[Polygon]`, `ambiguous` is `list[tuple[list[str], Polygon]]`, and `unplaced` is `list[str]`.
  - `trace_page(walls, viewport, mm_per_px, labels, segments) -> PageResult`, where `labels` is `[(name, (x, y))]` as `_p0_label_points` returns them.
- Rule:
  - `areas = enclosed_rooms(walls, viewport, mm_per_px)`, plus `unenclosed_named_floor(walls, areas, labels, viewport, mm_per_px)`.
  - Each label belongs to the area that contains it, else to the nearest area within `OPEN_PLAN_LABEL_REACH_MM`, else it is `unplaced`.
  - An area with 0 labels goes to `unnamed`. With 1 label it becomes a room with source `"label"`. With 2 or more, `split_open_plan` divides it: named pieces become `"split"` rooms, unnamed pieces go to `unnamed`, and if nothing could be split the area goes to `ambiguous`.
  - Repeated names are numbered with the " (n)" convention of `_number_repeated_house_bedrooms`, ordered top to bottom, then left to right.
  - Output order is deterministic: rooms by (name, centroid y, centroid x).

- [ ] Tests:
  - `test_one_label_per_area_names_each_room` (two-room plan, labels "BED 1" and "BATH" → both named, source "label", no unnamed)
  - `test_an_area_without_a_label_is_unnamed`
  - `test_two_names_in_one_area_are_split` (open plan with "LIVING" and "DINING" far apart → two "split" rooms whose areas sum to the area within 1 %)
  - `test_names_too_close_to_split_are_ambiguous` (Review Focus 3)
  - `test_a_repeated_name_is_numbered` (Review Focus 1: "BED" in both rooms → "BED (1)", "BED (2)", top one first)
  - `test_a_label_outside_every_area_reaches_the_nearest_or_is_unplaced` (Review Focus 2)
  - `test_the_same_input_gives_the_same_result` (run twice and compare names and WKB)
- [ ] Smoke gate. Commit and open the PR. No calculation code is touched, so no Turramurra run is needed.

### Task 2 (Claude): Offline measurement, Gate 1

**Files:** Create `tools/measure_one_pass.py`; Test `tests/test_measure_one_pass.py`.

**Interfaces:**
- Consumes `trace_page` (Task 1) and these backend helpers, read only: `_p0_main_geometry_pages`, `_p0_context`, `_p0_calibration_ready`, `_page_wall_style_ids`, `_completed_wall_styles`, `_p0_label_points`, `_page_level`.
- Gathering walls and segments: extract `_p0_walls(root, page, context, calibration, wall_style_ids, raster_mode) -> (walls, segments)` from `_p0_walls_areas`. Same code and the same cache; `_p0_walls_areas` calls it.
- Produces:
  - `measure(job_root) -> dict`: per page `{"level", "rooms": [{"name", "area_m2"}], "unnamed": int, "ambiguous": [names], "unplaced": [names], "oversized": int}`, plus `"named_share"` (areas named without AI ÷ all areas).
  - `score_against_scope(measured, scope_rows) -> dict`: matches by (level, casefolded name) against `room_scope_confirmation.json` rows with `include: true`, giving `{"matched", "within_15pct", "total_m2", "missing": [...]}`.
  - CLI: `python3 tools/measure_one_pass.py <job copy> [--scope <room_scope_confirmation.json>]`, which prints JSON.

- [ ] Tests:
  - `test_score_counts_a_room_within_15_percent` (a synthetic scope and measurement)
  - `test_a_missing_room_is_listed`
  - `test_names_match_without_case_or_spacing` ("Master Bedroom" vs "MASTER  BEDROOM")
- [ ] **Gate 1.** Run on path-corrected copies of four jobs: Turramurra (`*-1794567651`), the Mosman sol run (`…1796034638`), and both all-luna runs (`…1796038858`, `…1796040268`). Each uses its own saved wall-style answers. Record the results in the PR. Pass when all of these hold:
  - Turramurra: at least 13 of 16 scope rooms matched within 15 %, and the matched total within 10 % of 296 m².
  - Mosman: on every floor, at least 80 % of the printed room names placed in a room.
  - No area over 250 m² on any job.
  - Two runs of the tool on the same copy print identical JSON.
  - **If Gate 1 fails, stop and report** which rule failed and on which rooms, before writing Tasks 3–6. The design is wrong somewhere, not the code.
- [ ] Smoke gate. Commit and open the PR.

### Task 3 (Codex, Claude reviews): One writer for a page's outlines

**Files:** Modify `backend/reviewer_room_geometry_service.py` (new function) and `backend/autonomous_tasks_service.py` (new `_save_one_pass_page`); Test `tests/test_one_pass_writer.py`.

**Interfaces:**
- Produces `_save_one_pass_page(web, project, root, page, result: PageResult, run_id, *, answers=None) -> list[dict]`. It:
  - registers `result.rooms` names on the page's level (`save_use_named_rooms(..., "P0_one_pass", ..., named_on_plan=True)`);
  - registers names the leftover `answers` give (`{area_key: name}`);
  - builds rows with `_p0_trace_rows` and `method: "one_pass"`;
  - calls `persist_ai_determined_traces(..., replace_pages=[page])` **once**, replacing every AI outline on the page and keeping reviewer traces.
- Area keys: `area_key(polygon) -> str`, the first 16 hex digits of sha256 over the polygon's WKB with coordinates rounded to 0.1 px. It is stable across runs because Task 1's output is deterministic.

- [ ] Tests:
  - `test_the_page_is_written_once_and_replaces_older_ai_outlines`
  - `test_a_reviewer_trace_on_the_page_is_kept` (Review Focus 5)
  - `test_an_answered_unnamed_area_is_saved_under_its_answer`
  - `test_an_answer_for_an_area_no_longer_found_is_ignored_not_an_error`
- [ ] Claude reviews, runs the smoke gate, commits and opens the PR.

### Task 4 (Claude): Wiring behind `ARCHIE_OUTLINES=one_pass`

**Files:** Modify `backend/autonomous_tasks_service.py` (`_run_all`, `_p0_followup_packets` and the corner, outline and unnamed-space builders); Test `tests/test_one_pass_wiring.py`.

**Interfaces:**
- With the flag on, on a vector page of a dwelling that has an applied wall-style answer:
  - `_run_all` calls `trace_page` and then `_save_one_pass_page`.
  - It builds **one** leftover question per page, the existing `P0_room_names` prompt and validator, listing only `unnamed` and `ambiguous` areas. The packet stores each listed area's `area_key` and its `areas_px`.
  - The `P0_room_outlines`, `P0_outline_corners` and `P0_unnamed_space` builders build nothing for that page.
- Applying the leftover reply maps each number to the packet's `area_key`, then calls `_save_one_pass_page` with `answers`. It never looks the areas up again, which closes the #65 class of failure.
- With the flag off, behaviour is unchanged.

- [ ] Tests:
  - `test_flag_off_changes_nothing` (the existing builders' packets are identical with and without this code)
  - `test_flag_on_a_fully_labelled_floor_asks_no_question`
  - `test_flag_on_only_unnamed_and_ambiguous_areas_are_asked`
  - `test_a_page_without_a_wall_style_answer_writes_nothing` (Review Focus 4)
  - `test_a_raster_page_or_a_shop_keeps_the_old_path`
- [ ] Smoke gate. Turramurra with the flag off must give 14.481 kW, 16 of 22 rooms. Record Turramurra with the flag on as well. Commit and open the PR.

### Task 5 (Claude): Live measurement, Gate 2

- [ ] On a local branch with Tasks 1–4, run Mosman four times with `ARCHIE_OUTLINES=one_pass`: two runs all-luna (`gpt-6-luna`, low effort, every step) and two runs with `gpt-6-sol` at low effort plus luna for PASS1 and PASS2.
- [ ] Pass when all of these hold:
  - each pair's building-only kW within 10 %;
  - the luna and sol averages within 15 %;
  - all four floors have rooms in every run;
  - no outline over the size limits;
  - wall time no worse than the 29–30 Nov runs (12–17 min).
- [ ] Recalculate Turramurra on a copy with the flag on. Explain any difference over 1 % from 14.481 kW room by room.
- [ ] Write the results into the PR for Task 4.

### Task 6 (Claude, after the user approves Gate 2): Switch over

- [ ] Make `one_pass` the default for vector dwellings (`ARCHIE_OUTLINES=legacy` keeps the old path).
- [ ] Document the outline pipeline in `docs/` (AI provider section): what the AI is asked, and what isn't.
- [ ] Smoke gate. Turramurra on a copy: record the new reference kW, with the approved room-by-room explanation. Commit and open the PR.

## Not in this plan

- Shops and offices: the shop answer keys (`evaluations/autonomous/case*.json`, `P0_rooms`) need their own gate first.
- Raster (scanned) plans: they have no text layer to name rooms by.
- Removing the legacy steps' code: only after one release on the new default.
