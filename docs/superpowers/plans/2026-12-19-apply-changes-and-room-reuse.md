# Apply changes and room reuse: design and plan

> Approved by the user on 19 Dec 2026 ("Yes go ahead"). Executed natively in this session.

**Goal:** a contractor answering question cards doesn't wait on the server after each answer; one Apply changes sends
them all and updates the load once. That update reworks only the rooms whose inputs changed.

## Why
The user: "we don't want the contractors to be waiting for a really long time if they just fix up a few variables",
and "we don't want them to send a billion calls to our server in 3 seconds". Each room-card answer is sent on its
own today, and a site answer reruns the whole load each time. A recalculation reworks every room on every design day
(Turramurra: 16 rooms × 13 days, about 12 s warm, 20 s in a fresh process; jobs run in a fresh process).

## Approaches
- **Reuse saved room results (chosen).** Each room's 24-hour result on each design day is saved in the job folder
  under a fingerprint of everything that room's maths reads. The next run reuses it when the fingerprint matches.
  Neighbours an edit touches get new inputs when the model is rebuilt, so their fingerprints change too; no list of
  "affected rooms" has to be guessed.
- Work out which rooms an edit touches from the edit itself: fragile, since an outline change moves a neighbour's
  walls and sun.
- Keep results in memory only: lost, since each calculation runs in its own process.

## Rules
- Exact match: a run with reused rooms must give the same report as a run without, to the last decimal. Checked by
  tests and by `tools/room_reuse_check.py` over every saved job (fresh run, reused run, and an edited room).
- The fingerprint covers the room, its zone, the design day, the requirements, the schedule library, every gate and
  policy passed in, and the text of the calculation code (`ai/*.py`) and `config/`: an app update reworks every room.
- Never reused: a room with transfer air from another room, and every room when any room has dynamic room-to-room
  coupling (those rooms are worked out together, in order).
- Totals, shared occupants, safety factor and fan heat are always worked out fresh.
- The saved results hold only the last run's rooms, so the file doesn't grow.
- No calculation value or method changes.

## Apply changes (Review page question cards)
- An answer on a card is kept in the browser tab; the card shows "Changed, not applied yet".
- A bar shows "N changes not applied · Apply changes · Undo all" while any are kept.
- Apply sends the room answers in one `/api/quick-fix` request (checked before any is saved), then any site answer
  (`/api/job-setup`), then updates the load once.
- Leaving or closing the page with kept answers asks first. Kept answers live in that tab only.
- The fixes page keeps its own Save button.

## Tasks
1. Room reuse in `ai/hourly_loads.py` (`room_store` argument down to `calculate_scenario`), `ai/ai_preliminary.calculate`
   passes it on; `backend/ai_preliminary_service._calculate_load` loads and saves `room_hours_store.json`. Tests in
   `tests/test_room_reuse.py`.
2. `tools/room_reuse_check.py`: the exact-match check over copies of every saved job.
3. Apply changes bar in `frontend/js/job/summary.js` and `desk.js`, with a Playwright test.
4. Smoke gate, Playwright, Turramurra recalculation on a copy, PR. Not merged.
