"""Read-only answer card and ranked work list for a job."""

import hashlib
import json
import math
import os
import re
import uuid
from pathlib import Path

from ai.room_use_resolution import is_kitchen_only
from backend import (calculation_service, contractor_report, drawing_tasks_service,
                     house_windows_service, job_plan_service, phase1_supervisor_service, result_status_service, reviewer_room_geometry_service)


STEPS = ("drawings", "rooms", "operating", "results", "details")
SEVERITY = {"blocks": 0, "changes_number": 1, "check": 2}
OUTDOOR = ("balcony", "porch", "deck", "terrace", "alfresco", "verandah", "veranda", "patio",
           "driveway", "carport", "garage", "fence", "pool", "courtyard", "yard", "garden", "void", "roof")
WET = ("ensuite", "bath", "toilet", "wc", "powder", "laundry")
STATE_REASON = {"finding_surfaces": "Its walls and windows weren't worked out from the drawings, so it has no load yet.",
                "finding_area": "Its area is still being found from the drawings.",
                "needs_use": "Its room use needs checking.",
                "left_out": "It was left out of the calculation."}


def _number(value):
    """Accept only finite saved numbers, including a legitimate zero load."""
    try:
        if isinstance(value, bool):
            return None
        number = float(value)
        return number if math.isfinite(number) and number >= 0 else None
    except (TypeError, ValueError):
        return None


def _join(names):
    names = [str(name) for name in names]
    return " and ".join(names) if len(names) < 3 else ", ".join(names[:-1]) + " and " + names[-1]


def _plural(count, one, many):
    return f"{count} {one if count == 1 else many}"


# The review desk's load strip: what the load includes, in five cells (owner-approved redesign, 12 Dec 2026).
_ROOM_BLOCKS = {"room_area", "room_not_counted", "unnamed_floor"}
_NAME_CHECKS = {"split_room", "outline_overlap", "drawing_findings"}


def _coverage(answer, todos, windows, dwelling, typical, weather):
    kinds = [str(row.get("kind") or "") for row in todos]
    state = answer.get("state") or "none"
    found, counted = answer.get("rooms_found"), answer.get("rooms_counted") or 0
    cell = lambda key, label, tone, text: {"key": key, "label": label, "tone": tone, "text": text}
    if not isinstance(found, int) or found <= 0:
        rooms = cell("rooms", "Rooms", "todo", "No cooled rooms yet")
    else:
        blocked = any(kind in _ROOM_BLOCKS for kind in kinds)
        if state == "stale":
            # An out-of-date load hides each room's kW, so a count would read 0 though nothing was lost.
            text = f"{found} cooled room · update the load to count it" if found == 1 else f"{found} cooled rooms · update the load to count them"
            tone = "stop" if blocked else "warn"
        else:
            text = f"{counted} of {found} cooled rooms counted"
            tone = "stop" if blocked else "ok" if counted == found else "warn"
        rooms = cell("rooms", "Rooms", tone, text)
    doubts = sum(kind in _NAME_CHECKS for kind in kinds)
    names = cell("names", "Names", "warn" if doubts else "ok", f"{doubts} to confirm" if doubts else "Checked")
    if not dwelling:
        window = cell("windows", "Windows", "todo", "Not checked for shops")
    elif not windows:
        window = cell("windows", "Windows", "todo", "Not read yet")
    elif windows.get("coverage_status") == "unresolved" or not windows.get("windows_in_schedule"):
        window = cell("windows", "Windows", "stop", "Schedule not read")
    else:
        # A window in a room that isn't cooled is counted by mark, once, as the report counts it: one read on several
        # sheets (or also placed on a cooled room's wall) is one window.
        from ai.house_windows import normalized_mark
        placed_rows = windows.get("placed") or []
        on_walls = {normalized_mark(row.get("mark", "")) for row in placed_rows if isinstance(row, dict)}
        not_cooled = {normalized_mark(row.get("mark", "")) for row in windows.get("in_rooms_not_cooled") or []
                      if isinstance(row, dict)} - on_walls - {""}
        total, placed = windows["windows_in_schedule"], len(placed_rows) + len(not_cooled)
        tone = "stop" if not placed else "ok" if windows.get("coverage_status") == "placed" else "warn"
        window = cell("windows", "Windows", tone, f"{placed} of {total} on walls")
    if "site" in kinds:
        site = cell("site", "Site", "warn", "Confirm the address")
    elif "weather" in kinds:
        site = cell("site", "Site", "warn", "Confirm the weather")
    else:
        site = cell("site", "Site", "ok", f"{weather} design day" if weather else "Set")
    if state == "building_only":
        people = cell("people", "People, equipment", "stop", "Not included yet")
    elif state in {"none", "working"}:
        people = cell("people", "People, equipment", "todo", "Not worked out yet")
    elif typical and dwelling:
        # A house uses typical people and equipment values by design; nothing on the page could close a "not checked"
        # (PR D decision, 18 Dec 2026). Other buildings still check theirs.
        people = cell("people", "People, equipment", "ok", "Typical values")
    elif typical:
        people = cell("people", "People, equipment", "todo", "Typical values, not checked")
    else:
        people = cell("people", "People, equipment", "ok", "Included")
    return [rooms, names, window, site, people]


def _readiness(state, windows, uncounted, dwelling=True):
    if state in {"none", "working"}:
        return False, ""
    if dwelling and windows is None:
        return False, "Windows haven't been read from the drawings yet."
    # Scans before coverage_status (v1) are unresolved only when they placed nothing.
    status = windows.get("coverage_status") if dwelling else None
    if dwelling and (status == "unresolved" or status is None and not windows.get("placed")):
        return False, ("This figure leaves out every window. Glass is usually the largest summer load, "
                       "so the real answer will be much higher.")
    # Windows in the schedule with none on a wall are counted without their direction to the sun (12 Dec 2026).
    if (dwelling and windows.get("windows_in_schedule") and isinstance(windows.get("placed"), list)
            and not windows["placed"]):
        return False, ("No window is on a wall yet, so the sun on the glass isn't counted. "
                       "The real answer could be much higher.")
    if state == "building_only":
        return False, "People, lights and appliances aren't included yet."
    # Out of date first: until the load is updated no room counts, so a count of uncounted rooms says nothing true
    # (owner's decision, 10 Dec 2026; Turramurra had read "22 cooled rooms aren't counted yet").
    if state == "stale":
        return False, "Out of date: rooms changed after it was worked out."
    if uncounted is not None and uncounted > 0:
        return False, f"{_plural(uncounted, 'cooled room isn\'t', 'cooled rooms aren\'t')} counted yet."
    return True, ""


# The job page's count of cooled rooms that aren't counted, saved for the Jobs list, which can't afford to work it out
# for every job. Stamped with the job folder as it was: any change to it (a new calculation, a room marked cooled, a
# typed area, a new trace) makes the count out of date, and the list then doesn't call the load ready.
VERDICT_FILE = "job_summary_verdict.json"
# Written without changing the job: by viewing it (caches), by the Jobs list itself, or as a save in progress.
_NOT_THE_JOB = {VERDICT_FILE, "job_list_load.json"}


def folder_stamp(project):
    """[files, hash of every file's path, change time and size] of the job folder, leaving out what viewing a job writes; None if the folder
    can't be read (then nothing is saved and the list doesn't call the load ready)."""
    try:
        return _stamp(Path(project["review_dir"]))
    except (OSError, ValueError, TypeError):
        return None


def _stamp(folder):
    entries, pending = [], [(str(folder), "")]
    while pending:
        directory, prefix = pending.pop()
        with os.scandir(directory) as listing:
            for entry in listing:
                name = entry.name
                if name.startswith("."):
                    continue
                if entry.is_dir(follow_symlinks=False):
                    pending.append((entry.path, f"{prefix}{name}/"))
                elif name not in _NOT_THE_JOB and not name.endswith((".cache", ".lock")):
                    try:
                        stat = entry.stat()
                    except OSError:
                        continue
                    entries.append(f"{prefix}{name}\0{stat.st_mtime_ns}\0{stat.st_size}")
    # Every file's own version, so any one edit shows, whatever the other files' dates (10 Dec 2026, Codex review).
    return [len(entries), hashlib.sha256("\n".join(sorted(entries)).encode()).hexdigest()]


def save_verdict(project, stamps, uncounted):
    """Save the count against the folder stamp taken before it was worked out, and only if the folder still matches it,
    so a slower, older request never replaces a newer count. Only in a job folder that has files."""
    folder = Path(project["review_dir"])
    if not stamps or not stamps[0] or not folder.is_dir():
        return
    if folder_stamp(project) != stamps:
        return  # the job changed while this count was worked out: a newer request saves the right one
    value = {"version": 1, "stamps": stamps, "uncounted": uncounted}
    try:
        if json.loads((folder / VERDICT_FILE).read_text(encoding="utf-8")) == value:
            return  # the job page polls its summary: write only when the count or the reports changed
    except (OSError, ValueError):
        pass
    stage = folder / f".{VERDICT_FILE}.{uuid.uuid4().hex}.stage"
    try:
        stage.write_text(json.dumps(value), encoding="utf-8")
        os.replace(stage, folder / VERDICT_FILE)
    except OSError:
        stage.unlink(missing_ok=True)


def saved_uncounted(project):
    """The job page's count if the job folder hasn't changed since, else None (the list must then not say ready)."""
    try:
        saved = json.loads((Path(project["review_dir"]) / VERDICT_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError, KeyError):
        return None
    if not isinstance(saved, dict) or saved.get("version") != 1 or saved.get("stamps") != folder_stamp(project) or saved.get("stamps") is None:
        return None
    count = saved.get("uncounted")
    return count if isinstance(count, int) and not isinstance(count, bool) and count >= 0 else None


def _window_state(review_dir):
    def read(name):
        try:
            data = json.loads((Path(review_dir) / name).read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            return None
        return data if isinstance(data, dict) else None

    # The windows scan's own test, so a house is never judged a shop just because room use hasn't been saved yet.
    # If its files can't be read, check the job as a house: a broken file may hold a load back, never call it ready.
    try:
        dwelling = house_windows_service.is_dwelling(review_dir)
    except (OSError, ValueError, TypeError, AttributeError):
        dwelling = True
    return dwelling, read(house_windows_service.RESULT_FILE)


def _plain_count(text):
    """Result-status wording ("1 item(s).") without the (s)."""
    return re.sub(r"\b(\d+) (\w+)\(s\)", r"\1 \2s", re.sub(r"\b1 (\w+)\(s\)", r"1 \1", str(text or "")))


def _words(value, words):
    return any(re.search(r"\b" + re.escape(word) + r"\b", str(value or ""), re.I) for word in words)


def _name(room):
    return str(room.get("display_name") or room.get("name") or "Room")


def _area(room):
    return _number(room.get("area_m2"))


def _area_text(value):
    return f"{value:.1f}"


def _room_data(room):
    use = room.get("use") or {}
    return {"room_id": room.get("room_id"), "name": _name(room), "level": room.get("level") or "",
            "area_m2": _area(room), "use_id": use.get("taxonomy_id"),
            "use_label": use.get("taxonomy_label"), "cooled": _cooled(room)}


def _link(step, label):
    return {"type": "link", "step": step, "label": label}


def _item(ident, kind, severity, title, detail, step, room=None, impact=None, actions=()):
    return {"id": ident, "kind": kind, "severity": severity, "title": title, "detail": detail,
            "step": step, "room": _room_data(room) if room else None, "impact": impact,
            "actions": list(actions)}


def _impact(room, field):
    kw = _number(room.get(field))
    return {"kw": round(kw, 2), "text": f"Adds {kw:.1f} kW to the total now"} if kw is not None else None


def _peak(report):
    return (report or {}).get("included_scope_peak") or {}


def _cooled(room):
    """A cooled room: one included, or one the drawings call a comfort room, unless the person said it isn't cooled
    (full sample-house run, 10 Dec 2026: their "Not a cooled room" answer still left the room counted as cooled)."""
    if room.get("cooled_choice") is False:
        return False
    return bool(room.get("included") or room.get("kind") == "comfort")


def _display_rooms(plan):
    rooms = [row for row in plan.get("rooms", []) if isinstance(row, dict)]
    joined = plan.get("joined_rooms") or []
    member_ids = {room_id for join in joined for room_id in join.get("member_ids", [])}
    shown = [row for row in rooms if row.get("room_id") not in member_ids]
    for join in joined:
        primary = next((row for row in rooms if row.get("room_id") == join.get("member_ids", [None])[0]), {})
        # Done only when every piece is: otherwise the first piece that isn't, so its warning isn't hidden.
        # Pieces marked not cooled are left out of that: they don't stand for the joined room (Codex review, 10 Dec 2026).
        pieces = [row for member in join.get("member_ids", []) for row in rooms
                  if row.get("room_id") == member and row.get("state") != "not_cooled"]
        state = next((row.get("state") for row in pieces if row.get("state") != "done"), "done" if pieces else primary.get("state"))
        shown.append({**primary, "state": state, "room_id": join["id"], "name": join["name"], "display_name": join["name"],
                      "area_m2": join.get("area_m2"), "final_kw": join.get("final_kw"),
                      "phase1_kw": join.get("phase1_kw"), "join_id": join["id"],
                      "included": join.get("cooled"), "kind": "comfort" if join.get("cooled") else "not_cooled",
                      "cooled_choice": None,  # the joined room's own answer above decides, not its first piece's
                      "use": join.get("use") or primary.get("use")})
    return shown


# Why a cooled room isn't in the load yet, in the operator's words, by its state on the job plan (job_plan_service
# _room_state). One list, shown the same on every screen: the summary card, Rooms and Results (2026-11-24: they had
# said "5 rooms", "3 rooms" and "16 rooms" for the same job).
NOT_COUNTED_REASONS = {
    "needs_area": ("needs_area", "needs an area typed in"),
    "finding_area": ("finding_area", "area still being read from the drawings"),
    "needs_use": ("needs_use", "needs its use chosen"),
    "finding_surfaces": ("finding_surfaces", "walls and windows still being worked out"),
    "left_out": ("left_out", "left out of the room selection"),
}
NOT_COUNTED_GROUPS = (("needs_area", "need an area", "needs an area"),
                      ("needs_use", "need their use chosen", "needs its use chosen"),
                      ("finding_area", "have their area still being read", "has its area still being read"),
                      ("finding_surfaces", "have walls still being worked out", "has walls still being worked out"),
                      ("left_out", "were left out of the room selection", "was left out of the room selection"),
                      ("not_in_result", "aren't in the latest calculation", "isn't in the latest calculation"))


def _counted(room, field):
    """In the load: included with a figure; a joined room only once every cooled piece is in, since its figure can
    cover only some of them (Codex review, 10 Dec 2026). One rule for the count and the list of rooms not counted."""
    return (bool(room.get("included")) and _number(room.get(field)) is not None
            and (not room.get("join_id") or room.get("state") == "done"))


def _not_counted(rooms, field):
    """The cooled rooms not in the load, each with why: [{room_id, name, why, reason}] and a one-line breakdown."""
    rows = []
    for room in rooms:
        if not _cooled(room):
            continue
        if _counted(room, field):
            continue
        why, reason = NOT_COUNTED_REASONS.get(room.get("state"), ("not_in_result", "not in the latest calculation; update the load"))
        rows.append({"room_id": str(room.get("room_id") or ""), "name": str(room.get("display_name") or room.get("name") or "A room"),
                     "why": why, "reason": reason})
    parts = []
    for key, many, one in NOT_COUNTED_GROUPS:
        count = sum(row["why"] == key for row in rows)
        if count:
            parts.append(f"{count} {one if count == 1 else many}")
    return rows, ", ".join(parts)


def _answer(plan, calculation, failed):
    status = plan.get("status") or {}
    final, base = _peak(plan.get("final_report")), _peak(plan.get("phase1_report"))
    final_kw = _number(final.get("final_design_total_kw", final.get("design_total_kw")))
    base_kw = _number(base.get("design_total_kw", base.get("final_design_total_kw")))
    busy = calculation.get("status") in {"queued", "running", "stopping"}
    if busy:
        state = "working"
    elif final_kw is not None:
        state = "stale" if status.get("result_stale") else "current"
    elif base_kw is not None:
        state = "building_only"
    else:
        state = "none"
    peak = final if final_kw is not None else base if base_kw is not None else {}
    total = final_kw if final_kw is not None else base_kw
    rooms = _display_rooms(plan)
    field = "final_kw" if final_kw is not None else "phase1_kw"
    counted = sum(_counted(row, field) for row in rooms)
    not_counted, not_counted_text = _not_counted(rooms, field) if state != "none" else ([], "")
    notes = {"none": "Not calculated yet.", "working": "The load is being calculated.",
             "building_only": "People, lights and appliances are not included yet.",
             "current": "The saved calculation is current.",
             "stale": "Out of date: rooms were changed after it was calculated."}
    suggestion = None
    if state in {"current", "stale"} and total is not None:
        try:
            suggestion = f'{contractor_report.ducted(total, dwelling=bool(status.get("dwelling")))["suggested"]} ducted'
        except Exception:
            failed.append("contractor_report")
    return {"state": state, "headline": "Building-only load (before people, lights and appliances)"
            if final_kw is None and base_kw is not None else "Cooling load", "total_kw": total,
            "sensible_kw": _number(peak.get("sensible_kw")), "latent_kw": _number(peak.get("latent_kw")),
            "month": str(peak.get("month") or peak.get("representative_month") or ""),
            "hour": peak.get("display_hour", peak.get("hour")) if type(peak.get("display_hour", peak.get("hour"))) is int else None,
            "suggested_system": suggestion, "rooms_counted": counted,
            "rooms_found": sum(_cooled(row) for row in rooms),
            "rooms_not_counted": not_counted, "not_counted_text": not_counted_text,
            "note": notes[state]}


# Plan abbreviations, so a drawing's label ("BED 2", "MASTER BED") finds the same room traced under its full name
# ("Bedroom 2", "Master Bedroom") (full sample-house run, 10 Dec 2026).
_SAME_WORDS = {"bedroom": "bed", "ensuite": "ens", "bathroom": "bath", "laundry": "ldy"}


def _same_name(first, second):
    def words(name):
        text = re.sub(r"walk[\s-]*in[\s-]*robe", "wir", str(name or "").casefold())
        return [_SAME_WORDS.get(word, word) for word in re.findall(r"[a-z0-9]+", text)]
    return bool(words(first)) and words(first) == words(second)


def _room_items(rooms, field):
    items = []
    missing = [room for room in rooms if room.get("state") == "needs_area"]
    large_robes = [room for room in rooms if _words(room.get("name"), ("robe", "wir", "walk-in"))
                   and (_area(room) or 0) > 10]
    small_beds = [room for room in rooms if (_words(room.get("name"), ("bed", "bedroom"))
                  or (room.get("use") or {}).get("taxonomy_id") == "house_bedroom") and _area(room) is not None
                  and _area(room) < 6]
    for room in rooms:
        rid, name, area = str(room.get("room_id") or room.get("name")), _name(room), _area(room)
        not_counted = None
        kind, state = room.get("kind"), room.get("state")
        cooled = _cooled(room)
        use_id = str((room.get("use") or {}).get("taxonomy_id") or "")
        if state == "needs_area" and cooled:
            match = next((other for other in rooms if other is not room
                          and _same_name(other.get("name"), room.get("name"))
                          and other.get("level") and _area(other) is not None), None)
            detail = "This room needs an area before it can be counted."
            if match:
                detail += f" {match['name']} on the {match['level']} is {_area_text(_area(match))} m²; if this is the same room, mark it not cooled."
            items.append(_item(f"area:{rid}", "room_area", "blocks", f"Type the area of {name}", detail, "rooms", room,
                               actions=({"type": "area", "label": "Save area"},
                                        {"type": "cooled", "value": False, "label": "Not a cooled room"})))
        elif cooled and state not in {"done", "not_cooled"}:
            not_counted = len(items)
            items.append(_item(f"not-counted:{rid}", "room_not_counted", "blocks", f"{name} isn't in the total yet",
                               STATE_REASON.get(state, "Its load has not been calculated yet."), "rooms", room,
                               actions=(_link("rooms", "Check the room"), {"type": "cooled", "value": False, "label": "Not cooled"})))
        if cooled and (use_id in {"outdoor", "garage"} or _words(room.get("name"), OUTDOOR)):
            items.append(_item(f"outdoor:{rid}", "outdoor_cooled", "changes_number",
                               f"{name} is counted as a cooled room", "Check whether this space needs air-conditioning.",
                               "rooms", room, _impact(room, field), ({"type": "cooled", "value": False, "label": "Not cooled"},)))
        reason = ""
        if room in small_beds:
            reason = "A bedroom is usually 9 m² or more; the label may be on a small piece of the room."
            partner = next((other for other in large_robes if other.get("level") == room.get("level")), None)
            if partner:
                reason += f" {_name(partner)} ({_area_text(_area(partner))} m²) on the {partner.get('level') or 'same level'} may be the master bedroom."
        elif room in large_robes:
            reason = "It may be a bedroom."
            partner = next((other for other in small_beds if other.get("level") == room.get("level")), None)
            if partner:
                reason += f" {_name(partner)} ({_area_text(_area(partner))} m²) on the {partner.get('level') or 'same level'} may be part of this room."
        elif _words(room.get("name"), WET) and area is not None and area > 20:
            reason = "This is large for a wet area; check the label and outline."
        elif cooled and area is not None and area < 1.5:
            reason = "This is very small for a cooled room; check the label and outline."
        if reason and not_counted is not None:
            # One row per room: a room left out of the total carries its size doubt and the fixes for it.
            row = items[not_counted]
            row["title"] = f"{name} ({_area_text(area)} m²) isn't in the total yet"
            row["detail"] += " " + reason
            row["actions"] = row["actions"][:1] + [{"type": "rename", "label": "Rename"},
                                                   {"type": "use", "label": "Change use"}] + row["actions"][1:]
        elif reason:
            title = (f"{name} is only {_area_text(area)} m²" if room in small_beds or (cooled and area < 1.5)
                     else f"{name} is {_area_text(area)} m², large for a robe" if room in large_robes
                     else f"{name} is {_area_text(area)} m², large for this room")
            items.append(_item(f"size:{rid}", "room_size", "changes_number" if cooled and _number(room.get(field)) is not None else "check",
                               title, reason, "rooms", room, _impact(room, field) if cooled else None,
                               ({"type": "rename", "label": "Rename"}, {"type": "use", "label": "Change use"},
                                {"type": "cooled", "value": not cooled, "label": "Not cooled" if cooled else "Cool it"})))
        excluded = OUTDOOR + WET + ("store", "storage", "plant", "robe", "wir", "walk-in")
        if kind == "not_cooled" and is_kitchen_only(room.get("name")):
            # A commercial kitchen isn't cooled (user decision 2026-11-22; a house's kitchen is, 2026-11-23); one open
            # to a cooled room is cooled by that room's system anyway, so the exception is named rather than left.
            items.append(_item(f"kitchen-not-cooled:{rid}", "kitchen_not_cooled", "check", f"{name} isn't cooled",
                               "Kitchens aren't air-conditioned: the exhaust hood draws the cooled air straight out. "
                               "If this kitchen is open to a cooled living or dining area with no wall between, cool it: "
                               "that area's system cools it anyway.", "rooms", room,
                               actions=({"type": "cooled", "value": True, "label": "Cool it (open plan)"},)))
        elif kind == "not_cooled" and area is not None and area >= 12 and not (
                _words(room.get("name"), excluded) or _words(use_id.replace("_", " "), excluded)):
            items.append(_item(f"large-not-cooled:{rid}", "large_not_cooled", "check",
                               f"{name} ({_area_text(area)} m²) isn't cooled", "Check it shouldn't be air-conditioned.",
                               "rooms", room, actions=({"type": "cooled", "value": True, "label": "Cool it"},
                                                       {"type": "use", "label": "Change use"})))
    groups = {}
    for room in rooms:
        if room.get("join_id"):
            continue
        match = re.fullmatch(r"(.+?)\s*\((\d+)\)", str(room.get("name") or ""))
        base = match.group(1).strip() if match else str(room.get("name") or "").strip()
        groups.setdefault((str(room.get("level") or "").casefold(), base.casefold()), []).append(room)
    for (_level, _base), group in groups.items():
        if len(group) < 2 or not any(re.search(r"\(\d+\)$", str(row.get("name") or "")) for row in group):
            continue
        base = re.sub(r"\s*\(\d+\)$", "", str(group[0].get("name") or ""))
        area = sum(_area(row) or 0 for row in group)
        items.append(_item(f"split:{_level}:{_base}", "split_room", "check",
                           f"{base} was read as {len(group)} pieces ({_area_text(area)} m² together)",
                           "Check whether they are one room or several.", "rooms", actions=(
                               _link("rooms", "Check on the plan"),)))
    return items


def _outline_overlaps(root):
    """AI outlines left out of the load for lying over other rooms; none when they can't be read (a job still being set
    up, a missing file): the to-do list then simply has no such item, as before the check existed."""
    try:
        rows = reviewer_room_geometry_service.outline_overlaps(root)
    except Exception:
        return []
    return rows if isinstance(rows, list) else []


def _site_items(site_row, weather_row, status):
    """The site address and the weather location, answered on the spot: one card when both are open. Without the
    imported list of weather locations there is nothing to choose from, so the weather stays a link to Job details."""
    locations = list(status.get("weather_locations") or [])
    pick = (weather_row or {}).get("location") or status.get("weather_ai_pick") or ""
    items = []
    if status.get("weather_location"):
        # A location chosen on Review or Job details is the user's answer: not asked again. (Choosing one changes the
        # weather input, so the load already reads as out of date until it is updated.)
        weather_row = None
    if weather_row and not locations:
        items.append(_item("weather", "weather", "check",
                           f"Confirm the weather location ({pick or 'the selected location'}, picked automatically)",
                           "Check that this location suits the site.", "details", actions=(_link("details", "Check the weather"),)))
        weather_row = None
    if not site_row and not weather_row:
        return items
    action = {"type": "site"}
    if site_row and weather_row:
        title, label = "Confirm the site", "Confirm site"
        detail = "Archie found these on the drawings. Change them if they're wrong, then confirm."
    elif site_row:
        title, label = "Confirm the site address", "Confirm the address"
        detail = "Archie found this address on the drawings. Change it if it's wrong, then confirm."
    else:
        title, label = "Confirm the weather location", "Confirm the weather"
        detail = f"Archie picked {pick} as the nearest listed weather location. Change it if it doesn't suit the site."
    action["label"] = label
    # Saving the address or the location changes the weather input's note (weather_pick_service.effective), so the
    # load goes out of date: the confirm updates it straight away, in the phase the out-of-date item would use.
    action["phase"] = "full" if status.get("phase2_complete") or status.get("results_ready") else "phase1_base_room"
    if site_row:
        action["address"] = status.get("address") or status.get("found_site") or ""
    if weather_row:
        action["weather"] = pick
        action["weather_locations"] = locations
    items.append(_item("site", "site", "check", title, detail, "details", actions=(action,)))
    return items


def _other_items(drawing, supervisor, result, rooms, status, overlaps=()):
    items = []
    room_by_label = {str(row.get("name") or "").casefold(): row for row in rooms}
    for conflict in overlaps:
        label = str(conflict.get("room_label") or "a room")
        items.append(_item(f"outline-overlap:{conflict.get('trace_id')}", "outline_overlap", "check",
                           f"Check the outline of {label}", str(conflict.get("message") or ""), "rooms",
                           room_by_label.get(label.casefold()), actions=(_link("rooms", "Check the outline"),)))
    unresolved = drawing.get("unresolved") or []
    # A plan whose room names couldn't be read leaves that whole floor's rooms out of the load (Mosman run C,
    # 2026-11-30: three of four floors, 2.4 kW, reported only as "Couldn't trace the outline of Finding the room names").
    unnamed_pages = sorted({int(match.group(1)) for row in unresolved if row.get("task") == "P0_room_names"
                            for match in [re.fullmatch(r"page-(\d+)", str(row.get("target") or ""))] if match})
    if unnamed_pages:
        action = (drawing.get("recovery") or {}).get("action") or "resume"
        pages = _join([str(page) for page in unnamed_pages])
        items.append(_item("unnamed-floors", "unnamed_floor", "blocks",
                           f"The rooms on plan page{'s' if len(unnamed_pages) > 1 else ''} {pages} weren't named",
                           "The AI's room names for " + ("these plans" if len(unnamed_pages) > 1 else "this plan")
                           + " didn't pass the drawing checks, so the load leaves out every room on "
                           + ("them" if len(unnamed_pages) > 1 else "it") + ". Try again, or name the rooms on the Rooms step.",
                           "drawings",
                           actions=({"type": "retry", "endpoint": "/api/drawing-tasks", "body": {"action": action}, "label": "Try again"},)))
    unresolved = [row for row in unresolved if row.get("task") != "P0_room_names"]
    if unresolved:
        names = []
        for row in unresolved:
            target = str(row.get("target") or "")
            match = re.search(r"room[-_]([a-z0-9-]+?)(?:[-_]page[-_]\d+)?$", target, re.I)
            name = match.group(1).replace("-", " ").title() if match else str(row.get("label") or "room")
            if name not in names:
                names.append(name)
        title = "Couldn't trace the outline of " + _join(names)
        action = (drawing.get("recovery") or {}).get("action") or "resume"
        items.append(_item("drawing-task", "drawing_task", "check", title,
                           "They use the area found from the drawings' dimensions instead.", "drawings",
                           actions=({"type": "retry", "endpoint": "/api/drawing-tasks", "body": {"action": action}, "label": "Try again"},)))
    gaps = supervisor.get("exceptions") or supervisor.get("gaps") or []
    room_by_name = {str(row.get("name") or "").casefold(): row for row in rooms}
    roof = []
    fix = bool(supervisor.get("recovery_project_id") or (supervisor.get("recovery") or {}).get("action"))
    for gap in gaps:
        kind, name = str(gap.get("kind") or ""), str(gap.get("room") or "")
        if kind == "roof":
            if name and name not in roof:
                roof.append(name)
        elif kind == "room_area" and not any(row.get("state") == "needs_area" and str(row.get("name")).casefold() == name.casefold() for row in rooms):
            items.append(_item(f"gap-area:{name.casefold()}", "model_gap", "check", f"Check {name or 'the room'}'s area",
                               str(gap.get("message") or "Check the area on the drawings."), "rooms",
                               room_by_name.get(name.casefold()), actions=(_link("fix" if fix else "rooms", "Check the area"),)))
    if roof:
        items.append(_item("gap-roof", "model_gap", "check", "Check what is above " + _join(roof),
                           "The roof plan couldn't be lined up with these floors, so they are taken as under the storey above.",
                           "rooms", actions=(_link("fix" if fix else "rooms", "Check the roof"),)))
    findings = 0
    site_row = weather_row = None
    for row in result.get("items") or []:
        kind, topic = row.get("kind"), str(row.get("topic") or "")
        if kind == "to_find" and "PDF review" in topic:
            match = re.search(r"\d+", str(row.get("text") or ""))
            findings += int(match.group()) if match else 1
        elif "Equipment" in topic and kind in {"to_find", "placeholder"}:
            title = ("Equipment has no room" if "no room" in topic.casefold()
                     else "Equipment needs a heat value" if "no value" in topic.casefold()
                     else "Check the equipment values" if kind == "placeholder"
                     else "Check the equipment")
            items.append(_item(f"equipment:{topic.casefold()}", "equipment", "changes_number" if kind == "to_find" else "check",
                               title, _plain_count(row.get("text") or "Equipment details need checking."), "operating",
                               actions=(_link("operating", "See the equipment"),)))
        elif kind == "not_set" and "site" in topic.casefold():
            site_row = row
        elif kind == "assumed" and "weather" in topic.casefold():
            weather_row = row
    items.extend(_site_items(site_row, weather_row, status))
    if findings:
        # Only findings that would set people, lights, equipment or room areas reach here (result_status_service); the rest stay
        # in the Read page's detail.
        one = findings == 1
        items.append(_item("drawing-findings", "drawing_findings", "check",
                           f"{findings} {'finding' if one else 'findings'} from the drawings could change the load",
                           f"{'It' if one else 'They'} would set people, lights, equipment or room areas. Accept or reject "
                           f"{'it' if one else 'them'} under “What the AI is doing” on the Read page.",
                           "drawings", actions=(_link("drawings", "See the finding" if one else "See the findings"),)))
    return items


def _first_read_failed(web, project):
    """True when the run that reads a new upload's PDF has stopped (failed or interrupted). Read-only: no folder is made."""
    try:
        from backend import new_job_service
        folder = Path(web.WEB_REVIEW) / str(project["id"])
        if not folder.is_dir():
            return False
        job = new_job_service._JOB.status({**project, "review_dir": str(folder)})
        return job.get("status") in {"failed", "interrupted"}
    except Exception:
        return False


def get(web, project):
    """Gather each source independently; one failed source does not hide the rest."""
    failed = []
    stamps = folder_stamp(project) if project.get("review_dir") else None
    # Asked before the figures are read and again after: a view saved while this request runs leaves them the old ones
    # (fix wave C, Turramurra copy: the old 14.48 kW came back with view_updating false), and a report written while it
    # runs leaves the old view read as well (Codex, fix wave C re-review). Either answer saying so marks them updating.
    updating = bool(project.get("review_dir")) and calculation_service.view_updating(project)

    def gather(name, call):
        try:
            return call() or {}
        except Exception:
            failed.append(name)
            return {}

    plan = gather("job_plan_service", lambda: job_plan_service.get(web, project))
    if project.get("review_dir"):
        result = gather("result_status_service", lambda: result_status_service.gather(web, project))
        drawing = gather("drawing_tasks_service", lambda: drawing_tasks_service.status(web, project))
        supervisor = gather("phase1_supervisor_service", lambda: phase1_supervisor_service.status(web, project))
        calculation = gather("calculation_service", lambda: calculation_service._JOB.status(project))
        overlaps = _outline_overlaps(project["review_dir"])
        updating = updating or calculation_service.view_updating(project)
    else:
        result = drawing = supervisor = calculation = {}
        overlaps = []
    answer = _answer(plan, calculation, failed)
    from backend import result_label_service
    result_label = gather("result_label_service", lambda: result_label_service.label(project, status=plan.get("status") or {})) if project.get("review_dir") else {}
    rooms = _display_rooms(plan)
    field = "final_kw" if _number(_peak(plan.get("final_report")).get("final_design_total_kw",
                     _peak(plan.get("final_report")).get("design_total_kw"))) is not None else "phase1_kw"
    todos = _room_items(rooms, field) + _other_items(drawing, supervisor, result, rooms, plan.get("status") or {},
                                                      overlaps if isinstance(overlaps, list) else [])
    if answer["state"] == "stale":
        # The full load whenever the job already has a final result, even before Phase 2 is marked complete (Mosman,
        # 2026-11-29): updating only the building load left the final total on screen out of date.
        plan_status = plan.get("status") or {}
        phase = "full" if plan_status.get("phase2_complete") or plan_status.get("results_ready") else "phase1_base_room"
        todos.append(_item("stale", "update_load", "blocks", "The load is out of date",
                           "Rooms were changed after this load was calculated.", "results",
                           actions=({"type": "recalculate", "phase": phase, "label": "Update the load"},)))
    elif answer["state"] == "building_only" and calculation_service.full_load_possible(project):
        # Only the building load exists (walls, roof, glass, air): the full load adds each room's people, lights and
        # appliances. Without this the summary offered no way on (9 Dec 2026: five saved jobs stopped here). Only when the
        # full run's own room rule finds a room: otherwise it refuses ("No room has an area yet").
        todos.append(_item("full_load", "update_load", "blocks", "People, lights and appliances aren't included yet",
                           "The building load is worked out. The full load adds the people, lights and appliances in "
                           "each room.", "results",
                           actions=({"type": "recalculate", "phase": "full", "label": "Work out the full load"},)))
    unique = {row["id"]: row for row in todos}
    todos = sorted(unique.values(), key=lambda row: (SEVERITY[row["severity"]],
                   0 if row["kind"] == "update_load" else 1,
                   -(row["impact"]["kw"] if row["impact"] else -1),
                   -(row["room"]["area_m2"] if row["room"] and row["room"]["area_m2"] is not None else -1),
                   row["title"].casefold()))
    counts = {"total": len(todos), **{key: sum(row["severity"] == key for row in todos) for key in SEVERITY},
              "by_step": {step: sum(row["step"] == step for row in todos) for step in STEPS}}
    cooled = sum(_cooled(row) for row in rooms)
    unchecked = counts["check"]
    uncounted = max(0, cooled - answer["rooms_counted"])
    dwelling, windows = _window_state(project["review_dir"]) if project.get("review_dir") else (False, None)
    reading = not project.get("review_dir")
    read_failed = reading and _first_read_failed(web, project)
    if reading:
        # A new upload whose PDF isn't read yet has no packet: a normal state, not an error.
        answer["note"] = "Reading the PDF stopped." if read_failed else "Archie is still reading the drawings."
    answer["ready_for_sizing"], answer["not_ready_reason"] = _readiness(answer["state"], windows, uncounted, dwelling)
    if stamps and not failed and answer["state"] not in {"none", "working"}:
        save_verdict(project, stamps, uncounted)
    if answer["total_kw"] is None:
        level, text = "none", "No load has been calculated yet."
    elif answer["state"] == "stale":
        level, text = "partial", "Out of date: update the load to count the rooms."
    elif counts["blocks"] or counts["changes_number"] or uncounted:
        # The to-do button carries the count of things to check; this line says what the number covers.
        level = "partial"
        text = (f"Partial: {_plural(uncounted, 'cooled room isn\'t', 'cooled rooms aren\'t')} counted yet"
                + (f" ({answer['not_counted_text']})." if uncounted and answer.get("not_counted_text") else ".")
                if uncounted else "Partial: some inputs could still change the number.")
    else:
        level = "complete"
        text = f"Complete: all {_plural(answer['rooms_counted'], 'cooled room', 'cooled rooms')} counted."
    typical = any(row.get("kind") == "typical" for row in result.get("items") or [])
    if typical:
        text += " Uses typical values for people, lights and equipment."
    shown = plan.get("status") or {}
    weather = str(shown.get("weather_location") or shown.get("weather_ai_pick") or "")
    coverage = _coverage(answer, todos, windows, dwelling, typical, weather)
    return {"project_id": str(project.get("id") or ""), "answer": answer,
            "result_label": result_label,
            "completeness": {"level": level, "text": text}, "todos": todos, "counts": counts, "coverage": coverage,
            "uses": plan.get("room_use_options") or {}, "sources_failed": failed,
            "reading": reading, "read_failed": read_failed,
            # The calculation's own view is still being written: the numbers above may be the old ones.
            "view_updating": updating}
