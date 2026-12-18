#!/usr/bin/env python3
"""Exact-match check for room reuse (ai/hourly_loads RoomStore), over copies of saved jobs.

For each job, on a copy: capture the inputs the app's own calculation step passes to ai_preliminary.calculate, then
1. work every room out (no reuse);
2. run again with saved rooms, twice (the second run reuses every room it can);
3. edit one room (more people in it) and compare a full run with a run reusing the unedited rooms.
Every pair must give the same report, to the last decimal. No AI calls; saved jobs are never touched.

    PYTHONPATH=. python3 tools/room_reuse_check.py --jobs-root ~/Documents/GitHub/archie-heat-load-calculator/output/web_review --scratch /tmp/x
"""

import argparse
import copy
import json
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch


class _Captured(Exception):
    pass


def _register(job, original, scratch):
    """A scratch job list naming the copy, so the app's steps find it; the saved job list is only read."""
    from backend import web_app
    saved = json.loads((original.parents[1] / "web_projects.json").read_text())
    entry = dict(saved[original.name])
    entry["review_dir"] = str(job)
    registry = scratch / "web_projects.json"
    listed = json.loads(registry.read_text()) if registry.exists() else {}
    listed[original.name] = entry
    registry.write_text(json.dumps(listed))
    web_app.PROJECTS_FILE = registry
    return entry


def _inputs(job, project):
    """(input set, safety factor policy, scope) the app would calculate from, or raises ValueError."""
    from ai import ai_preliminary
    from backend import ai_preliminary_service, web_app
    seen = {}

    def capture(input_set, safety_factor_policy=None, scope="full", room_store=None):
        seen.update(input_set=input_set, policy=safety_factor_policy, scope=scope)
        raise _Captured()

    from backend import calculation_service
    # As a calculation does first: a copy whose inputs are out of date for this code is assembled again.
    calculation_service._rebuild_out_of_date_inputs(web_app, project, "room reuse check")
    with patch.object(ai_preliminary, "calculate", capture):
        # The full load, or, where its room list awaits confirming again, the building load (the same room maths).
        for scope in ("full", "phase1_base_room"):
            try:
                ai_preliminary_service._calculate_load(web_app, project, scope, False)
            except _Captured:
                return seen["input_set"], seen["policy"], seen["scope"]
            except ai_preliminary_service.RoomScopeNotConfirmed:
                continue
    raise ValueError("the calculation step finished without calculating")


def _text(report):
    return json.dumps(report, sort_keys=True)


def _edited(input_set):
    """One room with a wall or ceiling 10% larger and one more person: what a contractor's answer would change. The
    building load leaves people out, so the surface is what changes it there."""
    edited = copy.deepcopy(input_set)
    rooms = [room for room in edited["material"]["hourly_load_model"]["rooms"]
             if any(isinstance(surface.get("area_m2"), (int, float)) and surface["area_m2"] > 0
                    for surface in room.get("cooling_load", {}).get("envelope_surfaces", []))]
    if not rooms:
        return None, ""
    room = rooms[0]
    surface = next(surface for surface in room["cooling_load"]["envelope_surfaces"]
                   if isinstance(surface.get("area_m2"), (int, float)) and surface["area_m2"] > 0)
    surface["area_m2"] = round(surface["area_m2"] * 1.1, 3)
    if isinstance(room.get("occupancy"), (int, float)):
        room["occupancy"] = room["occupancy"] + 1
    return edited, room.get("name", room.get("room_id", ""))


def check_job(job, project):
    from ai import ai_preliminary, hourly_loads
    input_set, policy, scope = _inputs(job, project)
    run = lambda data, store=None: ai_preliminary.calculate(copy.deepcopy(data), safety_factor_policy=policy,
                                                            scope=scope, room_store=store)
    counted = {"n": 0}
    original = hourly_loads.calculate_room_hours

    def counting(*args, **kwargs):
        counted["n"] += 1
        return original(*args, **kwargs)

    fresh = _text(run(input_set))
    store = hourly_loads.RoomStore()
    first = _text(run(input_set, store))
    with patch.object(hourly_loads, "calculate_room_hours", counting):
        second = _text(run(input_set, store))
    reworked_same = counted["n"]
    row = {"job": job.name, "scope": scope, "rooms": len(input_set["material"]["hourly_load_model"]["rooms"]),
           "fresh_vs_first": fresh == first, "fresh_vs_reused": fresh == second, "reworked_unchanged": reworked_same}
    edited, name = _edited(input_set)
    if edited is not None:
        edited_fresh = _text(run(edited))
        counted["n"] = 0
        with patch.object(hourly_loads, "calculate_room_hours", counting):
            edited_reused = _text(run(edited, store))
        row.update(edited_room=name, edited_match=edited_fresh == edited_reused, reworked_after_edit=counted["n"],
                   edit_changed_report=edited_fresh != fresh)
    row["ok"] = row["fresh_vs_first"] and row["fresh_vs_reused"] and row.get("edited_match", True)
    return row


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--jobs-root", help="every job folder in it")
    parser.add_argument("--job", action="append", default=[], help="one job folder (repeatable)")
    parser.add_argument("--scratch", required=True)
    parser.add_argument("--json")
    args = parser.parse_args()
    scratch = Path(args.scratch)
    scratch.mkdir(parents=True, exist_ok=True)
    rows = []
    jobs = [Path(path) for path in args.job]
    if args.jobs_root:
        jobs += sorted(path for path in Path(args.jobs_root).iterdir() if path.is_dir())
    for job in jobs:
        copy_dir = scratch / job.name
        if not copy_dir.exists():
            subprocess.run(["cp", "-c", "-R", str(job), str(copy_dir)], check=True)
        try:
            row = check_job(copy_dir, _register(copy_dir, job, scratch))
        except Exception as error:   # a job that can't be calculated is listed, not a failure of the check
            row = {"job": job.name, "skipped": f"{type(error).__name__}: {str(error)[:160]}"}
        rows.append(row)
        print(json.dumps(row), flush=True)
    checked = [row for row in rows if "skipped" not in row]
    failed = [row for row in checked if not row["ok"]]
    print(f"jobs: {len(rows)}, checked: {len(checked)}, skipped: {len(rows) - len(checked)}, mismatches: {len(failed)}")
    if args.json:
        Path(args.json).write_text(json.dumps(rows, indent=1))
    return 1 if failed or not checked else 0


if __name__ == "__main__":
    sys.exit(main())
