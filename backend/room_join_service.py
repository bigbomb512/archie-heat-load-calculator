"""Reversible display grouping for drawing pieces that remain separate thermal zones."""

import hashlib
import json
import math
import os
from pathlib import Path
import time

from ai.room_use_resolution import base_label
from backend import job_files, productization, quick_fix_service

FILE = "room_joins.json"
# The files a join writes, put back if it fails part-way. Every writer of the first two holds the job lock the join holds
# (calculation_service.save_when_idle: quick-fix saves, joins, splits), so they are put back whole. The use and people
# files are also written without that lock (the room-use page, answers, background resolves), so only the join's own
# rooms in them are put back, each to its record from before the join, onto the file as it is now; every other room
# keeps what was saved meanwhile (fix wave C, Codex review).
LOCKED_FILES = ("quick_fixes.json", FILE)
SHARED_FILES = ("room_use_resolution.json", "internal_gains_resolution.json")
JOIN_FILES = LOCKED_FILES + SHARED_FILES


def read(root):
    try:
        data = json.loads((Path(root) / FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return data.get("joins", []) if isinstance(data, dict) and isinstance(data.get("joins"), list) else []


def _write(root, joins):
    path = Path(root) / FILE
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    temporary.write_text(json.dumps({"version": 1, "joins": joins}, indent=2) + "\n", encoding="utf-8")
    os.replace(temporary, path)


def _artifact(root, name):
    try:
        return json.loads((Path(root) / name).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _record(root, name, room_id):
    return next((row for row in _artifact(root, name).get("records", [])
                 if isinstance(row, dict) and row.get("room_id") == room_id), {})


def _number(value):
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise ValueError("People must be a finite non-negative number.") from None
    if isinstance(value, bool) or not math.isfinite(number) or number < 0 or number > 5000:
        raise ValueError("People must be between 0 and 5000.")
    return round(number)


def _apply_internal(web, project, room_id, field, value, reviewer, note):
    from backend import internal_gains_resolution_service
    data = {"action": "apply_override", "room_id": room_id, "field": field, "value": value,
            "reviewer": reviewer, "note": note}
    try:
        internal_gains_resolution_service.post(web, project, data)
    except ValueError as error:
        if "stale" not in str(error).lower():
            raise
        internal_gains_resolution_service.post(web, project, {"action": "resolve"})
        internal_gains_resolution_service.post(web, project, data)
    if field == "equipment":
        internal_gains_resolution_service.post(web, project, {"action": "resolve"})


def _clear_internal(web, project, room_id, field):
    from backend import internal_gains_resolution_service
    data = {"action": "clear_override", "room_id": room_id, "field": field}
    try:
        internal_gains_resolution_service.post(web, project, data)
    except ValueError as error:
        if "stale" not in str(error).lower():
            raise
        internal_gains_resolution_service.post(web, project, {"action": "resolve"})
        internal_gains_resolution_service.post(web, project, data)
    internal_gains_resolution_service.post(web, project, {"action": "resolve"})


def _restore_use(web, project, room_id, previous):
    from backend import room_use_resolution_service
    data = {"action": "apply_override", "room_id": room_id, "taxonomy_id": previous["taxonomy_id"],
            "reviewer": previous["reviewer"], "note": previous.get("note", "")} if previous else {
                "action": "clear_override", "room_id": room_id}
    try:
        room_use_resolution_service.post(web, project, data)
    except ValueError as error:
        if "stale" not in str(error).lower():
            raise
        room_use_resolution_service.post(web, project, {"action": "resolve"})
        room_use_resolution_service.post(web, project, data)


def join(web, project, data, reviewer):
    root = Path(project["review_dir"])
    ids = data.get("room_ids")
    if not isinstance(ids, list) or len(ids) < 2 or any(not isinstance(item, str) or not item for item in ids) or len(set(ids)) != len(ids):
        raise ValueError("Choose at least two distinct rooms.")
    screen = quick_fix_service.get(web, project)
    rooms = {row["room_id"]: row for row in screen["rooms"]}
    if any(room_id not in rooms for room_id in ids):
        raise ValueError("Every room must belong to this job.")
    if len({rooms[room_id]["level"] for room_id in ids}) != 1:
        raise ValueError("Joined rooms must be on the same level.")
    existing = read(root)
    if any(room_id in group.get("member_ids", []) for group in existing for room_id in ids):
        raise ValueError("A room is already joined.")
    if "cooled" in data and type(data["cooled"]) is not bool:
        raise ValueError("Cooled must be yes or no.")
    people = _number(data["people"]) if "people" in data else None
    primary_id = max(ids, key=lambda room_id: (rooms[room_id].get("area_m2") or 0, -ids.index(room_id)))
    primary = rooms[primary_id]
    use = data.get("use", primary.get("use_id"))
    if use and use not in screen["uses"]:
        raise ValueError("Choose a use from the list.")
    cooled = data.get("cooled", primary["cooled"])
    name = " ".join(str(data.get("name") or base_label(primary["label"])).split())
    if not name or len(name) > quick_fix_service.NAME_LIMIT:
        raise ValueError("Give the joined room a name of at most 80 characters.")
    join_id = "join:" + hashlib.sha256((project["id"] + "\0" + "\0".join(sorted(ids)) + "\0" + str(time.time_ns())).encode()).hexdigest()[:12]
    fixes = quick_fix_service.read(root)["rooms"]
    previous = {}
    for room_id in ids:
        gains = _record(root, "internal_gains_resolution.json", room_id)
        use_record = _record(root, "room_use_resolution.json", room_id)
        previous[room_id] = {
            "quick_fix": fixes.get(room_id),
            "use_override": use_record.get("override"), "has_use_record": bool(use_record),
            "occupancy_override": (gains.get("override") or {}).get("occupancy_count"),
            "equipment_override": (gains.get("override") or {}).get("equipment"),
            "typical_fixed_equipment": any(item.get("origin") == "typical_home_value" for item in gains.get("equipment", []) if isinstance(item, dict)),
            "has_gains_record": bool(gains),
        }
    record = {"id": join_id, "name": name, "level": primary["level"], "member_ids": ids,
              "primary_id": primary_id, "created_by": reviewer, "created_at": time.time(), "previous": previous}
    changes = [{"room_id": room_id, "cooled": cooled,
                **({"use": use} if use and previous[room_id]["has_use_record"] else {})} for room_id in ids]
    rollback = _Rollback(root, web, project)
    try:
        # What the join's own writes left in the shared files: a file nobody wrote after it can go back whole.
        with job_files.tracking_writes(SHARED_FILES) as rollback.left:
            applied = _save_join(web, project, root, ids, rooms, previous, primary_id, primary, people, changes, existing, record, join_id, reviewer)
    except BaseException:
        # All or nothing: a join that failed part-way (pilot, 16 Dec 2026) left the quick fixes and uses it had saved.
        rollback.undo(ids, reviewer)
        raise
    return {"join": record, "applied": applied}


def _bytes(path):
    return path.read_bytes() if path.exists() else None


def _put_back(path, content):
    if content is None:
        path.unlink(missing_ok=True)
        return
    temporary = path.with_name(f".{path.name}.{os.getpid()}.restore.tmp")
    temporary.write_bytes(content)
    os.replace(temporary, path)


def _records(content):
    try:
        data = json.loads(content) if content is not None else None
    except ValueError:
        return None
    return data if isinstance(data, dict) and isinstance(data.get("records"), list) else None


def _same_content(one, other):
    """Equal but for when they were saved and the fingerprint worked out from the rest."""
    def content(data):
        return {key: value for key, value in data.items() if key not in {"updated_at", "fingerprint"}}
    return content(one) == content(other)


def _valid(name, data):
    """The service's own validator accepts it (the file the join's rooms are merged into must stay one it can read)."""
    if name == "room_use_resolution.json":
        from ai.room_use_resolution import validate
    else:
        from ai.internal_gains_resolution import validate
    try:
        validate(data)
    except Exception:
        return False
    return True


# _undo_shared's answer when the join's rooms can't be merged into the file as another change left it.
LEFT_AS_IS = "left as is"


def _write_shared(path, data):
    """The way each service writes its own file: the use file through vision_extraction_service._atomic_json
    (room_use_resolution_service._save), the people file through internal_gains_resolution_service._write."""
    if path.name == "room_use_resolution.json":
        from ai import room_use_resolution as module
        from backend.vision_extraction_service import _atomic_json as write
    else:
        from ai import internal_gains_resolution as module
        from backend.internal_gains_resolution_service import _write as write
    if "fingerprint" in data:
        data["fingerprint"] = module.fingerprint({key: value for key, value in data.items() if key != "fingerprint"})
    write(path, data)


class _Rollback:
    """The join's files as they were before it. The locked files are put back whole; in the shared files only the join's
    own rooms are put back."""

    def __init__(self, root, web=None, project=None):
        self.root = Path(root)
        self.web, self.project = web, project
        self.before = {name: _bytes(self.root / name) for name in JOIN_FILES}
        self.left = {}    # {shared file: bytes the join's own last write left in it}

    def _undo_shared(self, name, ids):
        """Put the join's rooms back to their records from before it, on the file as it is now. True when written."""
        path = self.root / name
        current = _bytes(path)
        if current == self.before[name]:
            return False
        now, then = _records(current), _records(self.before[name])
        if now is None or (then is None and self.before[name] is not None):
            # Not a file of records any more: nothing to merge into, so the whole file goes back.
            _put_back(path, self.before[name])
            return True
        earlier = {row.get("room_id"): row for row in (then or {}).get("records", []) if isinstance(row, dict)}
        merged, placed = [], set()
        for row in now["records"]:
            room_id = row.get("room_id") if isinstance(row, dict) else None
            if room_id in ids:
                placed.add(room_id)
                if room_id in earlier:
                    merged.append(earlier[room_id])
            else:
                merged.append(row)
        merged += [earlier[room_id] for room_id in ids if room_id in earlier and room_id not in placed]
        if then is not None and _same_content({**now, "records": merged}, then):
            _put_back(path, self.before[name])       # nothing else changed: the very bytes from before the join
            return True
        if then is None and not merged:
            _put_back(path, None)
            return True
        if merged == now["records"]:
            return False
        result = {**now, "records": merged}
        if _valid(name, now) and not _valid(name, result):
            # The join's rooms from before it don't fit the file as it is now (Codex, fix wave C re-review: the use
            # step's stale recovery resolved the house as not a dwelling, and the old house uses need the dwelling
            # flag). If nobody wrote the file after the join, all of it is the join's: the whole file goes back.
            # Otherwise another change is in it, and it is kept as it is rather than broken.
            if self.left.get(name) is not None and current == self.left[name]:
                _put_back(path, self.before[name])
                return True
            return LEFT_AS_IS
        _write_shared(path, result)
        if (name == "internal_gains_resolution.json" and then is not None and self.web is not None
                and now.get("source_fingerprints") != then.get("source_fingerprints")):
            # The join's steps resolved the people file against the join's own room uses, which moved the house's
            # people between rooms. Resolved again against the uses as they are now, the other rooms' worked-out values
            # follow them again; every override (the other rooms' answers among them) is kept by the resolve.
            from backend import internal_gains_resolution_service
            internal_gains_resolution_service.post(self.web, self.project, {"action": "resolve"})
        return True

    def undo(self, ids, reviewer):
        """Put the files back, each on its own so one failure skips none of the rest; never raises, so the join's own
        error is the one returned. The audit log gets one event saying the earlier override events were undone."""
        restored, kept, left_as_is = [], [], []
        for name in JOIN_FILES:
            path = self.root / name
            try:
                if name in SHARED_FILES:
                    outcome = self._undo_shared(name, set(ids))
                    if outcome == LEFT_AS_IS:
                        left_as_is.append(name)
                    elif outcome:
                        restored.append(name)
                    continue
                if _bytes(path) == self.before[name]:
                    continue
                _put_back(path, self.before[name])
                restored.append(name)
            except Exception:
                kept.append(name)
        try:
            productization.append_audit_event(
                self.root, action="room_join_rolled_back", target=FILE, actor=reviewer, result="rolled_back",
                affected_ids=ids, error_code="room_join_failed",
                remediation=("Put back: " + ", ".join(restored) + "." if restored else "Nothing to put back.")
                + (" Not put back (the put-back failed): " + ", ".join(kept) + "." if kept else "")
                + (" Not put back (the joined rooms' earlier uses don't fit the file as another change left it; it "
                   "is kept as it is): " + ", ".join(left_as_is) + "." if left_as_is else ""))
        except Exception:
            pass


def _save_join(web, project, root, ids, rooms, previous, primary_id, primary, people, changes, existing, record, join_id, reviewer):
    from backend import need_answers_service
    applied = quick_fix_service.save(web, project, {"rooms": changes}, reviewer)["applied"]
    for room_id in ids:
        if not previous[room_id]["has_gains_record"]:
            applied.append(f"{rooms[room_id]['label']} has no internal-gains record yet; its occupancy cannot be changed until resolved.")
            continue
        value = people if room_id == primary_id and people is not None else (primary.get("people") if room_id == primary_id else 0)
        if value is None:
            value = 0
        need_answers_service.apply(web, project, {"kind": "occupancy", "room": rooms[room_id]["label"], "room_id": room_id,
                                                  "value": value, "reviewer": reviewer,
                                                  "source": f"room join {join_id}"})
        applied.append(f"{rooms[room_id]['label']}: {value:g} people in joined room.")
        if room_id != primary_id and previous[room_id]["typical_fixed_equipment"]:
            _apply_internal(web, project, room_id, "equipment", [], reviewer, f"Set by room join {join_id} to avoid repeating fixed typical appliances.")
            applied.append(f"{rooms[room_id]['label']}: fixed typical appliances counted once in the joined room.")
    old_fp = productization.fingerprint({"version": 1, "joins": existing})
    _write(root, [*existing, record])
    productization.append_audit_event(root, action="room_joined", target=FILE, actor=reviewer,
                                      previous_fingerprint=old_fp, new_fingerprint=productization.fingerprint({"version": 1, "joins": [*existing, record]}),
                                      affected_ids=ids)
    return applied


def split(web, project, join_id, reviewer):
    root = Path(project["review_dir"])
    joins = read(root)
    record = next((row for row in joins if row.get("id") == join_id), None)
    if record is None:
        raise ValueError("Joined room does not exist.")
    kept_occupancy = []
    for room_id in record["member_ids"]:
        prior = record["previous"][room_id]
        if prior.get("has_use_record"):
            _restore_use(web, project, room_id, prior.get("use_override"))
        current = (_record(root, "internal_gains_resolution.json", room_id).get("override") or {}).get("occupancy_count")
        if current and f"room join {join_id}" not in str(current.get("note", "")):
            kept_occupancy.append(room_id)
        else:
            if prior.get("has_gains_record") and current:
                _clear_internal(web, project, room_id, "occupancy_count")
            override = prior.get("occupancy_override")
            if override:
                _apply_internal(web, project, room_id, "occupancy_count", override["value"],
                                override.get("reviewer") or reviewer, override.get("note", ""))
        if prior.get("typical_fixed_equipment"):
            equipment = (_record(root, "internal_gains_resolution.json", room_id).get("override") or {}).get("equipment")
            if equipment and f"room join {join_id}" in str(equipment.get("note", "")):
                _clear_internal(web, project, room_id, "equipment")
                old_equipment = prior.get("equipment_override")
                if old_equipment:
                    _apply_internal(web, project, room_id, "equipment", old_equipment["value"],
                                    old_equipment.get("reviewer") or reviewer, old_equipment.get("note", ""))
    fixes = quick_fix_service.read(root)
    for room_id in record["member_ids"]:
        prior = record["previous"][room_id]["quick_fix"]
        if prior is None:
            fixes["rooms"].pop(room_id, None)
        else:
            fixes["rooms"][room_id] = prior
    quick_fix_service._write(root, fixes)
    remaining = [row for row in joins if row.get("id") != join_id]
    _write(root, remaining)
    productization.append_audit_event(root, action="room_split", target=FILE, actor=reviewer,
                                      previous_fingerprint=productization.fingerprint({"version": 1, "joins": joins}),
                                      new_fingerprint=productization.fingerprint({"version": 1, "joins": remaining}),
                                      affected_ids=record["member_ids"])
    applied = [f"Split {record['name']} into {len(record['member_ids'])} rooms and restored their previous answers."]
    if kept_occupancy:
        applied.append(f"Kept later occupancy answers for {', '.join(kept_occupancy)}.")
    return {"applied": applied}


def api(web, project, data, reviewer):
    """Join or split in one memoised computation (ai_preliminary_service._one_computation). A join saves several room
    answers, and each one worked every room's area out again from scratch (15 times in one join). The memo is keyed on
    the job's saved files, so a value is worked out again whenever a saved answer changes it; the people and equipment
    answers a join saves don't change the areas. Warm Turramurra copy: 21–29 s a join before, 8.6 s after; the saved
    answers are the same (practice run, 2026-11-29)."""
    from backend import ai_preliminary_service
    with ai_preliminary_service._one_computation():
        return _api(web, project, data, reviewer)


def _api(web, project, data, reviewer):
    from backend import calculation_service
    if data.get("action") not in {"join", "split"}:
        raise ValueError("Action must be join or split.")

    def change():
        if data.get("action") == "join":
            return join(web, project, data, reviewer)
        return split(web, project, data.get("join_id"), reviewer)
    # Under the job lock, like every quick-fix save: a split reads quick_fixes.json and writes it back, so a rename saved
    # in between was undone (Codex review, 9 Dec 2026).
    return calculation_service.save_when_idle(project, change, "A calculation is running. Wait for it to finish, then change the rooms.")
