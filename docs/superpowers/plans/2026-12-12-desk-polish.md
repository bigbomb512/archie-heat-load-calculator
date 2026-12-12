# Review desk polish: four small fixes

Found in the 12 Dec 2026 screenshots of the merged review desk (#96) and the full sample-house run on main. No
calculation changes. Each fix is test-first and its own commit.

| | Problem | Cause | Fix | Test |
|---|---|---|---|---|
| A | First-floor labels overlap ("4.2 m² · not cooled" runs into the next room) | `plan.js` `labelSize()` fitted only the room name to the room | The area line is fitted too: full, then the area alone, then left off (the room card and All rooms still give it), before the name gives way | `review-desk-render.test.mjs`: "a small room's label, area line included, fits inside the room" |
| B | "12.2 m²" and "1.3 kW" wrap in All rooms | Number cells could wrap when the "how measured" line made the name column wide | `white-space: nowrap` on the area and load cells | `review-desk-fixes.spec.mjs`: "All rooms keeps each area and load on one line at 1440px" |
| C | An out-of-date load reads "0 of 14 cooled rooms counted" | A stale result hides each room's kW (`job_plan_service`: `final_current` is false), so every room counts as uncounted | When the load is out of date: "14 cooled rooms · update the load to count them" (amber; red only with a room blocker), in the Rooms cell and the Saved result fold | `test_review_desk_data.py` `test_rooms_when_out_of_date`; `review-desk-render.test.mjs` "never 0 of them" |
| D | Room card: "House room label retained as house living in the evidenced dwelling context." | Machine-written reasons in `ai/room_use_resolution.py` | Plain sentences for every reason a room card can show; the tested phrase "reduced confidence" is kept | `tests/test_room_use_wording.py` |

Saved jobs: C and the new labels apply at once. D's sentences are written when room uses are worked out, so saved jobs
keep their old sentence until then. Checked on a copy of the 12 Dec OpenRouter run: still current, 16.37 kW.
