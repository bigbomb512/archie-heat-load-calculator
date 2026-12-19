# Job values table — Step 1 plan (19 Dec 2026)

> Executed natively in this session, task by task. Spec: `docs/superpowers/specs/2026-12-19-job-values-table-design.md`.

**Goal:** every job gets a small table of the values a person can change, or that Archie needs help with, and one
function turns a changed table into the calculator's input without going back through the drawing reading. Proven
the same as a full rebuild. Nothing in the app uses it yet (step 2 wires the screens).

## What an edit changes today (measured on Turramurra, Bedroom 2)
- **Cooled:** nothing in the input (read at calculation time). **Name:** display only.
- **People:** the room's `occupancy` and `cooling_load.occupancy_group`, and the same two in `requirements.zones`.
- **Area:** the roof's area (= area); each floor part in proportion to its share (floor over Bedroom 5 / WIR / open);
  the equipment allowance (W/m² × area: 3 × 17.31 = 51.93 W); stored heat (`stored_heat_rooms.room_record`); the
  changed surfaces' ids (hashed from their values), so their solar schedules and the policy's surface list.
  `requirements.zones` area and watts. Walls unchanged. No other room changes.
- **Ceiling height:** every wall's gross area (edge length × height) and net (− windows); stored heat; surface ids;
  the room's airflow schedules; `zone.ceiling_height_mm`.

Where those rules live today: walls and roof from traces `backend/ai_preliminary_service.py` ~1950–2200, floors by
what's below ~4040–4130, equipment `ai/ai_preliminary.py` 1336–1361, stored heat 2003–2010, surface ids
`ai/thermal_surface_resolution.stable_surface_id`.

## The table (`job_values.json`, in the job folder)
Only values a person can change or Archie may need help with: no evidence, no derived numbers.
```
{"schema_version": 1, "job": {"address": V, "building_type": V, "above": V},
 "rooms": [{"room_id", "label", "level",
            "name": V, "area_m2": V, "ceiling_height_mm": V, "use": V, "people": V, "cooled": V,
            "walls": [{"edge": n, "length_m": V, "beyond": V}],
            "windows": [{"edge": n, "area_m2": V, "u_value": V, "shgc": V, "blinds": V, "shade": V}]}]}
V = {"value": x, "from": "drawing"|"ai"|"default"|"contractor", "needs_help": bool, "read": x (when a person changed it)}
```
`needs_help`: Archie has no value (none, or a wall's far side "unresolved"). Changed 19 Dec 2026: a confidence
rule flagged every cooled room's area, height and people on Turramurra; what to ask stays with the to-do list. Optional answers (lighting, hours,
exhaust, constructions, unconditioned temperature) are added to a room only when Archie asked for them or someone
answered (step 3).

## Tasks
1. **`ai/job_values.py`: build the table** — `table_from_input_set(input_set, quick_fixes, setup) -> dict` from the
   model rooms and the materialized ledger (origins → `from`), quick fixes (cooled, name) and job setup.
   Tests (`tests/test_job_values.py`): values and sources for a fixture input set; a typed area is `contractor` with
   Archie's reading in `read`; a missing area `needs_help`; nothing else is in a row (allowed keys pinned).
2. **The job folder keeps it:** assembly writes `job_values.json` next to the input set. A test: written by a rebuild
   of a fixture job; under 50 kB for Turramurra (measured, recorded in the PR).
3. **Shared rules for values made from others:** `ai/room_values.py` holds `roof_and_floor_areas(parts, area)`,
   `wall_gross_area(length_m, height_mm)`, `equipment_allowance(area, profile)`. The existing places call them.
   No output changes: every saved job's input set identical before and after (compare tool below).
4. **`apply_values(input_set, table) -> input_set`:** for each room whose people, area or ceiling height differs
   from the input set, re-derive with the Task 3 rules, `stored_heat_rooms.room_record`, `stable_surface_id`, and
   rename the surfaces' solar schedules and policy ids; mirror into `requirements.zones`. Cooled and name only change
   the table. Tests: each kind on a fixture equals a full rebuild with the same answer.
5. **Prove it on saved jobs:** `tools/room_reuse_check.py --values` gets a mode: per job copy, change Bedroom-like
   room's area, height and people one at a time, both through a full rebuild and through `apply_values`; compare the
   material (time stamps out) and the kW. 0 mismatches on every calculable job. Smoke gate, Turramurra 15.2179 kW,
   PR unmerged.

## Review focus
- A room with a typed area and parts over several spaces (floor split must use the same shares).
- A room whose height comes from the default (2.7 m) vs typed: `from` must say so.
- Rooms joined from parts (Ensuite (1)/(2)): one table row per calculated room.
- Old jobs with no ledger entries for a field: the value is still listed, `needs_help` true.
- A value equal to Archie's reading after an edit: `from` contractor, `read` equal (undo still works).

## Progress (19 Dec 2026)
- Tasks 1–2 done (commit d247121): table built from the calculation's own room list in 0.1 s, written after each
  calculation, 49 kB for Turramurra (22 rooms, 4 walls / 3 windows typical). The job isn't left out of date.
- Found while starting Task 3: the rules that size a room's walls, roof and floors sit inside
  `_prepare_preliminary_proposal` (660 lines, backend/ai_preliminary_service.py 1673–2333) together with notes,
  assessments and house-roof logic; equipment, stored heat and surface ids sit inside `ai_preliminary.assemble`
  (about 1,000 lines). Tasks 3–4 mean splitting a per-room part out of both, so a changed room can be rebuilt alone
  through the same code. Bigger than this plan assumed; needs a decision before going on.
- Decision (19 Dec 2026, user): no per-room split. Measured first: the rule code is under 4 s of an update; the time
  was in steps redoing unchanged work, fixed instead in #120 (first edit 39 s -> 14 s, same kW). Tasks 3-5 are dropped;
  step 1 ships as the table alone (Tasks 1-2), and step 2 wires the screens to it.
- Checked over every saved job copy with an input set (23): built in 0.1 s each, 0.7–48.6 kB, 0–7 values needing help
  (missing only). Walls are one per outline edge and far side (Casa Nova's 460 pieces on 49 edges: 71.6 -> 8.4 kB).
