"""Local persistence and source checks for reviewer-traced room boundaries."""

import hashlib
import json
import math
import logging
import re
import threading
from collections import OrderedDict
from functools import lru_cache
from copy import deepcopy
from pathlib import Path

from ai import ai_preliminary, autonomous_tasks, reviewer_room_geometry
from ai.room_use_resolution import room_identity
from ai.drawing_coverage import has_current_level_classification
from ai.geometry_resolution import fingerprint
from backend.vision_extraction_service import _atomic_json

INTERSECTION_CAP = 8000
logger = logging.getLogger(__name__)


def _read(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else deepcopy(default)
    except (OSError, json.JSONDecodeError):
        return deepcopy(default)


def _paths(project):
    root = Path(project["review_dir"])
    return {"root": root, "artifact": root / "reviewer_room_geometry.json",
            "ai_input": root / "ai_input.json", "coverage": root / "drawing_coverage.json",
            "vector": root / "vector_geometry.json", "building": root / "building_evidence.json",
            "room_use": root / "room_use_resolution.json", "run": root / "ai_preliminary_run.json",
            "geometry": root / "geometry_resolution.json", "spatial": root / "spatial_ocr.json"}


def _source_pdf_fingerprint(paths):
    ai_input = _read(paths["ai_input"], {})
    source = Path(str(ai_input.get("source_pdf", "")))
    if source.is_file():
        stat = source.stat()
        return _cached_file_fingerprint(str(source), stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
    return str(ai_input.get("source_pdf_fingerprint") or ai_input.get("source_fingerprint") or "")


@lru_cache(maxsize=16)
def _cached_file_fingerprint(path, inode, size, mtime_ns, ctime_ns):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _vector_pages(paths):
    vector = _read(paths["vector"], {})
    return vector.get("geometry_key_points", {}).get("pages", []) if isinstance(vector, dict) else []


def _page_fp(page):
    return fingerprint(page or {})


_PAGE_FINGERPRINTS = OrderedDict()
_PAGE_FINGERPRINTS_LOCK = threading.Lock()


def _vector_page_index(paths):
    """({page: fingerprint}, {page: the page's image size and render reference}) for vector_geometry.json, worked out
    once per version of the file. The file is ~90 MB on a house set; the plan screen needs only each page's size and
    fingerprint, and re-reading it took about half a second of every /api/job-plan call (2026-11-20)."""
    path = Path(paths["vector"])
    try:
        stat = path.stat()
        key = (str(path.resolve()), stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size, stat.st_ino)
    except OSError:
        key = None
    with _PAGE_FINGERPRINTS_LOCK:
        if key is not None and key in _PAGE_FINGERPRINTS:
            _PAGE_FINGERPRINTS.move_to_end(key)
            fingerprints, summaries = _PAGE_FINGERPRINTS[key]
            return dict(fingerprints), deepcopy(summaries)
    pages = _vector_pages(paths)
    fingerprints = reviewer_room_geometry.vector_page_fingerprints(pages)
    summaries = {row.get("page"): {"page": row.get("page"), "image": row.get("image"),
                                   "coordinate_systems": {"image_px": deepcopy((row.get("coordinate_systems") or {}).get("image_px", {}))}}
                 for row in pages if isinstance(row, dict)}
    if key is not None:
        with _PAGE_FINGERPRINTS_LOCK:
            _PAGE_FINGERPRINTS[key] = (fingerprints, summaries)
            while len(_PAGE_FINGERPRINTS) > 8:
                _PAGE_FINGERPRINTS.popitem(last=False)
    return dict(fingerprints), deepcopy(summaries)


def _vector_page_fingerprints(paths):
    """Each vector page's fingerprint, worked out once per version of vector_geometry.json. Checking the current traces
    used to re-read the whole file (~90 MB on a house set) and fingerprint a page per trace, about ten times a round of
    drawing questions (Turramurra 2026-11-18)."""
    return _vector_page_index(paths)[0]


_CURRENT_RECORDS_MEMO = OrderedDict()
_CURRENT_RECORDS_LOCK = threading.Lock()


# Every file current_records and _build_artifact_input read, found by tracing their file reads on three jobs (a house,
# Turramurra and a shop, 2026-11-30); the source PDF is stamped separately. Their memos are keyed on these alone, so
# the other files an Assemble saves along the way (internal gains, airflow, value resolution ...) don't throw the
# traces away. A file these start reading must be added here.
# page_inventory.json: whether the job is a house can be read from it (house_windows_service.is_dwelling's fallback),
# and the outline checks that run on these records depend on that.
GEOMETRY_READ_FILES = ("ai_input.json", "ai_named_rooms.json", "ai_preliminary_run.json", "building_evidence.json",
                       "geometry_resolution.json", "page_inventory.json", "reviewer_room_geometry.json",
                       "room_use_resolution.json", "vector_geometry.json")


def _geometry_inputs_stamp(paths):
    """Size, modification time and inode of GEOMETRY_READ_FILES and of the source PDF."""
    root = Path(paths["root"])
    stamps = []
    for name in GEOMETRY_READ_FILES:
        try:
            stat = (root / name).stat()
            stamps.append((name, stat.st_mtime_ns, stat.st_size, stat.st_ino))
        except OSError:
            stamps.append((name, None))
    ai_input = paths.get("ai_input") or root / "ai_input.json"
    source = str(_read(ai_input, {}).get("source_pdf", ""))
    try:
        stat = Path(source).stat() if source else None
        stamps.append(("source_pdf", source, stat.st_mtime_ns, stat.st_size, stat.st_ino) if stat else ("source_pdf", source))
    except OSError:
        stamps.append(("source_pdf", source, None))
    return tuple(stamps)


def current_records(paths, artifact=None):
    """The active traces with their current rooms. Without an artifact passed in, worked out once while the job folder's
    GEOMETRY_READ_FILES and the PDF are unchanged: a round of drawing questions asked for them ten times (5 s on
    Mosman, 2026-11-30). Callers get their own copy."""
    if isinstance(artifact, dict):
        return _current_records(paths, artifact)
    key = (str(Path(paths["root"]).resolve()), _geometry_inputs_stamp(paths))
    with _CURRENT_RECORDS_LOCK:
        if key in _CURRENT_RECORDS_MEMO:
            _CURRENT_RECORDS_MEMO.move_to_end(key)
            return deepcopy(_CURRENT_RECORDS_MEMO[key])
    value = _current_records(paths, None)
    with _CURRENT_RECORDS_LOCK:
        _CURRENT_RECORDS_MEMO[key] = value
        while len(_CURRENT_RECORDS_MEMO) > 16:
            _CURRENT_RECORDS_MEMO.popitem(last=False)
    return deepcopy(value)


def _current_records(paths, artifact=None):
    artifact = artifact if isinstance(artifact, dict) else _read(paths["artifact"], reviewer_room_geometry.empty_artifact())
    checked = reviewer_room_geometry.validate_artifact(artifact)
    active = reviewer_room_geometry.active_records(checked, _source_pdf_fingerprint(paths), [],
                                                   page_fingerprints=_vector_page_fingerprints(paths))
    rooms = _rooms(paths)
    resolved_rows = [resolved for row in active if (resolved := _trace_with_current_room(row, paths, rooms))]
    # An AI outline too big for its room or lying over other rooms is left out of every calculation input (user
    # decisions 2026-11-30); outline_overlaps() lists them for the engineer.
    flagged = reviewer_room_geometry.outlines_to_leave_out(resolved_rows, house=_is_house(paths))
    return [row for row in resolved_rows if row.get("trace_id") not in flagged]


def _is_house(paths):
    """Whether the job is a house (the room size limits apply only there); False when it can't be told."""
    try:
        from backend import house_windows_service
        return house_windows_service.is_dwelling(paths["root"])
    except Exception:
        return False


def outline_overlaps(root):
    """The AI outlines current_records leaves out because they lie over other rooms, with plain reasons."""
    paths = _paths({"review_dir": str(root)})
    artifact = reviewer_room_geometry.validate_artifact(_read(paths["artifact"], reviewer_room_geometry.empty_artifact()))
    active = reviewer_room_geometry.active_records(artifact, _source_pdf_fingerprint(paths), [],
                                                   page_fingerprints=_vector_page_fingerprints(paths))
    rooms = _rooms(paths)
    resolved_rows = [resolved for row in active if (resolved := _trace_with_current_room(row, paths, rooms))]
    flagged = reviewer_room_geometry.outlines_to_leave_out(resolved_rows, house=_is_house(paths))
    return [{**conflict, "trace_id": trace_id, "message": reviewer_room_geometry.leave_out_sentence(conflict)}
            for trace_id, conflict in sorted(flagged.items(), key=lambda item: (item[1].get("page") or 0, str(item[1].get("room_label"))))]


def persist_ai_determined_traces(web, project, rows, ai_run_id, quality_label, replace_pages=None, replace_room_labels=None,
                                 defer=False, skipped_areas=None):
    """Replace AI geometry for the rerun plan pages, keeping reviewer traces authoritative.

    replace_room_labels limits the replacement to those rooms: the open-plan outline task draws only the rooms the
    enclosed-wall naming left out, so it must not wipe the rooms that step already traced on the same page."""
    paths = _paths(project)
    current_artifact = reviewer_room_geometry.validate_artifact(_read(paths["artifact"], reviewer_room_geometry.empty_artifact()))
    pdf_fp = _source_pdf_fingerprint(paths)
    vector_fps = _vector_page_fingerprints(paths)
    rooms = _rooms(paths)
    room_lookup = {row.get("room_id"): row for row in rooms}
    current = reviewer_room_geometry.active_records(current_artifact, pdf_fp, [], page_fingerprints=vector_fps)
    human_room_ids = {row.get("room_id") for row in current if row.get("declaration_source", "reviewer") == "reviewer"}
    prepared = []
    for row in rows:
        room_id, page, points = row.get("room_id"), row.get("page"), row.get("points_image_px")
        room = room_lookup.get(room_id)
        # A same-named room on another floor cannot own this page's outline.
        from ai.page_inventory import level_key
        page_level = row.get("level_name")
        if page_level and (not room or level_key(room.get("level_name")) != level_key(page_level)):
            local_id = room_identity(row.get("room_label", ""), page_level)
            room = next((candidate for candidate in rooms if candidate.get("room_id") == local_id
                         and level_key(candidate.get("level_name")) == level_key(page_level)), None)
            room_id = local_id if room else None
        if not room:
            if skipped_areas is not None:
                skipped_areas.append({"number": row.get("number"), "room": row.get("room_label"),
                                      "reason": "Room is not present on this page level."})
            continue
        if room_id in human_room_ids:
            continue
        if page not in vector_fps or not isinstance(points, list) or len(points) < 4:
            raise ValueError("AI room outline does not reference a current room and plan page.")
        calibration = deepcopy(row.get("calibration") or {})
        from ai.autonomous_tasks import usable_calibration
        if not usable_calibration(calibration.get("status")) or not calibration.get("mm_per_px"):
            raise ValueError("AI room outline needs a calibrated printed dimension.")
        prepared.append({"trace_id": str(row.get("trace_id") or "ai_room_trace_" + fingerprint([ai_run_id, room_id, page, row.get("part_index")])[:18]),
            "room_id": room_id, "room_label": room.get("label"), "level_name": row.get("level_name") or room.get("level_name", ""),
            "page": page, "points_image_px": points, "snapped_line_ids": row.get("snapped_line_ids", [None] * len(points)),
            "calibration": calibration, "reviewer": "Archie AI (P0)", "note": row.get("note", ""),
            "status": "geometry_proposed", "created_at": ai_preliminary.now(),
            "source_fingerprints": {"source_pdf": pdf_fp, "vector_page": vector_fps[page]},
            "declaration_source": "ai_determined", "ai_run_id": ai_run_id,
            "ai_quality_label": quality_label, "part_index": int(row.get("part_index", 1)),
            "part_count": int(row.get("part_count", 1)), "method": row.get("method", "ai_outline_snapped"),
            "evidence": deepcopy(row.get("evidence", [])),
            **({"ai_measured_area_m2": float(row["ai_measured_area_m2"])}
               if row.get("ai_measured_area_m2") is not None else {}),
            **({"printed_area_m2": float(row["printed_area_m2"])} if row.get("printed_area_m2") else {})})
    previous = current_artifact.get("fingerprint", "")
    # A reviewer trace for a room wins over all AI parts. New AI runs replace
    # prior AI outputs as a set, so obsolete room parts cannot linger.
    pages_to_replace = {int(page) for page in (replace_pages or [row.get("page") for row in rows]) if page is not None}
    only_labels = ({str(label).casefold() for label in replace_room_labels} if replace_room_labels is not None else None)
    kept = [row for row in current_artifact["records"]
            if not (row.get("declaration_source") in {"ai_determined", "ai_fallback"}
                    and ((row.get("page") in pages_to_replace
                          and (only_labels is None or str(row.get("room_label", "")).casefold() in only_labels))
                         or row.get("room_id") in human_room_ids))]
    new_rooms = {row["room_id"] for row in prepared}
    kept = [row for row in kept if row.get("room_id") not in new_rooms or row.get("declaration_source", "reviewer") == "reviewer"]
    validated = reviewer_room_geometry.validate_artifact({"records": [*kept, *prepared],
        "page_north": current_artifact.get("page_north", {}), "rooms": current_artifact.get("rooms", [])})
    _atomic_json(paths["artifact"], validated)
    if prepared:
        from backend import calculation_extraction_service, productization
        if not defer:
            calculation_extraction_service.post(web, project, {"action": "build"})
        productization.record_change_if_fingerprint_changed(paths["root"], action="autonomous_p0_traces_applied",
            target=paths["artifact"].name, previous_fingerprint=previous, new_fingerprint=validated.get("fingerprint", ""),
            affected_ids=[row["room_id"] for row in prepared])
    return prepared


def split_repeated_room_traces(root):
    """Migrate a saved job whose separate same-named rooms were saved as one room in parts (Turramurra's three
    first-floor Ensuite outlines were parts 1-3 of one 16.4 m² "Ensuite", 2026-11-18).

    No AI is asked: the saved AI outlines are regrouped with the rule the outline steps now use
    (autonomous_tasks_service.number_repeated_rooms), each separate room becomes "Ensuite (1)", "Ensuite (2)", ... in
    plan reading order, and the numbered rooms are recorded (ai_named_rooms.json) so the room list replaces the merged
    record. Trace IDs are kept, so a wall, window or roof answer saved on an outline stays on that outline. A
    reviewer's own trace is never regrouped. Idempotent: a job with nothing to split is not written. Returns
    {old room ID: [new room IDs]}."""
    from backend import house_windows_service, room_proposal
    from backend.autonomous_tasks_service import number_repeated_rooms
    from shapely.geometry import Polygon
    from ai.page_inventory import level_key
    root = Path(root)
    paths = _paths({"review_dir": str(root)})
    if not paths["artifact"].exists() or not house_windows_service.is_dwelling(root):
        return {}
    try:
        artifact = reviewer_room_geometry.validate_artifact(_read(paths["artifact"], reviewer_room_geometry.empty_artifact()))
    except ValueError:
        return {}
    groups = {}
    for index, row in enumerate(artifact.get("records", [])):
        if row.get("declaration_source") not in {"ai_determined", "ai_fallback"} or not row.get("room_id"):
            continue
        groups.setdefault((str(row["room_id"]), row.get("page"), str(row.get("ai_run_id") or "")), []).append(index)
    rooms = None
    split = {}
    records = artifact["records"]
    for (room_id, page, run_id), indexes in sorted(groups.items(), key=lambda item: (item[0][0], str(item[0][1]), item[0][2])):
        if len(indexes) < 2 or type(page) is not int:
            continue
        shapes = []
        for index in indexes:
            try:
                shape = Polygon(records[index]["points_image_px"])
                shapes.append(shape if shape.is_valid and shape.area > 0 else None)
            except (TypeError, ValueError, KeyError):
                shapes.append(None)
        mm = [float((records[index].get("calibration") or {}).get("mm_per_px") or 0) for index in indexes]
        if None in shapes or not all(value > 0 for value in mm):
            continue
        rooms = _rooms(paths) if rooms is None else rooms
        level = records[indexes[0]].get("level_name") or "Unassigned level"
        label = records[indexes[0]].get("room_label") or ""
        printed = [room.get("label", "") for room in rooms if level_key(room.get("level_name")) == level_key(level)]
        renamed, numbered = number_repeated_rooms([(label, shape) for shape in shapes], mm[0], printed)
        if not numbered:
            continue
        counts = {}
        for position, index in enumerate(indexes):
            new_label = renamed.get(position, label)
            counts[new_label] = counts.get(new_label, 0) + 1
            records[index].update({"room_id": room_identity(new_label, level), "room_label": new_label,
                                   "part_index": counts[new_label]})
        for index in indexes:
            records[index]["part_count"] = counts[records[index]["room_label"]]
        room_proposal.save_numbered_rooms(root, f"P0_numbered_repeat:saved_outlines:{room_id}", page, level, numbered,
                                          run_id or "saved-outlines")
        split[room_id] = sorted({room_identity(new_label, level) for new_label, _base in numbered})
        rooms = None                    # the room list now has the numbered rooms
    if split:
        previous = artifact.get("fingerprint", "")
        validated = reviewer_room_geometry.validate_artifact({"records": records,
            "page_north": artifact.get("page_north", {}), "rooms": artifact.get("rooms", [])})
        _atomic_json(paths["artifact"], validated)
        from backend import productization
        productization.record_change_if_fingerprint_changed(root, action="repeated_room_names_split",
            target=paths["artifact"].name, previous_fingerprint=previous, new_fingerprint=validated.get("fingerprint", ""),
            affected_ids=sorted({*split, *(room for rooms_ in split.values() for room in rooms_)}))
    return split


_ARTIFACT_INPUT_MEMO = {}
_ARTIFACT_INPUT_MEMO_LOCK = threading.Lock()
_ARTIFACT_INPUT_MEMO_LIMIT = 8


def current_artifact_input(root):
    """The current traces and their source fingerprints, worked out once per set of saved job files.

    Building it re-reads and fingerprints the vector geometry (about a second on a 38-page set), and the job
    status, job plan and calculation each ask for it. The cached value is reused only while the files it reads
    (GEOMETRY_READ_FILES) and the source PDF are unchanged; callers always get their own copy.
    """
    paths = _paths({"review_dir": str(root)})
    key = str(Path(root).resolve())
    signature = _geometry_inputs_stamp(paths)
    with _ARTIFACT_INPUT_MEMO_LOCK:
        hit = _ARTIFACT_INPUT_MEMO.get(key)
        if hit and hit[0] == signature:
            return deepcopy(hit[1])
    result = _build_artifact_input(paths)
    with _ARTIFACT_INPUT_MEMO_LOCK:
        _ARTIFACT_INPUT_MEMO.pop(key, None)
        _ARTIFACT_INPUT_MEMO[key] = (signature, deepcopy(result))
        while len(_ARTIFACT_INPUT_MEMO) > _ARTIFACT_INPUT_MEMO_LIMIT:
            _ARTIFACT_INPUT_MEMO.pop(next(iter(_ARTIFACT_INPUT_MEMO)))
    return result


def _build_artifact_input(paths):
    artifact = reviewer_room_geometry.validate_artifact(_read(paths["artifact"], reviewer_room_geometry.empty_artifact()))
    source_artifacts = {
        "ai_input": _read(paths["ai_input"], {}),
        "vector_geometry": _read(paths["vector"], {}),
        "reviewer_room_geometry": _read(paths["artifact"], {}),
        "room_use_resolution": _read(paths["room_use"], {}),
    }
    result = {"fingerprint": artifact.get("fingerprint", ""),
              "records": current_records(paths, artifact), "rooms": _rooms(paths),
              "page_north": deepcopy(artifact.get("page_north", {})),
              "source_artifact_fingerprints": {name: fingerprint(value) for name, value in source_artifacts.items()}}
    excluded = _not_a_room_identities(source_artifacts["room_use_resolution"])
    if excluded:
        # Only present when a reviewer has excluded a detection, so existing
        # registries (and the drafts fingerprinted from them) stay unchanged.
        result["excluded_room_identities"] = sorted(excluded)
    return result


def current_traced_areas(root):
    """Return positive areas from current, calibrated reviewer boundary proofs.

    Keys are room-use IDs. A geometry proof is eligible only when its linked
    reviewer trace is in the current trace register and the proof carries the
    same source fingerprints as that trace.
    """
    paths = _paths({"review_dir": str(root)})
    artifact_input = current_artifact_input(root)
    traces = {str(row.get("trace_id")): row for row in artifact_input.get("records", [])
              if isinstance(row, dict) and row.get("trace_id") and row.get("room_id")}
    rooms = {str(row.get("room_id")): row for row in artifact_input.get("rooms", [])
             if isinstance(row, dict) and row.get("room_id")}
    geometry = _read(paths["geometry"], {})
    proof_entities = {
        str(row.get("entity_id")): row for row in geometry.get("entities", [])
        if isinstance(row, dict) and row.get("kind") == "room_geometry_proof"
        and row.get("extraction_method") == "reviewer_traced_boundary"
    }
    areas = {}
    for proof in geometry.get("room_geometry_proofs", []):
        if not isinstance(proof, dict):
            continue
        entity = proof_entities.get(str(proof.get("proof_id", "")), {})
        value = entity.get("value") if isinstance(entity.get("value"), dict) else {}
        trace_id = str(value.get("reviewer_trace_id", ""))
        trace = traces.get(trace_id)
        if not trace:
            continue
        trace_sources = trace.get("source_fingerprints", {})
        if value.get("source_fingerprints") != trace_sources:
            continue
        calibration = proof.get("calibration") if isinstance(proof.get("calibration"), dict) else value.get("calibration", {})
        calibration = calibration if isinstance(calibration, dict) else {}
        try:
            area = float(proof.get("area_m2"))
            if (trace.get("declaration_source") in {"ai_determined", "ai_fallback"}
                    and trace.get("ai_measured_area_m2") is not None):
                area = float(trace["ai_measured_area_m2"])
            if trace.get("printed_area_m2") and int(trace.get("part_count", 1)) == 1:
                area = float(trace["printed_area_m2"])
            mm_per_px = float(calibration.get("mm_per_px"))
        except (TypeError, ValueError):
            continue
        status = calibration.get("status")
        if (not math.isfinite(area) or area <= 0 or not math.isfinite(mm_per_px) or mm_per_px <= 0
                or not __import__("ai.autonomous_tasks", fromlist=["usable_calibration"]).usable_calibration(status)):
            continue
        room_id = str(trace["room_id"])
        room = rooms.get(room_id, {})
        page = entity.get("source", {}).get("page") or trace.get("page")
        candidate = {
            "room_id": room_id, "area_m2": area, "trace_id": trace_id,
            "proof_id": str(proof.get("proof_id", "")), "calibration_status": status,
            "page": page, "source_fingerprints": deepcopy(trace_sources),
            "points_image_px": deepcopy(trace.get("points_image_px", [])),
            "calibration": deepcopy(calibration),
            "reviewer": str(trace.get("reviewer", "")),
            "edges": deepcopy(trace.get("edges", [])),
            "openings": deepcopy(trace.get("openings", [])),
            "roof": str(trace.get("roof", "unknown")),
            "envelope_reviewer": str(trace.get("envelope_reviewer", "")),
            "envelope_declared_at": str(trace.get("envelope_declared_at", "")),
            "declaration_source": trace.get("declaration_source", "reviewer"),
            "ai_run_id": trace.get("ai_run_id"), "part_index": trace.get("part_index"),
            "part_count": trace.get("part_count"),
            "created_at": trace.get("created_at", ""),
            "printed_area_m2": trace.get("printed_area_m2"),
            "ai_quality_label": trace.get("ai_quality_label", ""),
            "area_source": "printed_on_drawing" if trace.get("printed_area_m2") else (
                "ai_determined" if trace.get("declaration_source") in {"ai_determined", "ai_fallback"} else "reviewer_traced"),
            "room_label": proof.get("room_label") or room.get("original_label") or room.get("name") or trace.get("room_label", ""),
            "level_name": proof.get("level_name") or room.get("level_name") or trace.get("level_name", ""),
        }
        areas.setdefault(room_id, []).append(candidate)
    # A single AI run may represent one room as several disjoint parts. Sum
    # those parts as a unit; an explicit reviewer trace always takes precedence.
    result = {}
    for room_id, candidates in areas.items():
        reviewer_candidates = [row for row in candidates if row.get("declaration_source") == "reviewer"]
        if reviewer_candidates:
            candidates = reviewer_candidates
        else:
            by_run = {}
            for row in candidates:
                run_id = str(row.get("ai_run_id") or "")
                if run_id:
                    by_run.setdefault(run_id, []).append(row)
            if by_run:
                latest_run = max(by_run, key=lambda run: (
                    max(str(item.get("created_at", "")) for item in by_run[run]), run
                ))
                parts = by_run[latest_run]
                if len(parts) > 1 and all(type(row.get("part_index")) is int for row in parts):
                    selected = deepcopy(sorted(parts, key=lambda row: row["part_index"])[0])
                    printed = {round(float(row["area_m2"]), 6) for row in parts if row.get("printed_area_m2")}
                    selected["area_m2"] = next(iter(printed)) if len(printed) == 1 else sum(float(row["area_m2"]) for row in parts)
                    if len(printed) == 1:
                        selected["area_source"] = "printed_on_drawing"
                    selected["part_count"] = len(parts)
                    selected["supporting_traces"] = deepcopy(parts)
                    result[room_id] = selected
                    continue
                candidates = parts
        candidates.sort(key=lambda row: (row["trace_id"], row["proof_id"]))
        values = [row["area_m2"] for row in candidates]
        spread = (max(values) - min(values)) / ((max(values) + min(values)) / 2.0) if len(values) > 1 else 0.0
        selected = deepcopy(candidates[0])
        if spread > 0.02:
            selected.update({"area_m2": None, "conflict": True, "supporting_traces": candidates})
        elif len(candidates) > 1:
            selected["area_m2"] = sum(values) / len(values)
            selected["supporting_traces"] = candidates
        result[room_id] = selected
    # S1 reads a printed value without claiming an outline. Keep it in the
    # shared area interface so room confirmation and draft assembly use the
    # same room identity as room-use resolution.
    from ai.room_use_resolution import room_identity
    rooms_by_identity = {room_identity(row.get("label", ""), row.get("level_name") or "Unassigned level"): row
                         for row in artifact_input.get("rooms", []) if isinstance(row, dict)}
    # Areas with no outline: printed areas read from a scanned plan (S1) and the last area step (P0_room_sizes:
    # printed area, printed dimensions, an AI estimate off the plan, or the tenancy remainder).
    pointers = [*(paths["root"] / "ai_tasks" / "S1_printed_areas").glob("*/current.json"),
                *(paths["root"] / "ai_tasks" / "P0_room_sizes").glob("*/current.json")]
    answers = []
    for pointer in pointers:
        current = _read(pointer, {})
        record = _read(pointer.parent / current.get("run_path", "") / "record.json", {})
        if pointer.parent.parent.name == "P0_room_sizes":
            answers.extend(room_size_answers(pointer.parent, record))
        elif record.get("status") in {"applied", "below_accuracy_bar"}:
            answers.extend((record, area) for area in record.get("applied_value", {}).get("rooms", []))
    for record, area in answers:
        page = record.get("packet", {}).get("page")
        if not isinstance(area, dict) or not area.get("label"):
            continue
        label = str(area["label"]).strip()
        level = str(area.get("level_name") or "Unassigned level")
        identity = room_identity(label, level)
        room = rooms_by_identity.get(identity, {})
        room_id = str(room.get("room_id") or identity)
        previous = result.get(room_id)
        area_source = str(area.get("source") or "printed (read from image)")
        if not area_only_may_replace(previous, area_source):
            continue
        result[room_id] = {"room_id": room_id, "room_label": room.get("label") or label,
            "level_name": room.get("level_name") or level, "area_m2": area.get("area_m2"),
            "area_source": area_source, "source": area_source,
            "page": page, "source_pages": [page] if type(page) is int else [],
            "area_only": True, "outline": None, "trace_id": "", "proof_id": "",
            "points_image_px": [], "edges": [], "openings": [], "roof": "unknown",
            "declaration_source": "ai_determined", "ai_run_id": record.get("run_id"),
            "ai_quality_label": area.get("quality_label") or record.get("quality_label", "AI-determined"),
            "printed_text": area.get("printed_text", ""), "calibration_status": "not_required"}
    from backend.job_service import area_overrides
    return apply_area_overrides(result, area_overrides(paths["root"]))


def room_size_answers(target_dir, current_record):
    """[(record, area)] for one plan's room-size step: each room's area from the latest answer that asked about it.

    The room-size step keeps one current record per plan page, and a follow-up question asks only the rooms still
    without an area. Reading the current record alone dropped every room the follow-up didn't ask: on the Turramurra
    house (2026-11-18) the ground floor's first answer sized Kitchen, Entry, Media, Scullery and Bedroom 5, a follow-up
    for Sitting alone replaced it, and those five cooled rooms fell out of the room model (the next round asked them
    again, then lost them again). Earlier answers count only when they were asked at the same plan scale and level as
    the current question; a room a later answer was asked about takes that answer (found or not found)."""
    if current_record.get("status") not in {"applied", "below_accuracy_bar"} and not current_record.get("packet"):
        return []
    current_packet = current_record.get("packet") or {}
    same_basis = lambda packet: (packet.get("page") == current_packet.get("page")
                                 and packet.get("mm_per_image_px") == current_packet.get("mm_per_image_px")
                                 and packet.get("level_name") == current_packet.get("level_name"))
    records = []
    for path in sorted(Path(target_dir).glob("runs/*/record.json")):
        record = _read(path, {})
        if record.get("run_id") == current_record.get("run_id"):
            record = current_record
        if record.get("task", "P0_room_sizes") != "P0_room_sizes" or not same_basis(record.get("packet") or {}):
            continue
        records.append(record)
    if not any(row.get("run_id") == current_record.get("run_id") for row in records):
        records.append(current_record)
    records.sort(key=lambda row: (str(row.get("created_at", "")), str(row.get("run_id", ""))))
    by_room = {}
    for record in records:
        if record.get("status") not in {"applied", "below_accuracy_bar"}:
            continue
        for name in (record.get("packet") or {}).get("room_names", []):
            by_room.pop(str(name).casefold(), None)
        for area in (record.get("applied_value") or {}).get("rooms", []):
            if isinstance(area, dict) and area.get("label"):
                by_room[str(area["label"]).casefold()] = (record, area)
    return list(by_room.values())


def area_only_may_replace(previous, area_source):
    """Whether an area with no outline may stand in for the room's current area: a person's area always wins; a printed
    area beats an AI outline; an estimate, printed dimensions or a remainder never replaces a measured outline."""
    if not previous:
        return True
    if previous.get("declaration_source") == "reviewer":
        return False
    return bool(previous.get("area_only")) or area_source == "printed (read from image)"


def apply_area_overrides(result, overrides):
    """Areas typed by a person ("Edited by you") beat AI, printed and traced areas.

    A traced room keeps its outline, so its walls and roof stay assessed; only the
    area changes. A room with no outline becomes an area-only record.
    """
    result = dict(result)
    for row in overrides:
        room_id = str(row["room_id"])
        area = row.get("area_m2")
        if type(area) not in (int, float) or area <= 0:
            continue
        existing = result.get(room_id)
        edited = {"area_m2": float(area), "area_source": "edited", "conflict": False,
                  "edited_by": row.get("edited_by", ""), "edited_at": row.get("edited_at", "")}
        if existing and not existing.get("area_only"):
            result[room_id] = {**deepcopy(existing), **edited}
            continue
        result[room_id] = {"room_id": room_id, "room_label": row.get("room_label") or (existing or {}).get("room_label", ""),
            "level_name": row.get("level_name") or (existing or {}).get("level_name", "Unassigned level"),
            "source": "edited", "page": None, "source_pages": [], "area_only": True, "outline": None,
            "trace_id": "", "proof_id": "", "points_image_px": [], "edges": [], "openings": [], "roof": "unknown",
            "declaration_source": "reviewer", "calibration_status": "not_required", **edited}
    return result


def _trace_with_current_room(trace, paths, rooms=None):
    """Return a current trace view bound to the canonical room-use identity.

    Older traces may retain a building-evidence ID. Resolve them by the same
    normalized label/level identity used by the room picker, without rewriting
    the stored trace artifact.
    """
    rooms = _rooms(paths) if rooms is None else rooms
    by_id = {str(row.get("room_id")): row for row in rooms if isinstance(row, dict) and row.get("room_id")}
    trace_id = str(trace.get("room_id", ""))
    if trace_id in by_id:
        room = by_id[trace_id]
    else:
        identity = (_row_identity({"label": trace.get("room_label"), "level_name": trace.get("level_name")})
                    if trace.get("room_label") else None)
        if identity is None:
            identity_by_source_id = {}
            building = _read(paths["building"], {})
            for row in building.get("spaces", []) if isinstance(building, dict) else []:
                if isinstance(row, dict) and row.get("id"):
                    identity_by_source_id[str(row["id"])] = _row_identity({
                        "label": row.get("name", ""), "level_name": row.get("level_name", "")})
            room_use = _read(paths["room_use"], {})
            for row in room_use.get("records", []) if isinstance(room_use, dict) else []:
                if isinstance(row, dict) and row.get("room_id"):
                    identity_by_source_id[str(row["room_id"])] = _row_identity({
                        "label": row.get("original_label") or row.get("label", ""),
                        "level_name": row.get("level_name", "")})
            from backend.room_proposal import room_proposal
            proposal = room_proposal(_read(paths["run"], {}), paths["root"])
            for row in proposal.get("rooms", []):
                if isinstance(row, dict) and row.get("room_id"):
                    identity_by_source_id[str(row["room_id"])] = _row_identity({
                        "label": row.get("label", ""), "level_name": row.get("level_name") or row.get("level", "")})
            identity = identity_by_source_id.get(trace_id)
        room = next((row for row in rooms if identity is not None and _row_identity(row) == identity), None)
    if room is None:
        return None
    resolved = deepcopy(trace)
    resolved["room_id"] = str(room["room_id"])
    resolved["room_label"] = room.get("label", trace.get("room_label", ""))
    resolved["level_name"] = room.get("level_name", trace.get("level_name", ""))
    return resolved


def _room_trace_picker_fields(room, records, traced_areas):
    """Add trace-area status for the room picker using the shared current-area rule."""
    room_id = str(room.get("room_id", ""))
    area = traced_areas.get(room_id)
    if isinstance(area, dict) and area.get("conflict"):
        return {**room, "needs_trace": True,
                "trace_issue": "Current calibrated traces disagree; resolve the trace conflict."}
    if isinstance(area, dict) and not area.get("conflict") and area.get("area_m2") is not None:
        try:
            value = float(area["area_m2"])
        except (TypeError, ValueError):
            value = 0
        if math.isfinite(value) and value > 0:
            ai_determined = area.get("declaration_source") in {"ai_determined", "ai_fallback"}
            return {**room, "traced_area_m2": value, "needs_trace": False, "trace_issue": "",
                    "traced_area_origin": "AI-determined" if ai_determined else "reviewer trace",
                    "ai_quality_label": area.get("ai_quality_label", "") if ai_determined else ""}

    matched = [row for row in records if row.get("room_id") == room_id]
    if not matched:
        matched = [row for row in records if room_identity(row.get("room_label", ""), row.get("level_name") or "Unassigned level")
                   == room_identity(room.get("label", ""), room.get("level_name") or "Unassigned level")]
    if not matched:
        return room
    trace = sorted(matched, key=lambda row: (row.get("freshness") == "current", row.get("page", 0)), reverse=True)[0]
    if trace.get("freshness") != "current":
        reason = "; ".join(trace.get("stale_reasons") or []) or "source evidence changed"
        return {**room, "needs_trace": True, "trace_issue": f"Trace is stale: {reason}."}
    calibration = trace.get("calibration") if isinstance(trace.get("calibration"), dict) else {}
    reason = calibration.get("reason") or calibration.get("status") or "calibration is unresolved"
    return {**room, "needs_trace": True, "trace_issue": f"Trace area unavailable: {str(reason).replace('_', ' ')}."}


def _scale_denominator(value):
    match = re.search(r"(?:1\s*:\s*|scale\s*1\s*:\s*)(\d+(?:\.\d+)?)", str(value or ""), re.I)
    return float(match.group(1)) if match else None


def _page_context(paths, web):
    ai_input = _read(paths["ai_input"], {})
    coverage = _read(paths["coverage"], {})
    level_method_current = has_current_level_classification(coverage)
    page_fingerprints, vector_pages = _vector_page_index(paths)
    coverage_pages = {row.get("page"): row for row in coverage.get("pages", []) if isinstance(row, dict)}
    role_pages = {row.get("page"): row for row in coverage.get("page_roles", []) if isinstance(row, dict)}
    drawing_pages = {row.get("page"): row for row in ai_input.get("drawing_set", {}).get("pages", []) if isinstance(row, dict)}
    source_pdf = str(ai_input.get("source_pdf", ""))
    source_path = Path(source_pdf) if source_pdf else None
    if source_path and source_path.is_file():
        stat = source_path.stat()
        pdf_sizes = _cached_pdf_sizes(source_pdf, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
    else:
        pdf_sizes = {}
    fallback_numbers = _fallback_trace_page_numbers(role_pages, coverage_pages, drawing_pages, vector_pages)
    printed_dimensions = _printed_dimension_pages(paths) if fallback_numbers else {}
    # The page reading's main plans can be traced whatever the early sort called them: set 16's first floor and basement
    # were filed as other sheets, so an operator couldn't correct those floors (2026-11-07).
    from ai import page_inventory
    readings = {int(key): row for key, row in (_read(paths["root"] / "page_inventory.json", {}).get("pages") or {}).items()
                if str(key).isdigit() and isinstance(row, dict)} if paths.get("root") else {}
    main_plans = {page for rows in page_inventory.main_plan_pages(readings).values() for page in rows}
    pages = []
    for number, vector in sorted(vector_pages.items()):
        drawing = drawing_pages.get(number, {})
        coverage_page = coverage_pages.get(number, {})
        role = role_pages.get(number, {})
        proposed_role = role.get("proposed_role") or coverage_page.get("proposed_role") or drawing.get("plan_role")
        fallback_plan = number in fallback_numbers
        if proposed_role not in TRACE_FLOOR_PLAN_ROLES and not fallback_plan and number not in main_plans:
            continue
        system = vector.get("coordinate_systems", {}).get("image_px", {})
        image_width, image_height = system.get("image_width"), system.get("image_height")
        width_pt, height_pt = pdf_sizes.get(number, (None, None))
        scale_text = role.get("main_scale") or coverage_page.get("main_scale") or ""
        scale_denominator = _scale_denominator(scale_text)
        image_ref = vector.get("image")
        packet_root = paths["root"] / "chatgpt_packet"
        preview_path = (packet_root / image_ref).resolve() if isinstance(image_ref, str) else None
        try:
            if preview_path is None:
                raise ValueError("No full-resolution render")
            preview_path.relative_to((packet_root / "screenshots").resolve())
            from PIL import Image
            with Image.open(preview_path) as image:
                preview_matches = image.size == (image_width, image_height)
        except (OSError, ValueError, TypeError):
            preview_matches = False
        if not preview_matches:
            preview_path = None
        pages.append({"page": number, "title": drawing.get("title", role.get("title", "")),
                      "drawing_number": role.get("drawing_number") or coverage_page.get("drawing_number", ""),
                      "level_name": ((role.get("level_name") or coverage_page.get("level_name", ""))
                                     if level_method_current else ""),
                      "proposed_role": proposed_role, "declared_scale": scale_text,
                      "scale_denominator": scale_denominator, "pdf_width_pt": width_pt,
                      "pdf_height_pt": height_pt,
                      "image_px_per_pt": image_width / width_pt if isinstance(image_width, (int, float)) and width_pt else None,
                      "image_width_px": image_width, "image_height_px": image_height,
                      "vector_page_fingerprint": page_fingerprints.get(number) or _page_fp(vector),
                      "preview_url": web.safe_link(preview_path) if preview_path else "",
                      "preview_width_px": image_width if preview_matches else None,
                      "preview_height_px": image_height if preview_matches else None,
                      "preview_matches_vector_coordinates": bool(preview_matches),
                      "preview_error": "Full-resolution plan image unavailable or does not match vector coordinates." if not preview_matches else "",
                      "fallback_plan": fallback_plan,
                      "fallback_reason": FALLBACK_TRACE_REASON if fallback_plan else "",
                      "printed_dimensions_found": bool(printed_dimensions.get(number)) if fallback_plan else None,
                      "calibration_warning": NO_DIMENSION_WARNING if fallback_plan and not printed_dimensions.get(number) else ""})
    return pages


TRACE_FLOOR_PLAN_ROLES = {"main_floor_plan", "primary_geometry_plan", "supporting_geometry_plan", "floor_plan"}
TRACE_SERVICES_PLAN_ROLES = {"existing_hvac_plan", "services_or_lighting_plan"}
FALLBACK_TRACE_REASON = "No architectural floor plan in this set; tracing on a services plan."
# A hand trace is calibrated on a printed dimension the operator picks. With none printed, the AI traces the rooms at
# the sheet's printed scale, labelled unchecked (user decisions 2026-10-16 and, for services-only sets, 2026-11-02).
ARCHITECTURAL_SET_ADVICE = "Archie traces the rooms on this plan at the sheet's printed scale, labelled unchecked."
NO_DIMENSION_WARNING = ("No printed building dimensions were found on this services plan, so a hand trace here can't be "
                        "checked against one. " + ARCHITECTURAL_SET_ADVICE)


def _printed_dimension_pages(paths):
    """Pages whose text layer has printed dimension candidates (spatial OCR)."""
    spatial = _read(paths["spatial"], {})
    return {page.get("page"): len(page.get("dimension_candidates") or []) for page in spatial.get("pages", [])
            if isinstance(page, dict)}


def _fallback_trace_page_numbers(role_pages, coverage_pages, drawing_pages, vector_pages):
    """Scaled services plans offered for tracing only when no floor plan exists.

    Mirrors ai.vector_geometry.fallback_services_plan_pages using the drawing
    coverage roles: any floor-plan page in the set disables the fallback.
    """
    numbers = set(role_pages) | set(coverage_pages) | set(drawing_pages)

    def role_of(number):
        return (role_pages.get(number, {}).get("proposed_role") or coverage_pages.get(number, {}).get("proposed_role")
                or drawing_pages.get(number, {}).get("plan_role") or "")

    if any(role_of(number) in TRACE_FLOOR_PLAN_ROLES for number in numbers):
        return set()
    eligible = set()
    for number in vector_pages:
        scale = role_pages.get(number, {}).get("main_scale") or coverage_pages.get(number, {}).get("main_scale") or ""
        if role_of(number) in TRACE_SERVICES_PLAN_ROLES and _scale_denominator(scale):
            eligible.add(number)
    return eligible


@lru_cache(maxsize=8)
def _cached_pdf_sizes(source_pdf, inode, size, mtime_ns, ctime_ns):
    """{page: (width, height) in points, after the page's rotation}. Read from the page boxes with pdfium without
    loading the pages: 4 ms against about 4 s for pdfplumber parsing every page of a 30-page set (2026-11-20). The same
    sizes as pdfplumber on all 19 job PDFs and on rotated pages, to the 4th decimal; pdfplumber if pdfium fails."""
    try:
        import pypdfium2 as pdfium
        document = pdfium.PdfDocument(source_pdf)
        try:
            # pdfium reads the boxes as 32-bit floats; PDFs store them to a few decimals.
            return {index + 1: tuple(round(float(value), 4) for value in document.get_page_size(index))
                    for index in range(len(document))}
        finally:
            document.close()
    except Exception:
        pass
    try:
        import pdfplumber
        with pdfplumber.open(source_pdf) as pdf:
            return {index + 1: (float(page.width), float(page.height)) for index, page in enumerate(pdf.pages)}
    except Exception:
        return {}


def _rooms(paths):
    from ai.room_inference import plausible_room_label
    building = _read(paths["building"], {})
    room_use = _read(paths["room_use"], {})
    run = _read(paths["run"], {})
    from backend.room_proposal import is_replaced, replaced_repeated_labels, room_proposal
    proposal = room_proposal(run, paths["root"])
    replaced = replaced_repeated_labels(paths["root"])
    def replaced_bedroom(row):
        # A merged record of one name printed on separate rooms, now numbered per room (Bedroom 1 / Ensuite (1)).
        return is_replaced(row, replaced)
    geometry = _read(paths["geometry"], {})
    active_area_ids = {row.get("room_source_id") for row in geometry.get("entities", [])
                       if isinstance(row, dict) and row.get("kind") == "area"
                       and row.get("geometry_status") in {"geometry_confirmed", "ai_estimated"}
                       and row.get("room_source_id")}
    rows = []
    for row in building.get("spaces", []) if isinstance(building, dict) else []:
        if isinstance(row, dict) and row.get("id") and plausible_room_label(row.get("name")) and not replaced_bedroom(row):
            rows.append({"room_id": row["id"], "label": row["name"], "level_name": row.get("level_name", ""),
                         "source_pages": sorted({item.get("page") for item in row.get("evidence", []) if isinstance(item, dict) and isinstance(item.get("page"), int)}),
                         "evidence": deepcopy(row.get("evidence", [])), "source": "building_evidence"})
    for row in room_use.get("records", []) if isinstance(room_use, dict) else []:
        if (isinstance(row, dict) and row.get("room_id") and plausible_room_label(row.get("original_label") or row.get("label"))
                and not replaced_bedroom(row)):
            rows.append({"room_id": row["room_id"], "label": row.get("original_label") or row.get("label"),
                         "level_name": row.get("level_name", ""),
                         "source_pages": sorted({item.get("page") for item in row.get("evidence", []) if isinstance(item, dict) and isinstance(item.get("page"), int)}),
                         "evidence": deepcopy(row.get("evidence", [])), "source": "room_use_resolution"})
    known_identities = {_row_identity(row) for row in rows}
    for row in proposal.get("rooms", []) if isinstance(proposal, dict) else []:
        if isinstance(row, dict) and row.get("room_id") and plausible_room_label(row.get("label")):
            # The proposal adds current outlines for rooms missing from its own list.
            # If building or room-use evidence already names that room, its trace
            # must not add a second citation to the picker row.
            if row.get("source") == "traced_room" and _row_identity(row) in known_identities:
                continue
            rows.append({"room_id": row["room_id"], "label": row["label"], "level_name": row.get("level_name") or row.get("level", ""),
                         "source_pages": row.get("source_pages", []) or ([row["page"]] if isinstance(row.get("page"), int) else []),
                         "evidence": deepcopy(row.get("evidence", [])), "source": "room_inference_proposal"})
    # A reviewer can mark a detected label as "not a room"; such identities are
    # never offered as trace targets or passed on through the room registry.
    excluded = _not_a_room_identities(room_use)
    reviewer_added = {str(row.get("room_id")) for row in proposal.get("rooms", [])
                      if isinstance(row, dict) and row.get("reviewer_added")}
    unique = {}
    source_priority = {"building_evidence": 0, "room_inference_proposal": 1, "room_use_resolution": 2}
    for row in rows:
        if row.get("room_id") in excluded or _row_identity(row) in excluded:
            continue
        if row.get("room_id") in reviewer_added or _row_identity(row) in reviewer_added:
            row["reviewer_added"] = True
        row["needs_trace"] = row.get("room_id") not in active_area_ids
        identity = _row_identity(row)
        existing = unique.get(identity)
        if existing is None:
            unique[identity] = row
            continue
        # Keep room-use identity and display values where available, while
        # retaining all source evidence from duplicate detector records.
        preferred = row if source_priority.get(row.get("source"), 0) > source_priority.get(existing.get("source"), 0) else existing
        merged = deepcopy(preferred)
        merged["source_pages"] = sorted({page for candidate in (existing, row)
                                         for page in candidate.get("source_pages", [])
                                         if isinstance(page, int)})
        evidence = []
        seen_evidence = set()
        for candidate in (existing, row):
            for item in candidate.get("evidence", []) if isinstance(candidate.get("evidence"), list) else []:
                if not isinstance(item, dict):
                    continue
                marker = json.dumps(item, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
                if marker not in seen_evidence:
                    seen_evidence.add(marker)
                    evidence.append(deepcopy(item))
        merged["evidence"] = evidence
        merged["reviewer_added"] = bool(existing.get("reviewer_added") or row.get("reviewer_added"))
        merged["needs_trace"] = bool(existing.get("needs_trace") and row.get("needs_trace"))
        unique[identity] = merged
    return sorted(unique.values(), key=lambda row: (row["label"].casefold(), row["level_name"].casefold(), row["room_id"]))


def _row_identity(row):
    return room_identity(row.get("label", ""), row.get("level_name") or "Unassigned level")


def _not_a_room_identities(room_use):
    return {str(row.get("room_id")) for row in (room_use or {}).get("records", [])
            if isinstance(row, dict) and row.get("room_id") and row.get("space_scope") == "not_a_room"}


def _response(web, project):
    paths = _paths(project)
    artifact = reviewer_room_geometry.validate_artifact(_read(paths["artifact"], reviewer_room_geometry.empty_artifact()))
    pdf_fp = _source_pdf_fingerprint(paths)
    vector_pages = {row.get("page"): row for row in _vector_pages(paths) if isinstance(row, dict)}
    display = deepcopy(artifact)
    for row in display["records"]:
        vector = vector_pages.get(row.get("page"), {})
        source_current = reviewer_room_geometry.trace_is_current(row, pdf_fp, _page_fp(vector))
        room_current = _trace_with_current_room(row, paths) is not None
        current = source_current and room_current
        row["freshness"] = "current" if current else "stale"
        row["stale_reasons"] = [] if current else (["Room is no longer present in the current room registry."] if source_current and not room_current else ["Source PDF or vector page changed since this trace was saved."])
        north = display.get("page_north", {}).get(str(row.get("page")), {})
        bearing = north.get("plan_up_azimuth_deg") if isinstance(north, dict) else None
        if bearing is not None:
            row["edge_facings"] = {}
            for edge in row.get("edges", []):
                if edge.get("boundary") != "external":
                    continue
                try:
                    facing, _azimuth = reviewer_room_geometry.oriented_edge_cardinal(
                        row.get("points_image_px", []), edge.get("index"), bearing,
                    )
                except ValueError:
                    continue
                row["edge_facings"][str(edge["index"])] = facing
    rooms, pages = _rooms(paths), _page_context(paths, web)
    try:
        traced_areas = current_traced_areas(paths["root"])
    except (OSError, ValueError, TypeError, KeyError):
        traced_areas = {}
    canonical_records = []
    for row in display["records"]:
        canonical = _trace_with_current_room(row, paths, rooms)
        if canonical:
            canonical_records.append({**row, "room_id": canonical["room_id"],
                                     "room_label": canonical["room_label"],
                                     "level_name": canonical["level_name"]})
    rooms = [_room_trace_picker_fields(room, canonical_records, traced_areas) for room in rooms]
    try:
        from ai.room_use_resolution import load_taxonomy
        uses = {key: row["label"] for key, row in load_taxonomy()["categories"].items() if key != "not_a_room"}
    except ValueError:
        uses = {}
    named_levels = {str(row.get("level_name") or "").strip() for row in [*rooms, *pages]} - {""}
    levels = sorted(named_levels | {"Unassigned level"}, key=lambda value: (value == "Unassigned level", value.casefold()))
    pack = ai_preliminary.load_pack()
    single_glazing = pack.get("profiles", {}).get("retail", {})
    glazing_choices = {"retail": {
        "label": ("Preliminary single glazing (pack au-preliminary-v3): "
                  f"U {single_glazing.get('glazing_u_w_m2k')}, "
                  f"SHGC {single_glazing.get('shgc')}"),
        "u_value_w_m2k": single_glazing.get("glazing_u_w_m2k"),
        "shgc": single_glazing.get("shgc"),
    }}
    envelope = pack.get("preliminary_envelope", {})
    return {"id": project["id"], "reviewer_room_geometry": display, "source_pdf_fingerprint": pdf_fp,
            "rooms": rooms, "pages": pages, "room_uses": uses, "levels": levels,
            "page_north": deepcopy(display.get("page_north", {})),
            "glazing_choices": glazing_choices, "shading_categories": deepcopy(envelope.get("shading_categories", {})),
            "glazing_frame_fraction": envelope.get("glazing_frame_fraction"),
            "artifact_url": web.safe_link(paths["artifact"]) if paths["artifact"].exists() else ""}


def get(web, project):
    return _response(web, project)


def plan_snap(web, project, page_number):
    paths = _paths(project)
    vector = next((row for row in _vector_pages(paths) if isinstance(row, dict) and row.get("page") == page_number), None)
    page_context = next((row for row in _page_context(paths, web) if row["page"] == page_number), None)
    if vector is None or page_context is None:
        raise ValueError("That page is not a supported geometry plan.")
    lines = []
    for row in vector.get("confirmation_line_candidates", []) or []:
        if not isinstance(row, dict) or not row.get("candidate_id"):
            continue
        start, end = row.get("start_px"), row.get("end_px")
        if not (isinstance(start, list) and len(start) == 2 and isinstance(end, list) and len(end) == 2):
            continue
        lines.append({"line_id": str(row["candidate_id"]), "start_px": start, "end_px": end,
                      "role_hint": row.get("candidate_role_hint", "")})
    endpoints, intersections, truncated = _cached_snap_geometry(
        _page_fp(vector), tuple((row["line_id"], tuple(row["start_px"]), tuple(row["end_px"])) for row in lines),
        tuple(vector.get("plan_viewport", {}).get("bbox_px", [])),
    )
    return {"id": project["id"], "page": page_context,
            "lines": lines, "endpoints": deepcopy(endpoints), "intersections": deepcopy(intersections),
            "intersections_truncated": truncated,
            "snap_tolerance_px": reviewer_room_geometry.SNAP_TOLERANCE_PX,
            "source_pdf_fingerprint": _source_pdf_fingerprint(paths),
            "vector_page_fingerprint": _page_fp(vector)}


@lru_cache(maxsize=32)
def _cached_snap_geometry(vector_fingerprint, line_data, viewport_data):
    lines = [{"line_id": row[0], "start_px": list(row[1]), "end_px": list(row[2])} for row in line_data]
    viewport = list(viewport_data)
    intersections = []
    for left_index, left in enumerate(lines):
        for right in lines[left_index + 1:]:
            point = _intersection(left["start_px"], left["end_px"], right["start_px"], right["end_px"])
            if point is None:
                continue
            if isinstance(viewport, list) and len(viewport) == 4 and not (viewport[0] <= point[0] <= viewport[2] and viewport[1] <= point[1] <= viewport[3]):
                continue
            intersections.append({"point_px": point, "line_ids": [left["line_id"], right["line_id"]]})
            if len(intersections) >= INTERSECTION_CAP:
                break
        if len(intersections) >= INTERSECTION_CAP:
            break
    endpoints = tuple((tuple(point), line["line_id"])
                      for line in lines for point in (line["start_px"], line["end_px"]))
    return ([{"point_px": list(point), "line_id": line_id} for point, line_id in endpoints],
            intersections, len(intersections) >= INTERSECTION_CAP)


def _intersection(a, b, c, d):
    rx, ry, sx, sy = b[0] - a[0], b[1] - a[1], d[0] - c[0], d[1] - c[1]
    denominator = rx * sy - ry * sx
    if abs(denominator) < 1e-9:
        return None
    qx, qy = c[0] - a[0], c[1] - a[1]
    t, u = (qx * sy - qy * sx) / denominator, (qx * ry - qy * rx) / denominator
    if -1e-8 <= t <= 1 + 1e-8 and -1e-8 <= u <= 1 + 1e-8:
        return [round(a[0] + t * rx, 4), round(a[1] + t * ry, 4)]
    return None


def _point_segment_distance(point, start, end):
    dx, dy = end[0] - start[0], end[1] - start[1]
    length_sq = dx * dx + dy * dy
    if length_sq <= 0:
        return math.dist(point, start)
    ratio = max(0.0, min(1.0, ((point[0] - start[0]) * dx + (point[1] - start[1]) * dy) / length_sq))
    return math.dist(point, [start[0] + ratio * dx, start[1] + ratio * dy])


def _validate_snaps(points, snapped, vector_page):
    lines = {str(row.get("candidate_id")): row for row in vector_page.get("confirmation_line_candidates", []) or []
             if isinstance(row, dict) and row.get("candidate_id")}
    for point, line_id in zip(points, snapped):
        if line_id is None:
            continue
        line = lines.get(str(line_id))
        if line is None:
            raise ValueError("A snapped vector line is no longer present on this page.")
        if _point_segment_distance(point, line.get("start_px", []), line.get("end_px", [])) > reviewer_room_geometry.SNAP_TOLERANCE_PX:
            raise ValueError("A snapped room vertex is outside the server snap tolerance for its cited line.")


def _add_reviewer_room(paths, artifact, data):
    from ai.room_use_resolution import load_taxonomy
    label = " ".join(str(data.get("label", "")).split())
    level = " ".join(str(data.get("level_name", "")).split()) or "Unassigned level"
    taxonomy_id = str(data.get("taxonomy_id", "")).strip()
    reviewer = str(data.get("reviewer", "")).strip()
    if not label:
        raise ValueError("Enter a room name.")
    if not reviewer:
        raise ValueError("Enter your name or initials before adding a room.")
    categories = load_taxonomy()["categories"]
    if not taxonomy_id or taxonomy_id not in categories or taxonomy_id == "not_a_room":
        raise ValueError("Choose a room use for the new room.")
    room_id = room_identity(label, level)
    if any(row.get("room_id") == room_id or _row_identity(row) == room_id for row in _rooms(paths)):
        raise ValueError(f"A room called {label} already exists on {level}.")
    page = data.get("page") if isinstance(data.get("page"), int) and data.get("page") > 0 else None
    room = {"room_id": room_id, "label": label, "level_name": level, "taxonomy_id": taxonomy_id,
            "page": page, "reviewer": reviewer, "note": str(data.get("note", "")).strip(),
            "created_at": ai_preliminary.now(), "source": "reviewer_added"}
    return reviewer_room_geometry.validate_artifact({"records": artifact["records"], "page_north": artifact.get("page_north", {}),
                                                     "rooms": [*artifact.get("rooms", []), room]})


def _remove_reviewer_room(artifact, data):
    room_id = str(data.get("room_id", "")).strip()
    if not str(data.get("reviewer", "")).strip():
        raise ValueError("Enter your name or initials before removing a room.")
    rooms = artifact.get("rooms", [])
    if not any(row.get("room_id") == room_id for row in rooms):
        raise ValueError("Only rooms added by a reviewer can be removed here.")
    # The room's traces go with it: a trace without its room is never used.
    return reviewer_room_geometry.validate_artifact({
        "records": [row for row in artifact["records"] if row.get("room_id") != room_id],
        "page_north": artifact.get("page_north", {}),
        "rooms": [row for row in rooms if row.get("room_id") != room_id]})


def _validated_trace_openings(data, trace, paths, room, calibration_record):
    openings = data.get("openings", [])
    if not isinstance(openings, list):
        raise ValueError("Shopfront openings must be a list.")
    if not openings:
        return []
    edges = {row["index"]: row["boundary"] for row in trace.get("edges", [])}
    points = trace.get("points_image_px", [])
    mm_per_px = calibration_record.get("mm_per_px")
    if not isinstance(mm_per_px, (int, float)) or mm_per_px <= 0:
        raise ValueError("A calibrated trace is required before adding shopfront openings.")
    # The same height rule as the storefront glass step (typed, then printed on the drawings, then the saved value).
    from backend.autonomous_tasks_service import room_ceiling_height
    height_mm = room_ceiling_height(paths["root"], room.get("room_id"), room.get("label", ""), room.get("level_name", ""))
    if not isinstance(height_mm, (int, float)) or height_mm <= 0:
        raise ValueError("Resolve ceiling height before adding shopfront openings.")
    pack = ai_preliminary.load_pack()
    profile_ids = set(pack.get("profiles", {}))
    shading_ids = set(pack.get("preliminary_envelope", {}).get("shading_categories", {}))
    width_by_edge, area_by_edge, result, seen = {}, {}, [], set()
    prior_openings = {str(row.get("opening_id", "")): row for row in trace.get("openings", [])
                      if isinstance(row, dict) and row.get("opening_id")}
    for opening in openings:
        if not isinstance(opening, dict):
            raise ValueError("Each shopfront opening must be an object.")
        opening_id = str(opening.get("opening_id", "")).strip()
        edge_index = opening.get("edge_index")
        width, head, sill = (opening.get(key) for key in ("width_m", "head_height_m", "sill_height_m"))
        elevation_page = opening.get("elevation_page")
        glazing_choice, shading = str(opening.get("glazing_choice", "")), str(opening.get("shading_category", ""))
        if not opening_id or opening_id in seen:
            raise ValueError("Each shopfront opening needs a unique ID.")
        seen.add(opening_id)
        if type(edge_index) is not int or edge_index not in edges or edges[edge_index] not in {"external", "mall"}:
            raise ValueError("Shopfront openings can only be placed on an external edge or enclosed mall boundary.")
        if any(type(value) not in (int, float) or not math.isfinite(value) or value <= 0 for value in (width, head)) or type(sill) not in (int, float) or not math.isfinite(sill) or sill < 0 or head <= sill:
            raise ValueError("Opening width must be positive and head height must be above a non-negative sill height.")
        if head > height_mm / 1000.0:
            raise ValueError("Opening head is above the wall height used for this edge; enter only the glass below the ceiling.")
        if type(elevation_page) is not int or elevation_page <= 0:
            raise ValueError("Cite the positive drawing page for the opening heights.")
        if glazing_choice not in profile_ids or shading not in shading_ids:
            raise ValueError("Choose a glazing profile and shading category from the preliminary assumption pack.")
        edge_length = math.dist(points[edge_index], points[edge_index + 1]) * mm_per_px / 1000.0
        width_by_edge[edge_index] = width_by_edge.get(edge_index, 0.0) + width
        area_by_edge[edge_index] = area_by_edge.get(edge_index, 0.0) + width * (head - sill)
        if width_by_edge[edge_index] > edge_length + 1e-8:
            raise ValueError("Total opening width cannot exceed the traced external edge length.")
        if area_by_edge[edge_index] > edge_length * height_mm / 1000.0 + 1e-8:
            raise ValueError("Opening area cannot exceed the derived wall area.")
        prior = prior_openings.get(opening_id, {})
        requested_offset = opening.get("offset_m", prior.get("offset_m"))
        position_basis = opening.get("position_basis", prior.get("position_basis", "assumed_centred"))
        if requested_offset is None:
            requested_offset = max(0.0, (edge_length - width) / 2)
            position_basis = "assumed_centred"
        if (type(requested_offset) not in (int, float) or not math.isfinite(requested_offset)
                or requested_offset < 0 or requested_offset + width > edge_length + 1e-6):
            raise ValueError("Opening offset must place the full opening on its traced wall edge.")
        if position_basis not in {"plan_tag_projection", "assumed_centred", "reviewer_entered"}:
            raise ValueError("Opening position basis is unsupported.")
        prior_source = prior.get("declaration_source") or prior.get("source")
        requested_source = opening.get("declaration_source") or opening.get("source")
        if prior_source == "reviewer":
            opening_source = "reviewer"
        elif requested_source in reviewer_room_geometry.DECLARATION_SOURCES:
            opening_source = requested_source
        elif prior_source in reviewer_room_geometry.DECLARATION_SOURCES:
            opening_source = prior_source
        else:
            opening_source = "reviewer"
        ai_run_id = (opening.get("ai_run_id") or prior.get("ai_run_id") or data.get("ai_run_id"))
        shade = _opening_shade(opening.get("shade"))
        internal_shade = _opening_internal_shade(opening.get("internal_shade"))
        result.append({"opening_id": opening_id, "edge_index": edge_index, "width_m": float(width),
                       "offset_m": round(float(requested_offset), 4), "position_basis": position_basis,
                       "head_height_m": float(head), "sill_height_m": float(sill),
                       "elevation_page": elevation_page, "glazing_choice": glazing_choice,
                       "shading_category": shading, "declaration_source": opening_source,
                       **({"shade": shade} if shade else {}),
                       **({"internal_shade": internal_shade} if internal_shade else {}),
                       **({"frame_group": opening["frame_group"]} if opening.get("frame_group") in {"A", "B"} else {}),
                       **({"ai_run_id": ai_run_id}
                          if opening_source in {"ai_determined", "ai_fallback", "drawing_text"} and ai_run_id else {}),
                       **({"mark": str(opening.get("mark", ""))[:20],
                           "evidence": [str(item)[:300] for item in opening.get("evidence", [])][:3],
                           "assumptions": [str(item)[:300] for item in opening.get("assumptions", [])][:3]}
                          if opening_source == "drawing_text" else {})})
    return result


def _opening_shade(raw):
    """An awning, verandah, canopy, eave or balcony over the opening, as read from the drawings: {"kind", "depth_m",
    "gap_m" (its underside above the glass head), "full_width", "evidence"}; None when absent or not recognised.
    An unmeasured depth is kept (it is reported) but gives no shade in the calculation."""
    if not isinstance(raw, dict) or str(raw.get("kind", "")).casefold() not in ai_preliminary.SHADE_KINDS:
        return None
    def length(key, upper):
        value = raw.get(key)
        return round(float(value), 3) if type(value) in (int, float) and math.isfinite(value) and 0 <= value <= upper else None
    evidence = raw.get("evidence", [])
    evidence = [str(item)[:120] for item in evidence][:4] if isinstance(evidence, list) else ([str(evidence)[:200]] if evidence else [])
    return {"kind": str(raw["kind"]).casefold(), "depth_m": length("depth_m", 10), "gap_m": length("gap_m", 5),
            "full_width": bool(raw.get("full_width")), "evidence": evidence}


def _opening_internal_shade(raw):
    """An inside blind, shade or curtain on the window, from the drawings or an operator: {"kind" (venetian, roller,
    curtain), "colour", "opacity", "evidence"}; None when absent or not recognised (ai.glazing_angle uses it)."""
    if not isinstance(raw, dict) or str(raw.get("kind", "")).casefold() not in {"venetian", "roller", "curtain"}:
        return None
    colour = str(raw.get("colour", "")).casefold()
    opacity = str(raw.get("opacity", "")).casefold()
    evidence = raw.get("evidence", [])
    evidence = [str(item)[:120] for item in evidence][:4] if isinstance(evidence, list) else ([str(evidence)[:200]] if evidence else [])
    return {"kind": str(raw["kind"]).casefold(),
            **({"colour": colour} if colour in {"light", "medium", "dark", "white"} else {}),
            **({"opacity": opacity} if opacity in {"opaque", "translucent"} else {}), "evidence": evidence}


def _matched_trace_edges(previous, current, midpoint_tolerance_mm=300.0, direction_tolerance_deg=5.0):
    """Return one-to-one new-index -> old-index matches for geometrically stable walls."""
    previous_points = previous.get("points_image_px", [])
    current_points = current.get("points_image_px", [])
    mm_per_px = current.get("calibration", {}).get("mm_per_px")
    if (not isinstance(mm_per_px, (int, float)) or not math.isfinite(mm_per_px)
            or mm_per_px <= 0):
        return {}

    def segment(points, index):
        first, second = points[index], points[index + 1]
        dx, dy = second[0] - first[0], second[1] - first[1]
        length = math.hypot(dx, dy)
        if length <= 0:
            return None
        return ((first[0] + second[0]) / 2, (first[1] + second[1]) / 2, dx / length, dy / length)

    old_segments = {index: segment(previous_points, index)
                    for index in range(max(0, len(previous_points) - 1))}
    new_segments = {index: segment(current_points, index)
                    for index in range(max(0, len(current_points) - 1))}
    candidates = []
    cosine_limit = math.cos(math.radians(direction_tolerance_deg))
    for new_index, new in new_segments.items():
        if new is None:
            continue
        for old_index, old in old_segments.items():
            if old is None:
                continue
            midpoint_mm = math.hypot(new[0] - old[0], new[1] - old[1]) * mm_per_px
            direction_cosine = abs(new[2] * old[2] + new[3] * old[3])
            if midpoint_mm <= midpoint_tolerance_mm and direction_cosine >= cosine_limit:
                angle = math.degrees(math.acos(min(1.0, direction_cosine)))
                candidates.append((midpoint_mm, angle, new_index, old_index))
    matches, used_old = {}, set()
    for _distance, _angle, new_index, old_index in sorted(candidates):
        if new_index not in matches and old_index not in used_old:
            matches[new_index] = old_index
            used_old.add(old_index)
    return matches


def _sync_room_use(web, project, action, data, artifact):
    """Keep room-use in step: a new room gets the reviewer's chosen use."""
    from backend import room_use_resolution_service
    room_use_resolution_service.post(web, project, {"action": "resolve"})
    if action == "add_room":
        room = next(row for row in artifact.get("rooms", []) if row.get("room_id") == room_identity(
            " ".join(str(data.get("label", "")).split()), " ".join(str(data.get("level_name", "")).split()) or "Unassigned level"))
        room_use_resolution_service.post(web, project, {
            "action": "apply_override", "room_id": room["room_id"], "taxonomy_id": room["taxonomy_id"],
            "reviewer": room["reviewer"], "note": "Room use chosen when the reviewer added this room."})


def _known_room(room_id, paths):
    return next((row for row in _rooms(paths) if row.get("room_id") == room_id), None)


def post(web, project, data, _validated_current_records=None, _defer_evidence_rebuild=False):
    paths = _paths(project)
    action = str(data.get("action", ""))
    artifact = reviewer_room_geometry.validate_artifact(_read(paths["artifact"], reviewer_room_geometry.empty_artifact()))
    previous_fingerprint = artifact.get("fingerprint", "")
    trace_save_update = None
    affected_room_id = str(data.get("room_id", "")).strip() or None
    affected_page = data.get("page") if type(data.get("page")) is int else None
    if action == "delete":
        trace_id = str(data.get("trace_id", ""))
        deleted = next((row for row in artifact["records"] if row.get("trace_id") == trace_id), None)
        if deleted:
            affected_room_id, affected_page = deleted.get("room_id"), deleted.get("page")
        kept = [row for row in artifact["records"] if row.get("trace_id") != trace_id]
        if len(kept) == len(artifact["records"]):
            raise ValueError("Room geometry trace was not found.")
        artifact = reviewer_room_geometry.validate_artifact({"records": kept, "rooms": artifact.get("rooms", []), "page_north": artifact.get("page_north", {})})
    elif action == "declare_north":
        page = data.get("page")
        north_pages = ({row.get("page") for row in autonomous_tasks.plan_pages(_read(paths["ai_input"], {}))}
                       | {row["page"] for row in _page_context(paths, web)})
        if type(page) is not int or page not in north_pages:
            raise ValueError("Choose a supported floor, reflected ceiling, or services plan page before declaring north.")
        reviewer = str(data.get("reviewer", "")).strip()
        if not reviewer:
            raise ValueError("Enter a reviewer name for the north declaration.")
        declaration_source = str(data.get("declaration_source", "reviewer"))
        if declaration_source not in reviewer_room_geometry.DECLARATION_SOURCES:
            raise ValueError("North declaration source must be reviewer, ai_determined or ai_fallback.")
        ai_run_id = str(data.get("ai_run_id", "")).strip()
        if declaration_source != "reviewer" and not ai_run_id:
            raise ValueError("AI north declarations need an AI task run ID.")
        points = data.get("north_arrow_points_image_px")
        typed_bearing = data.get("plan_up_azimuth_deg")
        if points is not None:
            page_context = next(row for row in _page_context(paths, web) if row["page"] == page)
            width, height = page_context.get("image_width_px"), page_context.get("image_height_px")
            if (not page_context.get("preview_matches_vector_coordinates")
                    or any(point[0] < 0 or point[1] < 0 or point[0] > width or point[1] > height for point in points)):
                raise ValueError("North-arrow points must be inside a matching full-resolution plan image.")
            bearing = reviewer_room_geometry.page_up_bearing_from_north_arrow(points)
            source = "reviewer_read_north_arrow"
        else:
            if type(typed_bearing) not in (int, float) or not math.isfinite(typed_bearing) or not 0 <= typed_bearing < 360:
                raise ValueError("Enter a plan-up bearing from 0 to under 360 degrees.")
            bearing = float(typed_bearing)
            source = "reviewer_typed_page_up_bearing"
        north = deepcopy(artifact.get("page_north", {}))
        existing_declaration = north.get(str(page), {})
        existing_declaration_source = existing_declaration.get("declaration_source", "reviewer" if existing_declaration else "")
        if existing_declaration_source == "reviewer" and declaration_source != "reviewer":
            raise ValueError("A reviewer north declaration already exists and takes precedence over AI.")
        declaration = {"page": page, "plan_up_azimuth_deg": bearing, "source": source,
                       "reviewer": reviewer, "declared_at": ai_preliminary.now()}
        if declaration_source != "reviewer":
            declaration["declaration_source"] = declaration_source
            declaration["ai_run_id"] = ai_run_id
        if points is not None:
            declaration["north_arrow_points_image_px"] = points
        basis = data.get("north_basis")
        if isinstance(basis, dict) and basis.get("label"):
            # What the arrow was (true/project/magnetic/grid/unlabelled) and any declination applied (2026-10-26).
            declaration["north_basis"] = {key: basis[key] for key in ("label", "declination_deg", "declination_source", "reason")
                                          if key in basis}
        north[str(page)] = declaration
        artifact = reviewer_room_geometry.validate_artifact({"records": artifact["records"], "rooms": artifact.get("rooms", []), "page_north": north})
    elif action == "classify_envelope":
        trace_id = str(data.get("trace_id", "")).strip()
        trace = next((row for row in artifact["records"] if row.get("trace_id") == trace_id), None)
        if not trace:
            raise ValueError("Room geometry trace was not found.")
        current_rows = (_validated_current_records if _validated_current_records is not None
                        else current_records(paths, artifact))
        current = next((row for row in current_rows if row.get("trace_id") == trace_id), None)
        if not current:
            raise ValueError("Envelope can only be classified on a current room trace.")
        calibration = current.get("calibration", {})
        from ai.autonomous_tasks import usable_calibration
        if not usable_calibration(calibration.get("status")) or not calibration.get("mm_per_px"):
            raise ValueError("Envelope can only be classified on a calibrated room trace.")
        reviewer = str(data.get("reviewer", "")).strip()
        if not reviewer:
            raise ValueError("Enter a reviewer name for the envelope classification.")
        declaration_source = str(data.get("declaration_source", "reviewer"))
        if declaration_source not in reviewer_room_geometry.DECLARATION_SOURCES:
            raise ValueError("Envelope declaration source must be reviewer, ai_determined or ai_fallback.")
        ai_run_id = str(data.get("ai_run_id", "")).strip()
        if declaration_source != "reviewer" and not ai_run_id:
            raise ValueError("AI envelope declarations need an AI task run ID.")
        classification = reviewer_room_geometry.validate_envelope_classification(
            data.get("edges"), data.get("roof", "unknown"), len(trace["points_image_px"]) - 1,
        )
        confirmed_edges = data.get("confirmed_edges", [])
        if (not isinstance(confirmed_edges, list) or any(type(index) is not int for index in confirmed_edges)
                or len(set(confirmed_edges)) != len(confirmed_edges)
                or any(index < 0 or index >= len(trace["points_image_px"]) - 1 for index in confirmed_edges)):
            raise ValueError("confirmed_edges must contain unique valid edge indices.")
        confirm_roof = data.get("confirm_roof", False)
        if type(confirm_roof) is not bool:
            raise ValueError("confirm_roof must be true or false.")
        old_edges = {row["index"]: row["boundary"] for row in trace.get("edges", [])}
        new_edges = {row["index"]: row["boundary"] for row in classification["edges"]}
        old_edge_sources = {str(key): value for key, value in trace.get("edge_sources", {}).items()}
        old_roof_source = trace.get("roof_source")
        requested_edge_sources = data.get("edge_sources", {})
        if not isinstance(requested_edge_sources, dict) or any(not str(key).isdigit() or value not in reviewer_room_geometry.DECLARATION_SOURCES for key,value in requested_edge_sources.items()):
            raise ValueError("edge_sources must map valid edge indices to reviewer, ai_determined or ai_fallback.")
        legacy_source = trace.get("declaration_source") or trace.get("envelope_declaration_source") or ("reviewer" if trace.get("envelope_reviewer") else "")
        legacy_default = legacy_source or ("reviewer" if trace.get("envelope_reviewer") else "")
        for index, boundary in old_edges.items():
            if boundary != "unknown" and legacy_default:
                old_edge_sources.setdefault(str(index), legacy_default)
        if trace.get("roof", "unknown") != "unknown" and not old_roof_source:
            old_roof_source = legacy_default or None
        if declaration_source != "reviewer":
            for index, boundary in old_edges.items():
                if boundary != "unknown" and old_edge_sources.get(str(index)) == "reviewer":
                    new_edges[index] = boundary
                elif new_edges[index] == "unknown" and boundary != "unknown":
                    new_edges[index] = boundary
            roof = classification["roof"]
            if old_roof_source == "reviewer" and trace.get("roof") != "unknown":
                roof = trace["roof"]
            elif roof == "unknown" and trace.get("roof", "unknown") != "unknown":
                roof = trace["roof"]
        else:
            roof = classification["roof"]
        merged = reviewer_room_geometry.validate_envelope_classification(
            [{"index": index, "boundary": value} for index, value in new_edges.items()], roof,
            len(trace["points_image_px"]) - 1,
        )
        edge_sources = {}
        for index, boundary in new_edges.items():
            if boundary == "unknown":
                continue
            if old_edges.get(index) == boundary and old_edge_sources.get(str(index)):
                if declaration_source != "reviewer" and old_edge_sources.get(str(index)) == "reviewer":
                    edge_sources[str(index)] = "reviewer"
                elif declaration_source == "reviewer" and index in confirmed_edges:
                    edge_sources[str(index)] = "reviewer"
                else:
                    edge_sources[str(index)] = old_edge_sources[str(index)]
            elif declaration_source == "reviewer":
                edge_sources[str(index)] = "reviewer"
            else:
                edge_sources[str(index)] = requested_edge_sources.get(str(index), requested_edge_sources.get(index, declaration_source))
        roof_source = None
        if merged["roof"] != "unknown":
            if trace.get("roof") == merged["roof"] and old_roof_source:
                roof_source = "reviewer" if declaration_source == "reviewer" and confirm_roof else old_roof_source
            elif declaration_source == "reviewer":
                roof_source = "reviewer"
            else:
                roof_source = declaration_source
        merged["edge_sources"] = edge_sources
        if roof_source:
            merged["roof_source"] = roof_source
        room = _known_room(trace.get("room_id"), paths) or trace
        # Validate openings against the edge classifications being saved in
        # this same request. Reviewers need to be able to classify an edge as
        # external and add its opening together, without an intermediate save.
        trace_for_openings = {**trace, **merged}
        openings = _validated_trace_openings(data, trace_for_openings, paths, room, calibration)
        previously_marked_none = set(trace.get("openings_none_edges", []))
        trace.update(merged)
        # A prior "no glazing" declaration is meaningful only while that edge
        # remains an external or enclosed-mall boundary. Drop stale marks
        # before artifact validation when an AI or reviewer reclassifies it.
        valid_no_glazing = {row["index"] for row in trace.get("edges", [])
                            if row.get("boundary") in {"external", "mall"}}
        opening_edges = {row["edge_index"] for row in openings}
        requested_none = data.get("openings_none_edges", trace.get("openings_none_edges", []))
        if not isinstance(requested_none, list):
            raise ValueError("openings_none_edges must be a list of unique valid edge indices.")
        if any(type(index) is not int or index < 0 or index >= len(trace["points_image_px"]) - 1 for index in requested_none):
            raise ValueError("openings_none_edges must contain unique valid edge indices.")
        if len(set(requested_none)) != len(requested_none):
            raise ValueError("openings_none_edges must contain unique valid edge indices.")
        no_glazing = [index for index in requested_none
                      if index in valid_no_glazing and index not in opening_edges]
        if "openings_none_edges" in data:
            invalid_new_marks = [index for index in requested_none
                                 if index not in valid_no_glazing and index not in previously_marked_none]
            if invalid_new_marks:
                raise ValueError("No-glazing marks can only be set on external or mall walls.")
            opening_conflicts = [index for index in requested_none
                                 if index in opening_edges and index not in previously_marked_none]
            if opening_conflicts:
                raise ValueError("A wall with a window cannot also be marked as having no glazing.")
        if no_glazing:
            trace["openings_none_edges"] = no_glazing
        else:
            trace.pop("openings_none_edges", None)
        if isinstance(data.get("boundary_evidence"), list):
            trace["boundary_evidence"] = deepcopy(data["boundary_evidence"])
        trace["openings"] = openings
        trace["envelope_reviewer"] = reviewer
        trace["envelope_declared_at"] = ai_preliminary.now()
        # Geometry provenance belongs to the trace itself. Envelope decisions
        # can be AI-derived even when the polygon was drawn by a reviewer (or
        # vice versa), so keep the two provenance records separate.
        if declaration_source == "reviewer":
            trace.pop("envelope_declaration_source", None)
            trace.pop("envelope_ai_run_id", None)
        else:
            trace["envelope_declaration_source"] = declaration_source
            trace["envelope_ai_run_id"] = ai_run_id
        artifact = reviewer_room_geometry.validate_artifact({"records": artifact["records"], "rooms": artifact.get("rooms", []), "page_north": artifact.get("page_north", {})})
    elif action == "add_room":
        artifact = _add_reviewer_room(paths, artifact, data)
    elif action == "remove_room":
        artifact = _remove_reviewer_room(artifact, data)
    elif action == "save":
        room_id, page_number = str(data.get("room_id", "")).strip(), data.get("page")
        room = _known_room(room_id, paths)
        if not room:
            raise ValueError("Room geometry trace references an unknown room.")
        page_context = next((row for row in _page_context(paths, web) if row["page"] == page_number), None)
        vector_page = next((row for row in _vector_pages(paths) if isinstance(row, dict) and row.get("page") == page_number), None)
        if not page_context or not vector_page:
            raise ValueError("Room geometry trace references an unsupported plan page.")
        current_pdf_fp, current_vector_fp = _source_pdf_fingerprint(paths), _page_fp(vector_page)
        if data.get("source_pdf_fingerprint") != current_pdf_fp or data.get("vector_page_fingerprint") != current_vector_fp:
            raise ValueError("The source PDF or vector page changed. Reload the plan before saving the trace.")
        image_width, image_height = page_context.get("image_width_px"), page_context.get("image_height_px")
        if (not page_context.get("preview_matches_vector_coordinates")
                or not isinstance(image_width, (int, float)) or not isinstance(image_height, (int, float))
                or image_width <= 0 or image_height <= 0):
            raise ValueError("A matching full-resolution plan image and image dimensions are required before saving a room trace.")
        points = data.get("points_image_px")
        snapped = data.get("snapped_line_ids")
        # Schema validation provides specific shape, area, and crossing errors.
        if not isinstance(points, list) or not isinstance(snapped, list):
            raise ValueError("Room boundary points and per-vertex snap references are required.")
        if not all(reviewer_room_geometry.valid_point(point) for point in points):
            raise ValueError("Room boundary points must be finite image-pixel coordinate pairs.")
        if len(snapped) != len(points):
            raise ValueError("Each room-boundary vertex needs a snapped line ID or null.")
        _validate_snaps(points, snapped, vector_page)
        if any(point[0] < 0 or point[1] < 0 or point[0] > image_width or point[1] > image_height for point in points):
            raise ValueError("Room boundary vertices must stay inside the rendered page image.")
        dimension_points = data.get("dimension_points_image_px")
        if not isinstance(dimension_points, list) or len(dimension_points) != 2:
            raise ValueError("Choose both ends of one printed dimension before saving."
                             + (" Services plans often have none. " + ARCHITECTURAL_SET_ADVICE
                                if page_context.get("fallback_plan") else ""))
        dimension_value = data.get("dimension_value_mm")
        if not isinstance(dimension_value, (int, float)) or not math.isfinite(dimension_value) or dimension_value <= 0:
            raise ValueError("Enter the printed dimension as a positive value in millimetres.")
        second = None
        second_points, second_value = data.get("second_dimension_points_image_px"), data.get("second_dimension_value_mm")
        if second_points or second_value:
            second = {"points_image_px": second_points, "value_mm": second_value}
        calibration = reviewer_room_geometry.calibration(
            dimension_points, dimension_value, page_context.get("scale_denominator"),
            page_context.get("image_px_per_pt"), second_dimension=second,
        )
        record = {"trace_id": "room_trace_" + fingerprint([room_id, page_number])[:20],
                  "room_id": room_id, "room_label": room["label"], "level_name": room.get("level_name", ""),
                  "page": page_number, "points_image_px": points, "snapped_line_ids": snapped,
                  "calibration": calibration, "reviewer": str(data.get("reviewer", "")).strip(),
                  "note": str(data.get("note", "")).strip(), "status": "geometry_proposed",
                  "edges": [{"index": index, "boundary": "unknown"} for index in range(len(points) - 1)],
                  "created_at": ai_preliminary.now(),
                  "source_fingerprints": {"source_pdf": current_pdf_fp, "vector_page": current_vector_fp}}
        previous = next((row for row in artifact["records"] if row.get("trace_id") == record["trace_id"]), None)
        kept_walls, dropped_openings, reset_edges = [], [], list(range(len(points) - 1))
        if previous:
            matches = _matched_trace_edges(previous, record)
            previous_edges = {row["index"]: row["boundary"] for row in previous.get("edges", [])}
            previous_sources = previous.get("edge_sources", {})
            new_sources = {}
            for new_index, old_index in matches.items():
                boundary = previous_edges.get(old_index, "unknown")
                if boundary != "unknown":
                    record["edges"][new_index]["boundary"] = boundary
                    source = previous_sources.get(str(old_index))
                    if source:
                        new_sources[str(new_index)] = source
                    kept_walls.append({"edge_index": new_index, "previous_edge_index": old_index,
                                       "boundary": boundary})
            if new_sources:
                record["edge_sources"] = new_sources
            reset_edges = [index for index in range(len(points) - 1) if index not in matches]

            previous_openings = previous.get("openings", [])
            carried_openings = []
            for opening in previous_openings:
                old_index = opening.get("edge_index")
                new_index = next((index for index, old in matches.items() if old == old_index), None)
                if new_index is None:
                    dropped_openings.append({"opening_id": opening.get("opening_id", ""),
                                             "reason": "The wall did not match the redrawn trace."})
                    continue
                candidate = {**opening, "edge_index": new_index}
                try:
                    carried_openings = _validated_trace_openings(
                        {"openings": [*carried_openings, candidate]}, record, paths, room, calibration)
                except ValueError as error:
                    dropped_openings.append({"opening_id": opening.get("opening_id", ""),
                                             "reason": str(error)})
            record["openings"] = carried_openings

            previous_none = set(previous.get("openings_none_edges", []))
            carried_none = [new_index for new_index, old_index in matches.items()
                            if old_index in previous_none
                            and record["edges"][new_index]["boundary"] in {"external", "mall"}
                            and all(row["edge_index"] != new_index for row in carried_openings)]
            if carried_none:
                record["openings_none_edges"] = sorted(carried_none)

            old_evidence = {row.get("index"): row for row in previous.get("boundary_evidence", [])
                            if isinstance(row, dict)}
            carried_evidence = [{**deepcopy(old_evidence[old_index]), "index": new_index}
                                for new_index, old_index in matches.items() if old_index in old_evidence]
            if carried_evidence:
                record["boundary_evidence"] = carried_evidence

            for key in ("roof", "roof_source", "envelope_reviewer", "envelope_declared_at",
                        "envelope_declaration_source", "envelope_ai_run_id"):
                if key in previous:
                    record[key] = deepcopy(previous[key])
            trace_save_update = {
                "kept_walls": kept_walls,
                "reset_edge_indices": reset_edges,
                "roof_kept": previous.get("roof", "unknown") != "unknown",
                "dropped_openings": dropped_openings,
            }
        if page_context.get("fallback_plan"):
            # Traced over a services plan because the set has no architectural
            # plan; keep that visible wherever the trace is used.
            record["fallback_plan"] = True
            record["fallback_reason"] = page_context.get("fallback_reason", FALLBACK_TRACE_REASON)
        if not record["reviewer"]:
            raise ValueError("Enter your name or initials as the trace reviewer.")
        new_records = [row for row in artifact["records"] if not (
            row.get("room_id") == room_id and (row.get("page") == page_number or
            (row.get("declaration_source") in {"ai_determined", "ai_fallback"} and row.get("ai_run_id"))))]
        new_records.append(record)
        artifact = reviewer_room_geometry.validate_artifact({"records": new_records, "rooms": artifact.get("rooms", []), "page_north": artifact.get("page_north", {})})
    else:
        raise ValueError("Room geometry action must be save, delete, declare_north, classify_envelope, add_room or remove_room.")
    _atomic_json(paths["artifact"], artifact)
    from backend import calculation_extraction_service, productization
    productization.record_change_if_fingerprint_changed(
        paths["root"], action="reviewer_room_geometry_" + action, target=paths["artifact"].name,
        previous_fingerprint=previous_fingerprint, new_fingerprint=artifact.get("fingerprint", ""),
        affected_ids=[data.get("room_id", data.get("trace_id", data.get("page", "")))],
    )
    if action in {"add_room", "remove_room"}:
        _sync_room_use(web, project, action, data, artifact)
    project["reviewer_room_geometry"] = str(paths["artifact"])
    project["updated_at"] = ai_preliminary.now()
    web.update_project(project)
    if _defer_evidence_rebuild:
        return {"reviewer_room_geometry": artifact}
    task_refresh_error = None
    if action in {"save", "delete"}:
        try:
            from backend import autonomous_tasks_service, job_service, page_analysis_cache
            with page_analysis_cache.operation(paths["root"],
                    code_fingerprint=autonomous_tasks_service._page_analysis_code_fingerprint()):
                autonomous_tasks_service._refresh_geometry_tasks(paths["root"], room_id=affected_room_id,
                                                                  page_number=affected_page)
                job_service.apply_roof_answer(web, project, defer_evidence_rebuild=True)
        except Exception as error:  # task refresh is best-effort after a valid trace write
            logger.exception("Could not refresh geometry tasks after trace %s", action)
            task_refresh_error = str(error)
    evidence_result = calculation_extraction_service.post(web, project, {"action": "build"})
    result = _response(web, project)
    result["calculation_input_evidence"] = evidence_result.get("calculation_input_evidence", {})
    result["geometry_resolution"] = evidence_result.get("geometry_resolution", {})
    if action == "save" and trace_save_update is not None:
        result["trace_save_update"] = trace_save_update
    if task_refresh_error is not None:
        result["task_refresh_error"] = task_refresh_error
    return result
