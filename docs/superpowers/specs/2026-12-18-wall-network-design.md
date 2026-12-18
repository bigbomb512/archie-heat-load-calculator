# Wall-network tracing, approach A (first-run plan, Phase 8)

The user chose approach A on 18 Dec 2026 ("Do A"). No paid AI runs for now.

## Why
Tracing takes about a third of a read. On the demo job that was 26 corner-pick calls, about 90 s of 4 min 50 s, and it's the main reason runs disagree. Approach A builds each floor's rooms from the PDF's own wall lines on this computer. The AI keeps the two jobs only it can do: choosing which line styles are walls, and reading room names.

## What exists today
This is the starting point, not a rebuild. Tracing already works this way for part of each plan (`backend/autonomous_tasks_service._p0_walls_areas`, `ai/room_outline.py`):
- The AI picks the wall line styles (`P0_wall_styles`). `wall_geometry` turns them into walls. When the chosen styles enclose too few rooms, walls found as two parallel faces are added.
- `enclosed_rooms` closes door gaps and returns the enclosed spaces.
- On a house, a printed name in open floor gets the floor around it (`unenclosed_named_floor`), and open-plan living is split at its printed names (`_split_open_plan_areas`).
- The AI names the spaces (`P0_room_names`).
- Any room left without a space gets an AI sketch (`P0_room_outlines`), refined by corner picks (`P0_outline_corners`): one call per room.

On the demo job, 10 of 25 rooms came from enclosed walls and 15 needed sketches and corner picks. Approach A makes the local step close off as many of those 15 as it safely can, so corner picks become a rare fallback.

## Goals
1. **More rooms from the walls.** On each saved job, the share of traced rooms whose outline comes from the local wall step goes up, and no room's outline gets worse.
2. **Fewer AI calls per read,** counted on the saved jobs as the sketch and corner-pick calls a replay would still need.
3. **Same load.** On the 8 saved drawing sets, the load with the local outlines stays the same or goes up, never down (oversizing beats undersizing). It's checked with the copy-and-recalculate approach of `tools/load_only_check.py`.

## Non-goals and anti-goals
- **Not a new tracing pipeline.** The existing local step is extended, and the AI steps stay as the fallback.
- **No change for scanned plans,** or for pages where no wall style was found. They keep today's tracing.
- **Anti-goal: a room that comes out wrong without anyone being told.** A local outline that disagrees with the room's printed area, or overlaps a neighbour, falls back to today's AI tracing.
- **Not switched on by this work.** The new behaviour sits behind a setting that stays off until a paid run on a fresh read confirms it, which needs the user's OK.

## How it's built
1. **Measure first (free).** `tools/local_trace_check.py` runs today's local wall step for each saved job and traced plan page, using the saved PDF objects, wall styles and label points. Per named room it reports:
   - whether the local step gave it a space;
   - how close that space is to the room's accepted outline (overlap and area);
   - if there's no space, the reason: no wall style on the page; the name isn't inside any space; the space is shared with another name; or the space is too big or too small for the name.
2. **Fix the biggest reasons locally,** one at a time. Each fix is test-first on a small drawn example, then checked on the 8 saved drawing sets with step 1's tool, with no AI. Step 1's counts decide which reasons get fixed.
3. **Use local outlines instead of corner picks,** behind a setting that's off by default. A named room takes its local outline, with no sketch or corner-pick call, when the space:
   - holds only that room's name;
   - is a plausible size for the name (`room_outline.minimum_room_area`);
   - agrees with any printed area for the room.
4. **Same-load check (free).** Apply the local outlines to copies of the 8 saved jobs and recalculate, as `tools/load_only_check.py` does.

## Approaches considered
- **A (chosen): walls from the PDF, the AI names rooms,** with today's tracing as the fallback.
- **B: keep AI tracing and join the rooms afterwards.** More consistent, but no time saved.
- **C: A plus an AI check of each floor's network.** Safer on open plans, but more calls.

## Calls I made (correct any)
- **"One network per floor" means today's per-page enclosure, extended,** not a separate structure.
- **The comparison target is each room's accepted outline in the saved job.** It's the best available without an engineer's drawing. A local outline agrees with it at 90% overlap and area within 5%.
- **The order of fixes in step 2 follows step 1's counts.** This design doesn't decide them in advance.

## Out of scope
- Turning the setting on (needs a paid run).
- Dragging a wall so both rooms update (a separate editor change).
- Scanned plans.
