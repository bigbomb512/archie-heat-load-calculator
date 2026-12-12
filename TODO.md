# Archie Heat-Load Calculator TODO

This file tracks actionable gaps for the heat-load capability across Archie.
The product end goal is documented in [`docs/PLAN.md`](docs/PLAN.md), and the
full calculation roadmap is in [`docs/cool_heat_load_roadmap.md`](docs/cool_heat_load_roadmap.md).

## ⚠️ TOP PRIORITY: customer evidence before building more (added 2026-12-05)

**Feature freeze until about 31 Jan 2027:** no new features; fix only what an engineer reviewer asks for or what
blocks a pilot job. The business tasks are kept in a private, untracked file (`BUSINESS_TODO.md`, ignored by git).

## How to choose and track work

Prioritize the most consequential supported gap in calculation correctness,
evidence traceability, scope completeness or user workflow. Prefer improvements
that apply across projects. A task on one project or drawing set is a means to
exercise a capability, not the product's completion criterion. Preserve
project-specific evidence and mark gaps unresolved where the documents do not
support a conclusion.

Maintain a varied project evaluation set, including different building uses,
drawing conventions, scales, layouts, document quality and HVAC systems. Record
which capabilities each case exercises, what evidence is permitted, and what
remains unsupported. Drawing 6 is one such case; its results must not be
generalized to untested projects.

Use the read-only portfolio scorecard in evaluations/README.md and
tools/evaluate_portfolio.py to track stage coverage, blockers and change across
permitted project cases. Coverage is not an accuracy or engineering-validation
claim.

## Build queue

Autonomous sessions work this list from the top, one task per `auto/<name>` branch (rules: `CLAUDE.md`). Status
markers: `[ ]` to do, `[x]` done (add the PR link), `[blocked]` (add the error), `[needs engineer]` (add the question;
details go in `DECISIONS.md`). Only put tasks here that can be finished without paid AI calls, a browser, the web,
or new calculation values. Order is priority; a person reorders it.

**Feature freeze until about 31 Jan 2027** (see "TOP PRIORITY" above): don't add new feature tasks here. Only fixes
that an engineer reviewer asks for, or that block a pilot job, belong in this queue.

1. [x] (open PR, not merged: [PR #30](https://github.com/bigbomb512/archie-heat-load-calculator/pull/30)) Results page: show the unit sizes and the design-day chart that `backend/contractor_report.py` already puts in
   the report, using the existing Results styles; add a headless Playwright test for them and for the "Create the
   report" button. (From "The report to send".)
2. [x] (open PRs, not merged: [PR #31](https://github.com/bigbomb512/archie-heat-load-calculator/pull/31); Cancel guard follow-up [PR #33](https://github.com/bigbomb512/archie-heat-load-calculator/pull/33)) Quick-fix screen: add a headless Playwright test of its save flow, and fix what it finds. (From set 17 fixes.)
3. [x] (open PR, not merged: [PR #32](https://github.com/bigbomb512/archie-heat-load-calculator/pull/32)) What-we-need-to-find page: show the wall-legend notes (Dincel, brick cavity, stud) that
   `construction_u_values.plan_wall_legend` already records, labelled "for review, not used in the calculation". The
   U-value question stays [needs engineer]. (From set 17 fixes.)
4. [x] (on main: `84e129d` bedrooms, `1b2a40a` other names; no PR needed) Rooms that print the same name twice on one level (two "Bedroom" labels) become separate rooms (Bedroom (1),
   Bedroom (2)) when each has its own enclosed outline; run the Turramurra calculation check. (From set 17 fixes.)
5. [x] (open PR, not merged: [PR #35](https://github.com/bigbomb512/archie-heat-load-calculator/pull/35)) Fix the tests that fail now and then in full runs
   (`job-preview.spec.mjs:296`, `room-joins.spec.mjs`). Cause: the web server's listen queue of 5 dropped some of a
   page load's ~20 connections on a busy machine; raised to 128, with a regression test.
6. [x] (open PR, not merged: [PR #37](https://github.com/bigbomb512/archie-heat-load-calculator/pull/37); sets 16, 17, 18 scored; 15, 19, 20 have no checked job here) House scoreboard baseline: run `tools/score_house_pdf_only.py` on copies of the saved jobs for sets 15–20
   (cases file under `output/`, never the saved jobs themselves) with today's code, no AI calls. Record a table in
   `docs/` with neutral labels (house15…house20), not addresses: PDF-only kW vs checked kW, whether PDF-only said
   complete, checked floor covered, PDF-only floor outside, rooms missed, glass by facing. Where a set has no checked
   job, say so instead of scoring it. This is the number later tasks must beat.
7. [x] (open PR, not merged: [PR #38](https://github.com/bigbomb512/archie-heat-load-calculator/pull/38)) Building-feature coverage map: for each permitted case (sets 15–20, Butcher Buffet, Global Exchange,
   mini-split), record from its saved job and drawings which building features it has: storeys and split levels,
   basement or lower ground, voids and double-height rooms, raked/skillion/cathedral ceilings, attached garage, granny
   flat or second dwelling, duplex or townhouse, alterations and additions (existing + new), large glazing or
   courtyards, eaves and pergolas, rotated or non-north sheets, scanned vs CAD drawings, several buildings on one site.
   Then list, per feature, which cases cover it and how the scoreboard (task 6) did on them. Output: a table in
   `evaluations/README.md` and a "features we have no permitted case for" list. This decides which new training PDFs
   to ask for. Don't add handling for any one feature in this task.
8. [x] (re-scoped; open PR, not merged: [PR #39](https://github.com/bigbomb512/archie-heat-load-calculator/pull/39): tags printed up the page were never read, so windows on walls running up the sheet were missed; label-only windows are rare, 0–4 per job. **Moves the Turramurra reference 14.48 → 17.20 kW** once its windows are re-placed) Place windows on a wall: windows given a room only by the nearest printed label have no wall or facing, so their
   sun is averaged (17 of set 17's 28 on the old traces). Assign each to the nearest edge of its room's outline when
   the window lies within a set distance of it, and take the facing from that edge and the page's north; keep the
   averaged, labelled fallback when no edge is close. Report how many windows got a facing per set (task 6 copies).
   This changes loads: run the Turramurra check and explain any change over 1%.
9. [x] (open PR, not merged: [PR #40](https://github.com/bigbomb512/archie-heat-load-calculator/pull/40); rooms not counted, windows placed, W/m²; the printed-total-floor-area check isn't done: no reader for it yet) Self-checks, so a PDF-only result never says "complete" when it isn't: mark it incomplete, with the reason, when
   the cooled floor falls well short of a printed total floor area, a cooled room has no outline, a plan level was
   never read, or the load per m² is outside the range of the checked houses (from task 6). The limits must come from
   task 6's table and are recorded in DECISIONS.md. This changes labels only, never a load value.
10. [x] (re-scoped; open PR, not merged: [PR #41](https://github.com/bigbomb512/archie-heat-load-calculator/pull/41): the three editors no longer exist; the one stale path was a weather pick from an earlier address) Stale-value checks for the safety-factor, site-location and design-weather editors (from "Open implementation
    and validation work"): after an input changes, each must show its saved value as out of date, not current. Add a
    test for each.
11. [blocked] (posting PR comments was refused by the session's permission settings; installing the new versions needs a download, which these runs don't do. Findings below) Dependency update PRs: run both checks on the branches of #21 (Playwright 1.65), #13 (cryptography), #15 (pvlib)
    and #16 (shapely), in their own worktrees. Comment the result on each PR. Don't merge. pvlib feeds sun angles: if
    it changes any load, report the Turramurra kW and mark it [needs engineer] rather than accepting it.

Not for autonomous runs: live set 17/19/20 re-runs (paid AI), other brands' unit ranges and capacity tables (need
manufacturer data from the web), wall-legend U-values, safety-factor, sign-policy and radiant-fraction decisions
(engineering judgment), and anything under "Deferred".

### Session summaries

<!-- Autonomous sessions add a dated summary here: done, PRs, blocked, needs a decision. -->

**2026-12-09/10.** Pilot readiness during the freeze. None of these PRs is merged.
- **Found:** the five saved house jobs reading "People, lights and appliances aren't included yet" had never had their
  full load run. On copies, running it made every one Ready for sizing (the sample house 17.69 kW, 13 of 15 rooms).
- [PR #83](https://github.com/bigbomb512/archie-heat-load-calculator/pull/83): a quick-fix save updates the load
  instead of being refused. Answers saved during a rebuild leave the model out of date, and typed ceiling heights are
  now an input.
- [PR #84](https://github.com/bigbomb512/archie-heat-load-calculator/pull/84): `docs/ENGINEER_QUESTIONS.md`, eleven
  [needs engineer] questions for the January meeting.
- [PR #85](https://github.com/bigbomb512/archie-heat-load-calculator/pull/85): clearing a typed ceiling height brings
  back the drawing's height.
- [PR #86](https://github.com/bigbomb512/archie-heat-load-calculator/pull/86): each job report package also holds
  `room_comparison.csv`, a room-by-room sheet with blank columns for an engineer's own figures.
- [PR #87](https://github.com/bigbomb512/archie-heat-load-calculator/pull/87): a building-only load offers "Work out the
  full load". After a full load, rooms in it no longer read "isn't in the total yet".
- [PR #82](https://github.com/bigbomb512/archie-heat-load-calculator/pull/82) updated: the gap count isn't repeated
  in "How this was worked out".
- **Tested together:** #79, #81, #83, #80, #82, #84, #85, #86 and #87 merged in that order. Smoke gate 259, Playwright
  157, Turramurra 14.48 kW. There is one small conflict between #81 and #87 in `summary.js`; how to resolve it is in a
  comment on #87.
- **[answered 12 Dec 2026]:** inside blinds raised the peak; the contractor ignores blinds and curtains, so they're no
  longer counted (DECISIONS.md). Ten more questions are in `docs/ENGINEER_QUESTIONS.md`.
- **Needs a decision:**
  - the Jobs list can say Ready where the job page counts uncounted rooms (options in a comment on #81);
  - parking or closing #27 and #42–#46;
  - a full Codex run on the sample house.
- **Not found:** the cause of the flaky `test_new_job_service` ('interrupted' != 'done'). CI passes on a re-run.

**2026-11-29.** Compact screens, house window and robe work, and a headless practice run. All are open PRs; none
are merged.
- [PR #42](https://github.com/bigbomb512/archie-heat-load-calculator/pull/42) (compact screens and the "Things to check"
  form). The practice run found four problems, all fixed:
  - Save all didn't say the answers were saved when the load couldn't update.
  - A room answered "not cooled" was still asked about as cooled.
  - Separate rooms with numbered names (three ensuites) were offered as one room.
  - The "Also worth a look" lines hid their detail.
- [PR #43](https://github.com/bigbomb512/archie-heat-load-calculator/pull/43) (the window check: glass left off the
  load, by cause) builds on #39.
- [PR #44](https://github.com/bigbomb512/archie-heat-load-calculator/pull/44): windows taller than their room keep the
  glass below the ceiling. Turramurra 17.20 → 17.35 kW (+0.9%).
- [PR #45](https://github.com/bigbomb512/archie-heat-load-calculator/pull/45): offer to join a robe into its bedroom.
  Turramurra 17.35 → 17.54 kW (+1.1%) once both robes are joined.
- [PR #46](https://github.com/bigbomb512/archie-heat-load-calculator/pull/46): place a house's windows before every
  calculation. Found in the practice run: a joined robe's windows never reached the load.
- [PR #47](https://github.com/bigbomb512/archie-heat-load-calculator/pull/47), from main: faster room joins. A
  quadratic plan-matching loop hung house16 for hours; a join now takes 8.6 s, was 21–29 s.
- Stacking and merge order: #39 → #43 → #44 → #45 → #46. #42 and #47 merge independently. #42 and #45 conflict in
  `job_summary_service.get`; the resolution is in a comment on #45.
- Research (not committed): `reports/House heat load inputs.md` and its notes. There was no web access, so every
  outside figure is unverified.
- Needs a decision:
  1. Should robes count as cooled? The research says yes; the checked answers leave them out. #45 asks per job, with
     Join recommended.
  2. Should voids count at full height? #44 counts the glass only to the ceiling.
  3. Duct heat gain in the roof space isn't modelled and has no source yet ([needs engineer]).
  4. A job copied to another folder shows its rooms as "walls not worked out" until it's recalculated. Seen only on
     scratch copies, and not investigated.

**2026-11-28.** Tasks 6–10 done as open PRs (none merged); task 11 blocked. Each PR passed the smoke gate after its
last change, and Playwright where frontend files changed (#40: 106 passed).
- Task 6, [PR #37](https://github.com/bigbomb512/archie-heat-load-calculator/pull/37): PDF-only vs checked 19.6/41.3, 11.2/14.5, 21.5/27.3 kW (−52%, −23%, −22%). All three said
  complete. Glass found is 9–41% of checked. Set 18's north is 95° out. The scoreboard tool now takes a stand-in PDF
  (same SHA-256), records jobs it can't calculate, and doesn't count zero-load rooms as cooled floor. Set 15's
  checked job isn't on this machine.
- Task 7, [PR #38](https://github.com/bigbomb512/archie-heat-load-calculator/pull/38): `tools/building_features.py`, a text-layer coverage map. All six houses are large
  multi-storey CAD sets with a basement. No case is single-storey, split-level, attached, scanned or names a raked
  ceiling. The list of PDFs to ask for is in `evaluations/README.md`.
- Task 8, [PR #39](https://github.com/bigbomb512/archie-heat-load-calculator/pull/39): window tags printed up the page are now read (set 16: 9 of 28 windows were missed).
  **The Turramurra reference becomes 17.20 kW (+18.8%)** once its windows are re-placed: 7 real windows that the
  reference also missed. Update `CLAUDE.md`'s 14.48 kW when it merges.
- Task 9, [PR #40](https://github.com/bigbomb512/archie-heat-load-calculator/pull/40): self-checks keep a result Preliminary and say why (rooms not counted, under 75% of
  scheduled windows placed). For houses, a load outside 39–108 W/m² shows as a warning but doesn't hold the label. The limits are provisional (DECISIONS.md).
- Task 10, [PR #41](https://github.com/bigbomb512/archie-heat-load-calculator/pull/41): the editors are gone. A weather pick made from an earlier address is now labelled out of
  date. Noticed: one Butcher Buffet job (`…1792650630`) has its weather picked as Adelaide (Melrose Park, SA).
- Task 11, blocked. From CI on each branch: #13 (cryptography) and #15 (pvlib) passed the smoke gate on 26 Nov;
  #21 (Playwright 1.65) passed it on 25 Nov, but CI doesn't run Playwright; #16 (shapely) last ran on 14 Oct and
  failed on a missing `pdfplumber`, from before that was a requirement, so it needs a rebase (`@dependabot rebase`).
  Before merging, run the Turramurra check with pvlib 0.16.1 and the Playwright suite with 1.65.1.
- Needs a decision: (1) the self-check limits; (2) the new Turramurra reference figure; (3) the Butcher Buffet weather
  location. The Build queue has no tasks left.

**2026-11-27.** All four queue tasks closed. Each PR was branched from main and passed both checks after its last change
(smoke gate; headless `npx playwright test`). None is merged.
- Task 1, [PR #30](https://github.com/bigbomb512/archie-heat-load-calculator/pull/30): Results shows the report's unit
  sizes (new read-only `/api/unit-sizes`), with tests for them and for "Create the report". The design-day chart was
  already on Results.
- Task 2, [PR #31](https://github.com/bigbomb512/archie-heat-load-calculator/pull/31): headless test of the quick-fix
  save flow. It found and fixed two faults: a failed update after a good save said "Not saved", and empty number boxes
  were sent as 0.
- Task 3, [PR #32](https://github.com/bigbomb512/archie-heat-load-calculator/pull/32): wall-legend notes are shown in
  the Operating loads questions panel, labelled "for review, not used in the calculation".
- Task 4: already done on main (`84e129d`, `1b2a40a`; tests pass). No change made and no PR. The empty local branch
  `auto/duplicate-room-names` is left in place (the rules don't allow deleting branches).
- Blocked: none. No calculation code changed, so the Turramurra check wasn't needed.
- Decided later the same day (DECISIONS.md): (1) wall-legend notes stay for review only, [needs engineer];
  (2) Cancel asks before it discards unsaved fixes: [PR #33](https://github.com/bigbomb512/archie-heat-load-calculator/pull/33),
  stacked on #31; (3) `CLAUDE.md`, `DECISIONS.md` and this Build queue are committed in one docs PR, to merge before the
  next autonomous run. Also: `job-preview.spec.mjs:296` and
  `room-joins.spec.mjs:68` fail now and then in full runs and pass on re-run. They're worth fixing as a queue task.
- Later the same day: fixed as queue task 5, [PR #35](https://github.com/bigbomb512/archie-heat-load-calculator/pull/35).
  A failure trace showed two modules never answered; the server's listen queue (Python's default of 5) dropped
  connections under load. Stressed runs: 15/60 failed before, 0/60 after. The queue has no tasks left.

## Open implementation and validation work

The existing Drawing 6 evidence-fusion and review work is a project-specific
test of the reusable evidence-to-model workflow:

- [x] Align room-use, ceiling-volume, internal-gains and airflow editors with
  the preliminary pipeline's shared room proposal and resolver-specific source
  fingerprints. Old artifacts may show stale once; users refresh them through
  the corresponding editor. Overrides on disappeared ceiling, internal-gains,
  and airflow room/paths remain explicitly stale for review; airflow overrides
  are per path, queued source research survives a re-resolve, and stale source
  inputs block airflow edits. Individual stale airflow rows cannot be edited
  even when artifact fingerprints are current; clearing one removes the value
  without clearing stale status. Stale retained values stay out of calculation
  mappings.
- [ ] Audit truthful staleness checks for safety-factor, site-location and
  site-design-weather editors; those services have separate inputs and remain
  outside the room-input resolver change.

- [x] Extract cited calculation inputs from architect PDF plans, service/RCP
  pages, openings, equipment schedules, notes and sections into a normalized
  evidence register before adding another calculation method.
- [x] Bind image, OCR, table, vector and manual-vision observations to stable
  room/opening identities; keep ambiguous matches as conflicts and 3D as
  cross-check-only evidence.
- [x] Classify building-level, finish/tag, detail-label and body-text level
  evidence separately; only a reviewed page-triage label or agreeing
  title-block/address/page-title building-level evidence may select a floor.
  Version the classifier and mark dependent artifacts stale after the upgrade.
- [x] Use the existing evidence-fusion output in the frontend to review page
  groups, room witnesses, floor identity, geometry status and area evidence.
- [x] Apply reviewed floor → zone → room topology and current calibrated traced
  areas through the calculator draft bridge without overwriting authored
  records. The room registry supplies otherwise missing room candidates;
  engineer acceptance records the trace proof and calibration in provenance.
  Remaining room cooling inputs still require their own evidence and review.
- [ ] Resolve floor identity for single-storey tenancies when drawings provide
  no explicit title-block/page-title building level; do not infer a floor from
  finish codes or create a floor until the contractor/reviewer maps it.
- [ ] Record the case's traceable result and unresolved evidence when available;
  treat it as one project test, not a prerequisite for all other product work.

The temporary calculation harness below is internal development support. It is
not a contractor workflow and does not block the geometry-review product work.

- [x] Add temporary internal calculation sanity tests; do not expose equations
  or QA workflow to contractors. Useful checks may later be retained as
  ordinary regression tests, but this temporary harness is not a product
  feature.
- [x] Add independent numeric regression cases for psychrometrics, moist-air
  enthalpy, specific volume, outside-air load, infiltration, conduction, solar,
  safety factors, and coincident room/zone/floor peaks.
- [ ] Resolve and document the sign policy for negative conduction and negative
  sensible/latent air loads.
- [ ] Confirm safety-factor placement and ensure it is applied exactly once. Legacy and approved project-policy invariants now have calculation-path checks; strict behavior after a preliminary fallback artifact remains unresolved, and annual/project-policy scope still needs owner review.
- [ ] Confirm that outside air and infiltration cannot represent the same air
  path twice. Cooling, hourly heating, and annual room calculations now share
  the room-level checks for duplicate infiltration paths, assessment state,
  dedicated schedules, and ACH volume inputs; room-versus-central-AHU outside-
  air ownership remains open and has not been settled by these checks.
- [ ] Decide whether heating infiltration needs an approval scope separate from
  the cooling-scoped `infiltration_method_gate.json`; current heating behavior
  checks that gate but does not establish that its approval covers heating.
- [ ] Run the supported equations through the private Drawing 6 workflow when
  its inputs are ready, and retain it as a regression case alongside other
  permitted projects.
- [ ] Record the remaining limitations; do not claim CAMEL+ validation.

### Stored heat (radiant time series) — check against the real published numbers

Since 2026-11-13 the AI draft turns heat gains into cooling load by ASHRAE's
Radiant Time Series method (Fundamentals 2009 Ch 18), with every room's radiant
time series and every outside wall's and roof's conduction time series
calculated by Archie's own periodic heat balance (`ai/stored_heat.py`,
`ai/stored_heat_rooms.py`, `config/stored_heat.json`) from AIRAH Technical
Handbook 2007 material properties. ASHRAE's published tables were not
available and the AIRAH handbook has none (searched 2026-11-13: it has U-values,
material properties and check figures, no RTS, CTS, CLTD or CLF). So far the
model is checked against only two published results (`tests/test_stored_heat.py`):
ASHRAE's PRF/RTF generator for two constructions (2015 Baghdad journal paper,
within 0.006 per hour) and one row of ASHRAE 2009 Table 19 (heavyweight, no
carpet, 10% glass, nonsolar; within 2 points per hour). Record in
`docs/PHASE2_AUDIT_2026-11-12.md`.

- [ ] Get ASHRAE Handbook—Fundamentals Ch 18 (2009 or later): compare the model
  with every row of Table 19 (nonsolar RTS) and Table 20 (solar RTS) for light,
  medium and heavy construction, with and without carpet, 10/50/90% glass, using
  Table 21's representative zone; and with Table 16's wall and roof CTS. Check
  our reading of the Table 21 zone (furnishings taken as 25 mm wood over half the
  floor area, one face exposed — the reading that matched the one row we have).
  If any row differs by more than 2 percentage points, find out why before
  changing the model; do not tune it to a single row.
- [ ] Equipment radiant fractions: equipment heat currently reaches the air in
  its own hour (no stored-heat credit) because ASHRAE's equipment splits (2009
  Ch 18 Tables 6–12, incl. hooded cooking appliances) weren't available.
- [ ] Glass behind blinds: taken as reaching the air in its own hour (no stored-
  heat credit, the split table says "varies"); ASHRAE's interior-shading radiant
  fractions (2009 Ch 15) would give a better split. Without them a blinded
  window can show a higher peak-hour load than an unblinded one, though its
  daily gain is lower.
- [ ] Lighting radiant fraction 0.40 is the lower end of ASHRAE's recessed
  fluorescent-with-lens range; check an LED value when the tables are in hand.
- [ ] Constructions not shown on the drawings use the lightest typical
  construction (framed walls, metal roof, plasterboard partitions); a ground
  floor is a 100 mm slab on ground; floor finish by room use (carpet in house
  bedrooms/living and offices). Read constructions from the drawings or
  certificates where they are shown (the construction-word lists in
  `config/stored_heat.json` only use surface labels and answered constructions).
- [ ] Hourly heating, annual energy and the reviewed (gated) dynamic-mass paths do
  not use stored heat; annual energy is unaffected in total (a day's cooling load
  equals its heat gains) but its hourly shape is not.

### The report to send (2026-11-13)

`backend/contractor_report.py` builds the job report with unit sizes, charts, the values used and their sources
(`docs/PHASE2_AUDIT_2026-11-12.md`, "The report to send").

- [ ] Show the unit sizes and the design-day chart on the Results page too, not only in the report; then run the
  browser check (`docs/BROWSER_TEST_LOOP.md`) on the page and the "Create the report" button. The design-day chart
  is on main. Unit sizes and headless tests of both are in open PR #30 (not merged).
- [ ] Unit size steps are one manufacturer's range (Daikin Australia, checked 2026-11-13); let the operator pick a
  brand's range, and recheck the list each year.
- [ ] Unit capacity at the design temperature: the report only says to check it; a manufacturer's capacity table per
  outdoor temperature would let it check the size itself.
- [ ] A hosted server needs Chrome/Chromium (or Playwright) for the laid-out PDF; without one the report falls back to
  the one-page text PDF.

### New training sets: set 17 fixes (2026-11-14, branch set17-continue)

Set 17 (139a Burns Road, a 3-level house) gave 37.5 kW with a driveway and a fence counted as rooms. What was changed
and checked is in `docs/SET17_FIXES_2026-11-14.md`.

- [ ] Re-run set 17 live on Codex with this branch (fresh room questions use the new room list) and score it; then
  sets 19 and 20.
- [needs engineer] Wall legends (Dincel 200, brick cavity, stud on set 17 page 25) are only noted for review, and no
  U-value is set from them. Showing the note in the Operating loads questions panel is in open PR #32 (not merged).
  Decided 2026-11-27: the notes stay for review only until an engineer approves a method. It must settle (a) what
  evidence is enough to match a legend type to each wall and (b) the cited U-value for it. Answers go through the
  existing review and cited-value route (DECISIONS.md).
- [ ] Windows assigned to a room by the nearest printed label have no wall or direction (averaged sun, labelled);
  17 of set 17's 28 windows were still unplaced on the old traces.
- [x] Rooms that print the same name more than once on a level (two "Bedroom" labels) are separate rooms when a wall
  is between them: on main since `84e129d` (Bedroom 1, 2, …) and `1b2a40a` (Ensuite (1), (2), …).
- [ ] The Quick-fix screen's save flow: a headless Playwright test, with the two faults it found fixed, and Cancel asking
  before it discards unsaved fixes, are both in open PR #33 (now against main; #31 was closed unmerged and its commit
  is carried by #33). Tick this once #33 merges.

## Deferred — annual and monthly energy analysis

Annual analysis is intentionally deferred until the prerequisite peak-load and
building/system methods are validated. It must not be presented as complete
merely because an annual sum can be calculated.

- [ ] Add a versioned weather/calendar input set covering all 8,760 hours.
- [ ] Validate hourly dry-bulb, humidity, pressure, solar radiation, and
  daylight/solar-position data for the project location.
- [ ] Complete detailed glazing, solar transmission, orientation, and shading
  calculations.
- [ ] Approve and implement dynamic envelope thermal mass/conduction rather
  than relying only on steady-state `U × A × ΔT`.
- [ ] Complete occupancy, lighting, equipment, ventilation, infiltration, and
  holiday/weekend schedules for the full year.
- [ ] Implement heating, AHU, coil, fan, heat-recovery, plant, and control
  behaviour required for annual energy modelling.
- [ ] Define the hourly energy equations and whether outputs represent room
  load, coil load, plant load, or electrical energy.
- [ ] Add annual integration with explicit time-step and unit handling:
  `E = Σ(Q_h × Δt)`.
- [ ] Add annual regression cases for leap years, missing weather, schedule
  gaps, daylight-saving/calendar handling, and equipment shutdown periods.
- [ ] Compare annual/monthly outputs against an authorised reference case
  before exposing annual results as validated.

## Capability areas to advance

- [ ] Complete and validate automatic room-boundary detection and vision-based
  room proposals. Engineer acceptance of a current traced area is a workflow
  control, not independent evidence of area accuracy; compare real areas against
  a separately recorded source before making accuracy claims.

Select order from current impact, evidence availability, dependencies and
verification readiness; this is a capability map, not a sequence gated on one
project reaching completion.

- Close method-specific validation gaps for supported cooling, heating,
  infiltration, glazing/solar, psychrometrics and safety-factor behavior.
- Complete evidence-backed room and air-path modeling while keeping comfort
  ventilation, process exhaust, make-up air and infiltration distinct.
- Expand validated heating, AHU/air-side and plant/circuit scopes when their
  methods, sources and reference cases are ready.
- Improve the review and reporting workflow so users can resolve missing or
  conflicting evidence without silently accepting assumptions.
- Build a permissioned and diverse project evaluation set; report coverage,
  component deviations and unsupported cases rather than a single aggregate
  accuracy claim.
- Defer annual/monthly analysis until its weather, calendar, building/system
  methods and reference validation are adequate for the intended output.
