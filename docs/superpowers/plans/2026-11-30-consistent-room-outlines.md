# Consistent Room Outlines: Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.
> **Execution (user decision 2026-11-30):** Claude codes Tasks 1, 4 and 6; Codex agents code Tasks 2, 3 and 5, and Claude reviews them. Every task is its own branch from main and its own PR.

**Goal:** The same drawing set gives the same rooms, outlines and load each time it runs. Today three runs of the Mosman house gave 10.0, 18.0 and 2.4 kW, and no step tells the engineer when a whole floor went missing.

**Architecture:** Four causes, each fixed where it starts. (1) A wrong wall-style choice produces impossible enclosed areas: prune styles whose areas are implausible, the opposite of the existing `complete_wall_styles`. (2) A floor's whole room-name reply is refused when one name resolves to another floor's room. (3) Level spellings the matcher doesn't know ("LGF", "FIRST FL"). (4) Refused tasks left "waiting for reply" without being reported as unanswered. Then (5) non-deterministic output order, and (6) model routing by step, checked by repeated end-to-end runs.

**Tech Stack:** Python 3.12, shapely 2.2 (already used).

**Spec:** No separate spec. Evidence below, from the Mosman runs of 29–30 Nov 2026 (scratch copies under the session scratchpad).

## Evidence

- Outlines were 37 of 39 (run A) and 42 of 42 (run B) `enclosed_walls`: computed from wall lines, not sketched. The giant ones (Living 415 m², Office 249 m²) come from the wall-style choice.
- `P0_wall_styles` answers: the three `gpt-6-luna` runs agree with each other, and the two `gpt-6-sol` runs agree with each other, but the models disagree. On pages 2 and 4, luna chose only `style-9b1117bacc` (legend "35 shapes, 379.5 m drawn": long boundary lines); sol chose `style-76b06513c5` + `style-da60c4942c` (page 2) or `style-53baf26d21` (page 4). `room_outline.complete_wall_styles` only **adds** styles when too few rooms are enclosed; nothing removes a wrong one.
- Run C: `P0_room_names` for pages 2, 4 and 5 were refused twice ("AI room outline room identity belongs to another plan level.", raised in `reviewer_room_geometry_service.persist_ai_determined_traces`). Page 2 offered only `["Cellar", "Storage"]` for 12 areas; the reply's "Storage" resolved to a same-named room on another level, and the whole page was rejected. Those tasks stayed `waiting_for_reply`; `drawing_tasks_job.json` ended `done` with `not_answered_tasks: []`. The load covered one floor (2.4 kW).
- `ai.page_inventory.level_key` doesn't group "LGF" with "Lower Ground" or "FIRST FL" with "First Floor" (spellings the 29 Nov `gpt-6-sol` run produced).
- Two runs of main from the same copy write 14 JSON files that differ (geometry entities in a different order, and the fingerprints derived from them), though every room's load is identical.
- `ai_provider.model_for` already supports `ARCHIE_AI_MODEL_<STEP>` for the PASS1, PASS2, SKILLS, DRAWINGS and OUTLINES steps.

## Global Constraints

- Codex command (from the worktree root, prompt on stdin): `env -u OPENROUTER_API_KEY -u ANTHROPIC_API_KEY -u OPENAI_API_KEY -u DEEPSEEK_API_KEY codex exec --ignore-user-config -m gpt-6-sol -s workspace-write -c web_search='"disabled"' --disable browser_use --disable computer_use --disable in_app_browser --disable apps -C <worktree> - < prompt.md`. Codex can't commit or bind localhost; Claude runs git, the smoke gate and anything needing localhost.
- Every task ends with `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=. python3 tools/mandatory_smoke_gate.py` exiting 0.
- Never delete, skip or loosen a test or change an existing expectation. Never touch `output/`. Work on copies.
- Turramurra recalculated on a copy after each task that touches `ai/` or backend calculation code: **14.481 kW, 16 of 22 rooms** (main). Explain any change over 1 %.
- Saved jobs: no room identity (`room-use:<level>:<name>`) of an existing job may change. Level-key changes affect matching only, never stored IDs.

## Review Focus

1. **A plan with no wall-style answer at all** (raster plans, a task not yet answered): pruning must leave the current behaviour unchanged. Test in Task 1.
2. **A shop or office floor with a genuinely large room** (a 300 m² shop): pruning in Task 1 uses a size bound only for houses; shops keep today's behaviour. Test in Task 1.
3. **A house where two floors both really have a "Storage"**: Task 2 must create or use this floor's room, never move or rename the other floor's. Test in Task 2.
4. **A level written "Level 1" on one page and "First Floor" on another**: these stay distinct unless the drawing set itself equates them. Task 3 must not merge "level 1" with "first". Test in Task 3.
5. **A rerun after a task was fixed by hand**: Task 4's "not answered" list must drop the task once a later reply or a person answers it. Test in Task 4.

---

### Task 1 (Claude): Prune wall styles whose enclosed areas are impossible

**Files:** Modify `ai/room_outline.py` (new function next to `complete_wall_styles`) and `backend/autonomous_tasks_service.py` (the completion call around line 1664, plus its cache key); Test `tests/test_wall_style_pruning.py`.

**Interfaces:**
- Produces `room_outline.prune_wall_styles(objects, viewport, mm_per_px, chosen, *, house: bool, max_room_m2: float = 150.0) -> tuple[list[str], list[str]]`, returning (styles kept, styles removed).
- Rule: in a house only, while any enclosed area is larger than `max_room_m2`, try removing each chosen style on its own; keep the single removal that most reduces the floor area in areas over `max_room_m2` without lowering the number of areas between 1 and `max_room_m2` m². Stop when no removal helps.
- Wired as: `complete_wall_styles` result → `prune_wall_styles` → `complete_wall_styles` again (removing a boundary style can expose the need for the real wall style). Pruning is part of the saved completion key (add `"prune": [150.0]` to `version`).

- [ ] Tests:
  - `test_a_long_boundary_style_making_giant_areas_is_pruned` (synthetic: a 40 × 30 m boundary rectangle style plus real 4 × 4 m room walls; chosen = both → the boundary style is removed)
  - `test_real_walls_are_kept`
  - `test_nothing_changes_outside_a_house`
  - `test_no_chosen_styles_means_no_change`
- [ ] Offline check on the saved Mosman runs (scratch copies): for pages 2–4 of runs A, B and C, report the enclosed areas before and after, and against `gpt-6-sol`'s choice. Pass when no area exceeds 150 m² and the room count is within ±2 of `gpt-6-sol`'s.
- [ ] Smoke gate; Turramurra on a copy; commit; open the PR.

### Task 2 (Codex): One misplaced room name no longer rejects a whole floor

**Files:** Modify `backend/reviewer_room_geometry_service.py` (`persist_ai_determined_traces`) and the `P0_room_names` apply path in `backend/autonomous_tasks_service.py` (`_apply_p0_room_names`, line ~3744); Test `tests/test_room_names_levels.py`.

**Interfaces:** When an AI-named area's room resolves to a room on another level, use this page's level: the room identity `room_identity(label, page_level)`, created as the existing new-room path does. Never raise for the whole reply. An area naming a room that can't be placed is skipped and recorded in the task's applied value as `"skipped_areas": [{"number", "room", "reason"}]`.

- [ ] Tests:
  - `test_a_name_from_another_floor_is_used_for_this_floor` (fixture shaped like run C's page 2: offered `["Cellar", "Storage"]`, with "Storage" existing on the First Floor; the reply names 9 areas "Storage" → saved under the Lower Ground level, numbered as the code numbers repeats)
  - `test_the_other_floors_room_is_untouched`
  - `test_an_unplaceable_area_is_skipped_not_the_page`
- [ ] Claude reviews, runs the smoke gate and Turramurra, commits, and opens the PR.

### Task 3 (Codex): Level spellings group as one level

**Files:** Modify `ai/page_inventory.py` (`level_key`); Test `tests/test_level_key.py`.

**Interfaces:** `level_key` also groups "LGF", "L.G.F.", "Lower Ground", "Lower Ground Floor" → `"lower ground"`; "UGF" / "Upper Ground" → `"upper ground"`; "B", "Basement", "BSMT" → `"basement"`; a trailing "FL" / "FLR" / "FLOOR" is dropped ("FIRST FL" → `"first"`); "1st" → `"first"`, "2nd" → `"second"`, "3rd" → `"third"`. "Level 1" stays `"level 1"` (Review Focus 4). Display names and stored room IDs are unchanged.

- [ ] Test `test_level_spellings_from_real_runs_group` with every pair above, plus a negative check that "level 1" ≠ "first". All existing `level_key` tests stay green.
- [ ] Claude reviews, runs the smoke gate and Turramurra, commits, and opens the PR.

### Task 4 (Claude): A refused task left waiting is reported as not answered

**Files:** Modify `backend/autonomous_tasks_service.py` (`_not_answered`) and/or `backend/drawing_tasks_service.py`; Test `tests/test_not_answered_reporting.py`.

**Interfaces:** A current task whose run has `MAX_ATTEMPTS` rejected reply attempts (from the run's `reply_attempts/` files) and is still `waiting_for_reply` when the drawing-tasks job ends counts as not answered, with the last refusal reason, so the Drawings step and the job summary list it. A later accepted reply clears it.

- [ ] Find why run C's three `P0_room_names` tasks (two `rejected` attempts each, saved in `reply_attempts/*.json`) were not in `not_answered_tasks`, and fix that.
- [ ] Tests:
  - `test_two_refusals_left_waiting_are_reported` (fixture: a record `waiting_for_reply` with two rejected attempt files)
  - `test_a_later_accepted_reply_clears_it` (Review Focus 5)
- [ ] Smoke gate; commit; open the PR.

### Task 5 (Codex): The same inputs write the same files

**Files:** Find where the geometry entity order comes from (`ai/geometry_resolution.py` `build_geometry_resolution` / `add_witness` and the code assembling `ai_preliminary_input_set.json`), and sort by a stable key; Test `tests/test_deterministic_outputs.py`.

**Interfaces:** Building the geometry resolution twice from the same inputs gives byte-identical JSON (`json.dumps(..., sort_keys=True)`). The order is by a stable key (page, then candidate ID). Values unchanged.

- [ ] Test `test_geometry_resolution_is_the_same_twice`: build from a small fixture twice in separate processes (`subprocess` with a different `PYTHONHASHSEED`) and compare.
- [ ] Claude reviews, confirms on a Mosman copy that two runs of `resolve` now write identical files, checks Turramurra, commits, and opens the PR.

### Task 6 (Claude): Model routing and the proof

- [ ] With Tasks 1–5 merged locally on a test branch: run the Mosman upload twice with `ARCHIE_AI_MODEL=gpt-6-sol` (`ARCHIE_CODEX_REASONING=low`) plus `ARCHIE_AI_MODEL_PASS1=gpt-6-luna` and `ARCHIE_AI_MODEL_PASS2=gpt-6-luna`. Compare with runs A–C:
  - rooms named per floor
  - outlines over the house size limits (#58)
  - floors with no rooms
  - building-only kW
  - wall time
- [ ] Pass: both runs name rooms on all four floors; their building-only kW differ by under 15 %; no outline over the size limits; any refused task is listed as not answered.
- [ ] Write the recommended setting into `docs/` (the AI provider section) with the measured times.

## Not in this plan (need a decision or are separate)

- Whether the building-model check should stop after a cycle that fixes nothing (product decision, raised 29 Nov).
- Corner matching never reaching its accuracy bar (271 of 271 saved runs): needs its own investigation.
- Remaining non-AI time (drawing review about 54 s, page preparation about 53 s): after consistency.
