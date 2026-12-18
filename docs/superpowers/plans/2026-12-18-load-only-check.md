# Load-only room check Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Two free tools that measure, on copies of saved jobs, what simpler room shapes (Phase 7) and a wall network (Phase 8) would do.

**Architecture:** Pure geometry helpers in `tools/` (unit-tested on small shapes), plus a runner that copies a job, rewrites `reviewer_room_geometry.json` on the copy and recalculates in-process, as `tools/compare_job_versions.py` does, with AI calls made to raise.

**Tech Stack:** Python 3.12, shapely 2, unittest.

**Spec:** `docs/superpowers/specs/2026-12-18-load-only-check-design.md`

## Global Constraints
- No paid AI calls: `ai_provider.get` and `ai_provider.recorded` raise in the runner.
- Never write under `output/`: copy each job (`shutil.copytree`, ignore `compare_job_versions.SKIP`) into a temp folder; the runner checks the source's file mtimes are unchanged afterwards and raises if not.
- Cooled-room moves over **15%** are listed; any total **drop** is flagged.
- Wall merge tolerance **200 mm**; a traced room counts as reproduced when a network space overlaps it with area within **5%**.
- Points stay in image px; mm come from the record's `calibration` (same as `job_plan_service`).

## Review Focus
- A job that can't be calculated as saved → listed with its reason, left out of totals, the run continues.
- A room with fewer than 3 points or zero area → kept as saved, counted as "unchanged".
- A multi-part room (`part_count` > 1) → each part boxed separately; the room's area is the sum.
- A page with no calibration → the wall-network check skips the page and says so.
- A crash in one job's worker → the other jobs still report.

---

### Task 1: Box helpers
**Files:** Create `tools/room_boxes.py`; Test `tests/test_room_boxes.py`
**Interfaces:** Produces `squared_box(points: list[list[float]]) -> list[list[float]]` (minimum rotated rectangle scaled about its centroid to the polygon's area; returns input unchanged if < 3 points or zero area) and `rough_box(points) -> list[list[float]]` (axis-aligned bounding box; same guard).
- [ ] Tests: an L-shape (area 3 unit squares) → `squared_box` area 3 ±1e-6, 4 points, its edges parallel to the L's; a 10°-rotated rectangle → `squared_box` returns the same rectangle (Hausdorff < 1e-6); `rough_box` of the L → its 2×2 bbox; a 2-point input → unchanged.
- [ ] Run `python3 -m unittest tests.test_room_boxes` → FAIL (module missing). Implement. Run → OK. Commit.

### Task 2: Load-only runner
**Files:** Create `tools/load_only_check.py`; Test `tests/test_load_only_check.py`
**Interfaces:** Consumes Task 1. Produces `simplify_rooms(records: list[dict], cooled_labels: set[str]) -> tuple[list[dict], dict]` (new records; summary counts `squared`, `rough`, `unchanged`), `compare(as_saved: dict, load_only: dict) -> dict` (`kw_saved`, `kw_load_only`, `change_kw`, `change_pct`, `dropped: bool`, `rooms_moved: [{name, saved_kw, load_only_kw, change_pct}]` for cooled rooms moving > 15%), and `main(argv)` taking job folders (`--output` defaults to the main checkout's `output/`).
- [ ] Tests: `simplify_rooms` boxes cooled labels with `squared_box`, others with `rough_box`, keeps every other field and drops `edges` (window step rebuilds them); `compare` on fixtures {10 kW → 9.5} gives `dropped` True and −5.0%, a room 2 → 2.4 kW listed at +20%, a room 2 → 2.2 not listed; a job whose as-saved result has `error` is reported as skipped.
- [ ] Runner per job, each in a subprocess worker (copy of `compare_job_versions.worker`'s Web stub): as saved = `_assemble`, confirm default scope, `_calculate(scope="full")`; load only = rewrite records with `simplify_rooms` (cooled = rooms in the as-saved peak scenario), `house_windows_service.apply`, `_assemble`, same scope, `_calculate`. Summaries via `compare_job_versions._report_summary`.
- [ ] Run tests → FAIL, implement, → OK. Commit.

### Task 3: Wall-network check
**Files:** Create `tools/wall_network_check.py`; Test `tests/test_wall_network_check.py`
**Interfaces:** Produces `network(rooms: list[dict], mm_per_px: float) -> dict` with `walls` (merged segments), `spaces` (polygons from `shapely.ops.polygonize` of the noded walls), `reproduced`, `merged`, `split`, `missing` counts and `shared_walls`; `main(argv)` reading saved jobs read-only.
- [ ] Tests: two rooms sharing a wall, 50 mm apart → 1 shared wall, 2 spaces, both reproduced; a room whose trace stops 150 mm short of its neighbour → still reproduced (gaps under 200 mm snap); a room drawn inside another → counted as split; a page without calibration → skipped with reason.
- [ ] Run → FAIL, implement (snap endpoints within 200 mm, union lines, polygonize), → OK. Commit.

### Task 4: Run on saved jobs and report
- [ ] Run both tools on every house job in the main checkout's `output/web_review` that has traced rooms and a saved full result; save the output to the scratchpad.
- [ ] Smoke gate once; open the PR with the numbers (no merge).
