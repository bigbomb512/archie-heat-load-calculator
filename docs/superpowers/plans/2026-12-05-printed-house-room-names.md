# Printed House Room Names Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A house plan's printed room names reach the existing room-naming steps whichever model read the page, by adding names found in the PDF text layer with a fixed list of house room words.

**Architecture:** A small pure module (`ai/printed_room_names.py`) reads room names from one page's text items. Two existing helpers in `backend/autonomous_tasks_service.py` add what it finds, on dwellings only: `_p0_plan_names` gets the names, and `_p0_label_points` gets their printed positions. A name the pipeline already places on the same text line keeps its current spelling, so today's behaviour only grows and never changes. The result is cached per version of `spatial_ocr.json` with #57's `_memo_by_files`.

**Tech Stack:** Python 3.12, shapely-free (plain text and bbox maths), unittest.

**Spec:** this conversation's findings, recorded in PR #68's comments (2026-12-01 and 2026-12-04): the luna runs' page reading missed GYM, HOME THEATRE and WINE CELLAR on Mosman's lower ground floor, and the text-layer parser (`room_inference._spatial_label_items`) drops GYM, HOME THEATRE, COURTYARD, L'DRY and PTRY and shortens WINE CELLAR to "Cellar". The rest of the one-pass redesign (#67, #68) is shelved; this ports only its name finder.

## Global Constraints

- Branch `fix/printed-house-room-names`, stacked on #57 (`fix/faster-model-check`), which rewrites `_p0_plan_names` and adds `_memo_by_files`.
- Dwellings only (`house_windows_service.is_dwelling(root)`). Shop and restaurant plans keep today's names exactly (`room_inference.HOUSE_ONLY_TERMS` exists because "ENTRY" on a shop plan is an annotation).
- `room_inference.parse_room_label_item` and `_spatial_label_items` are shared with shops: do not change them.
- Done means the smoke gate (`PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=. python3 tools/mandatory_smoke_gate.py`) passes, and the Turramurra recalculation on a copy stays at 14.481 kW (16 of 22 rooms).
- No paid AI calls. Work on job copies only, never in `output/`.

## Review Focus

1. **The same text line read two ways** ("ENS" listed by the AI as "Ens", read here as "Ensuite"): it must stay one label, or the open-plan splitter divides the room between two names. Test in Task 2 (`test_a_name_already_placed_on_the_line_keeps_its_spelling`).
2. **A note that ends in a slash** ("GARAGE /", Turramurra first floor, continued on the next line): this is not a room name. Test in Task 1.
3. **A shop plan:** nothing is added. Test in Task 2.
4. **A page with no text layer:** nothing is added and nothing breaks. Test in Task 2.
5. **A fixture or a note that mentions a room** ("SHOWER", "CHILLED CELLAR STORAGE", "OUTDOOR DINING"): not a name. Test in Task 1.

---

### Task 1: The text-layer house room name finder

**Files:**
- Create: `ai/printed_room_names.py`
- Test: `tests/test_printed_room_names.py`

**Interfaces:**
- Produces: `house_room_labels(spatial_page: dict, scale: float = 1.0) -> list[tuple[str, tuple[float, float]]]`, sorted, with points in page-image pixels (text-layer units × `scale`). Lines in the title block (`room_inference.title_block_test`) are left out. Lines are grouped with `room_inference._text_item_lines`.

Port `HOUSE_ROOM_NAMES`, `NON_ROOM_WORDS`, `_read_line` and the label half of `printed_labels` from `ai/one_pass_outlines.py` on #67 (commit 48d3624), with one change: strip only `" .,:;"` from line ends, **not** `"/"`. Non-room words are used only to read a two-phrase line ("STAIR HOME OFFICE" gives Home Office) and are not returned.

- [ ] **Step 1: Write the failing tests.** Port #67's `PrintedLabelTests`, calling `house_room_labels` and asserting on names only, and add these:
  - `test_room_words_are_found_and_other_text_is_not`: GYM, HOME THEATRE, WINE CELLAR, BEDROOM 5, L'DRY and LIVING 00 give `["Bedroom 5", "Gym", "Home Theatre", "Laundry", "Living", "Wine Cellar"]`. SHOWER, CHILLED CELLAR STORAGE, W 06, DINCEL WALL and OUTDOOR DINING give nothing.
  - `test_letter_spaced_names_are_rejoined`: "W"+"IR" → `WIR`, and "BE"+"D R"+"OOM 2" → `Bedroom 2`. "L I"+"F T" gives no room name.
  - `test_a_line_of_two_phrases_gives_the_room_at_its_place`: "STAIR HOME OFFICE" at x 100–270 → `[("Home Office", (x, 105.0))]` with x > 185.
  - `test_a_note_ending_in_a_slash_is_not_a_name`: "GARAGE /" → `[]`.
  - `test_points_are_scaled`: "STUDY" at (100, 100, 140, 110) with scale 2 → `[("Study", (240.0, 210.0))]`.
- [ ] **Step 2:** Run `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=. python3 -m unittest tests.test_printed_room_names`. Expected: ImportError.
- [ ] **Step 3:** Implement `ai/printed_room_names.py` as above.
- [ ] **Step 4:** Run the same command. Expected: OK.
- [ ] **Step 5:** Commit: "Read a house plan's room names from its text layer with a fixed word list".

### Task 2: Add the found names in the existing naming helpers

**Files:**
- Modify: `backend/autonomous_tasks_service.py`: `_p0_plan_names` and `_p0_label_points`, plus one new helper beside `_spatial_plan_names`
- Test: `tests/test_house_room_text_recovery.py`

**Interfaces:**
- Consumes: `printed_room_names.house_room_labels` (Task 1); `_memo_by_files(name, root, files, compute, *args)` (#57).
- Produces: `_printed_house_labels(root, page_number) -> list[tuple[str, tuple[float, float]]]`. These are Task 1's labels at scale 1.0, cached by `_memo_by_files("printed_house_labels", root, ("spatial_ocr.json",), compute, page_number)`.

Behaviour, on a dwelling only:
- `_p0_label_points` first finds labels as it does today. Then it adds each `_printed_house_labels` label (its point × `image_scale`) that has no already-found label within 2.0 px.
- `_p0_plan_names` adds the names of the `_printed_house_labels` labels that are not already placed. A label counts as already placed when a text line within 2.0 text-layer units of its point matches, by the same compact rule `_p0_label_points` uses (casefold, spaces removed), a name the function already returns. Put that test in one helper shared by both functions: `_new_printed_labels(root, page_number, names) -> list[(name, (x, y))]` at scale 1.0.

- [ ] **Step 1: Write the failing tests** in `HouseRoomTextRecovery`, using fixtures like the existing `test_house_plan_names_add_text_layer_names_only_for_dwelling` (patch `_inferred_rooms_for_plan`, `_reading_room_names`, `_read` and `is_dwelling`):
  - `test_printed_names_reach_a_house_plan`: text items GYM and HOME THEATRE, no names from the AI → `_p0_plan_names` includes `Gym` and `Home Theatre`. With `context={"image_scale": 2.0}`, `_p0_label_points` gives both, at points doubled from the text-layer centres.
  - `test_a_name_already_placed_on_the_line_keeps_its_spelling`: item ENS with the AI's names `{"Ens"}` → `_p0_label_points` is exactly `[("Ens", point)]`, and `_p0_plan_names` has no `Ensuite`.
  - `test_a_shop_plan_gets_no_printed_names`: same GYM items, `is_dwelling` False → neither function adds anything.
  - `test_a_page_without_text_adds_nothing`: no `standalone_text_items` → both return what they return today.
- [ ] **Step 2:** Run `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=. python3 -m unittest tests.test_house_room_text_recovery`. Expected: the new tests fail.
- [ ] **Step 3:** Implement as above.
- [ ] **Step 4:** Run the same command, plus `tests.test_eval_room_tracing`. Expected: OK.
- [ ] **Step 5:** Commit: "House plans: add room names printed in the text layer to the naming steps".

### Task 3: Check on real jobs, then open the PR

**Files:** none in the repo. Scratch scripts and job copies only.

- [ ] **Step 1: Names before and after.** On the four Gate 1 job copies (Turramurra, Mosman sol, luna1, luna2, under `.../ed02649b-…/scratchpad/gate/`), list per main plan page `_p0_plan_names` and `_p0_label_points`, on #57 alone and with this branch. Pass when:
  - no label point present before is lost or renamed;
  - Mosman's lower ground floor has Gym, Home Theatre, Storage and Wine Cellar (or Cellar) in all three Mosman runs;
  - every added name is a real room name printed on that floor. Read each one; anything else is a bug to fix in Task 1's word list before going on.
- [ ] **Step 2:** Smoke gate. Expected: `MANDATORY SMOKE GATE PASSED`.
- [ ] **Step 3:** Turramurra recalculation on a copy (`turra_check.sh <worktree> <port>`). Expected: 14.481 kW, 16 of 22 rooms.
- [ ] **Step 4:** Push and open the PR against `fix/faster-model-check`, with the before/after table from Step 1. Comment on #67 and #68 that the redesign is shelved, and that only the name finder moved here.
