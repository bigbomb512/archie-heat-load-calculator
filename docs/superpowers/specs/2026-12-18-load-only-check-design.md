# Load-only room check (first-run plan, Phases 7 and 8: the free first step)

Approved by the user on 18 Dec 2026 ("Go with that, run"). No paid AI runs.

## Why
Phases 7 and 8 would change how rooms get traced, which is about half of a read's time and cost and the source of
runs that disagree. Neither can be proven without paid runs. This first step measures, for free on saved jobs,
whether the simpler room shapes those phases would produce keep the load where it is.

## What gets built
1. `tools/load_only_check.py JOB_FOLDER [...]` (Phase 7). For each saved job it works on two copies, never on `output/`:
   - **as saved:** rebuilds the model from the saved answers and calculates the full load;
   - **load only:** the same, after replacing each traced room's outline:
     - a room the as-saved load cools becomes a squared box of the same area, turned to match the room's own walls
       (its smallest enclosing rectangle, shrunk about its centre to the traced area);
     - any other room becomes its plain bounding box (what a rough trace would give);
     - windows are placed again on the new walls by the app's own window step.

   It prints, per job: kW as saved, kW load only, the change in kW and %, and every cooled room whose load moves more
   than 15%. **A drop is flagged**: on the contractor's rule, oversizing beats undersizing.
2. `tools/wall_network_check.py JOB_FOLDER [...]` (Phase 8). For each traced floor page it builds one network of walls
   from the room outlines already saved (edges within 200 mm on the same line become one wall), then finds the
   enclosed spaces of that network, and reports how many traced rooms it reproduces (same space, area within 5%), how
   many it merges or splits, and how many walls are shared. It measures; it changes no tracing.

## Approaches
- **Chosen: measure on saved jobs first, change tracing later.** Free, repeatable, and its numbers decide whether the
  paid work is worth doing.
- Change the tracing prompts now and test with a paid run: ruled out while paid runs are on hold.
- Describe rooms from printed dimensions only: many plans print no room sizes, so it can't stand alone.

## Calls I made (correct any)
- **No unit-size verdict.** The app has no list of unit sizes, and adding one would be a calculation constant without a
  source. The tool reports kW and % and flags drops; the unit-step judgment stays with the user and the contractor.
- Cooled rooms are those the as-saved full load included (the saved cooled choices, else the app's default scope).
- Jobs that can't be calculated as saved are listed with the reason and left out of the totals.
- Neither tool touches the app's screens or saved jobs; both are tools in `tools/` with tests.

## Out of scope
Any change to tracing, prompts or the calculation; a paid run (comes later, with the user's OK).
