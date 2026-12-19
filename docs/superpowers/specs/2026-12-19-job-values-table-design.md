# The job's table of values — short design (19 Dec 2026)

## Why
CAMEL-style editing: a contractor changes a value and the load updates in seconds, because changing a value is a job
for the calculator alone. Today no AI runs when a value changes, but a change is saved as a correction to the drawing
reading. Every update therefore goes back through the reading side (geometry rebuilt from the drawing's lines,
resolutions re-checked, a 34 MB input set written): about 22 s on Turramurra, of which the load maths is a few seconds.
The user also wants the same plan to always give the same number unless someone changes a value.

## Every value a person can change today, and where it's worked out

| Value | Where it's changed | Saved in | Worked out into the calculator's input | Values made from it, stored ready-made today |
|---|---|---|---|---|
| Room area | Quick fixes, room card, All rooms list, needs list | room_area_overrides.json | geometry rebuild → resolved room areas → assembly | equipment W (W/m² × area, e.g. Bedroom 2 75.93 W = 3 × 25.31), infiltration (airflow resolution), a shop's default people, value-resolution operands |
| Ceiling height | Room card, needs list | room_height_overrides | ceiling-volume resolution → assembly | wall areas (wall length × height − windows), volume → infiltration |
| Use | Quick fixes, room card, Review cards | room_use_resolution.json (override) | internal gains, assembly | people density, lighting and equipment W/m², schedules, setpoint, cooled by default |
| Cooled or not | Quick fixes, Review cards | quick_fixes.json | read by the calculation directly | — (already works as a table value) |
| Name | Quick fixes, room card | quick_fixes.json | display only | — |
| People | Quick fixes, needs list | internal-gains override | internal gains → assembly | a house's household plan (people from bedrooms) |
| Lighting load | Needs list | internal-gains override | internal gains → assembly | — |
| Equipment items | Equipment review | page extraction review | heat sources in assembly | — |
| Opening hours | Needs list | hours_answers.json | schedule library | people, lighting, equipment and outside-air schedules |
| Kitchen exhaust | Needs list | exhaust_answers.json | model | outside air |
| Window glass (U, SHGC) | Quick fixes, needs list | glazing_answers.json | applied when the proposal is prepared | — |
| Inside blinds, awning/eave | Quick fixes | quick_fixes.json (windows) | applied when the proposal is prepared | blind credit, shading |
| Wall/roof construction (U) | Needs list | construction_answers.json | assembly | stored-heat constructions |
| What's beyond a wall, roof | Walls tab | reviewer_room_geometry.json | geometry → surfaces | which walls count, roof surfaces |
| Unconditioned space temp. | Needs list | unconditioned_answers.json | assembly | — |
| Address / site | Job setup, Review cards | job setup, site files | weather pick → design days | design temperatures |
| Building type | Job setup | job setup | room uses, household rules | defaults |
| What's above | Job setup, needs list | job setup | roof surfaces | — |

Not values but reading: tracing or retracing a room, joining rooms, choosing pages. These still go through the
reading side. Wall lengths and window sizes can't be typed anywhere today. The table would make them values too
("room length" corrections).

## The design
- **One table per job**, `job_values.json`, kept as long as the job exists (it is the record the kW came from; a few
  kilobytes). It has:
  - whole-job values: site, building type, what's above, design temperatures
  - one row per room: name, level, cooled, area, ceiling height, use, people, lighting, equipment, hours, exhaust;
    its walls (length, height, facing, construction, beyond) and windows (wall, size, glass, blinds, shading)
- **Each value carries** `value`, `from` (drawing / ai / default / contractor), `read` (Archie's own reading,
  kept when a person changes it, so "undo my change" and the report work), and who and when for a contractor's.
- **Reading fills the table.** Assembly writes it. A later reading updates only values nobody typed. A contractor's
  value for a room or wall that no longer exists is flagged, never dropped.
- **One function makes the calculator's input from the table**: `values_to_model(table, pack)`. It works out every
  value made from others (wall area from length × height, equipment from W/m² × area, infiltration from volume,
  people from the household rules), so those rules live in one place. A full rebuild and a value change both use it,
  so they can't drift apart.
- **A change of value** writes to the table, then `values_to_model` → room maths (unchanged rooms reused, #117) →
  report. No geometry, no resolutions, no input-set rewrite.
- **The Apply changes bar** (#116) batches changes, so several values cost one update.

## Rules
- Same kW to the last digit as today on every saved job, at every step (`tools/room_reuse_check.py` style
  comparison, which exists). No calculation value or method changes.
- No AI in the change path. Paid calls stay off.

## Steps (one PR each, each merged only on your OK)
1. **Assembly writes the table; `values_to_model` rebuilds today's input from it.** Nothing reads it yet. Proven by
   the same model and kW on every saved job. This is most of the work: the values made from others move here.
2. **Room values go through the table:** area, ceiling height, use, people, cooled, name, on every screen that
   changes them. Apply → seconds. Measured on Turramurra.
3. **Window and wall values go through it:** glass, blinds, shading, constructions, beyond, hours, exhaust. Wall
   lengths and window sizes become typeable.
4. **Tidy:** answer files the table replaces are read once into it for old jobs, then no longer written.

## Left to the builder
The exact file layout and naming, how old jobs without a table get one (built by the next reading or update), and
how the report shows corrected values.

## Step 3, typed wall lengths and window sizes (decided 19 Dec 2026)
- A typed wall length changes **only that wall** (user's choice, option 1 of 2): its gross area is scaled by typed over
  drawn length, so its height stays as it was. The room's outline, floor area and other walls stay as drawn. Rescaling
  the page was rejected: one edit would move every room on it, which is a retrace, not a value.
- A typed window size sets that window's width, height and glass area.
- Both are saved in `quick_fixes.json` (`wall_lengths` by trace and wall, `window_sizes` by saved window id) and applied
  as the last pass on the proposal (`quick_fix_service.apply_sizes`), like blinds and awnings. A wall is never left
  smaller than the glass on it. Clearing a field, or typing the drawn value, puts it back as drawn.
- Not covered: house windows placed by room label without a wall (`assigned_without_wall`) have no saved window to
  type against. A join replaces the traces typed lengths are kept by, so they stop applying after a join.

## Step 4, tidy (19 Dec 2026)
The tidy as first written ("answer files read once into the table, then no longer written") assumed the table had
become what the calculation reads (`values_to_model`). Step 1 shipped the table as a record written after each
calculation instead (Tasks 3–5 dropped), so the answer files are still the calculation's inputs and stay. Checked over
the 31 saved jobs: every file in them is still read by the code.

What steps 2–3 left behind, removed: the one-at-a-time save routes for typed areas and ceiling heights
(`/api/room-area-override`, `/api/room-height-override`). Nothing called them, and they changed a room without the
Apply changes bar or a record of who made the change. Kept: `/api/room-use-resolution`, the general room-use API
(read by its own tests and other screens).
