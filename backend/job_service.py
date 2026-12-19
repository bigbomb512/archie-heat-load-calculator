"""Job workspace backend: job setup, typed room areas and one status call for the tab rail.

The job workspace (frontend/js/job/) shows one step at a time. This module
gives it what the rail and header need in a single request, so opening a job
does not load every artifact:

- job_setup.json: what the contractor tells us up front (job name, site address,
  building type, what is above the tenancy);
- room_area_overrides.json: areas typed by a person ("Edited by you"); they beat
  AI and traced areas (user decision 2026-10-06) and are read by
  reviewer_room_geometry_service.current_traced_areas;
- room_height_overrides.json: ceiling heights typed by a person; applied as
  contractor overrides when the ceiling heights are resolved (with_typed_heights);
- status(): per-tab state (done / check / needed / working) and the header total.
"""

from datetime import datetime, timezone
import math
import json
import threading
from pathlib import Path

BUILDING_TYPES = {"food_tenancy": "Food tenancy (café, restaurant)", "retail": "Retail shop", "office": "Office",
                  "medical": "Medical / consulting", "other": "Other"}
ABOVE_CHOICES = {"roof": "The roof", "floor": "Another floor or tenancy", "not_sure": "Not sure", "": ""}
ROOF_ANSWER = {"roof": "roof_directly_above", "floor": "floor_tenancy_above", "not_sure": "not_sure"}
MAX_AREA_M2 = 20000.0
HEIGHT_RANGE_MM = (1800.0, 15000.0)
TYPED_HEIGHT_REVIEWER = "Entered in the job workspace"
TYPED_HEIGHT_NOTE = "Ceiling height entered in the job workspace."


def _now():
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _read(path, default):
    path = Path(path)
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def _write(path, value):
    path = Path(path)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(path)


def _root(project):
    return Path(project["review_dir"])


# ---------------------------------------------------------------- job setup
def job_setup(project):
    setup = _read(_root(project) / "job_setup.json", {})
    return setup if isinstance(setup, dict) else {}


def _weather_choice(root, setup, address):
    """The weather location the job uses (chosen on the Project tab), the listed locations to choose from (the
    imported handbook table; empty when it isn't imported on this computer) and a suggestion from the site."""
    from ai import design_weather
    table = design_weather.load_table()
    from backend import weather_pick_service
    site = _read(root / "site_location_resolution.json", {})
    picked, note = weather_pick_service.effective(root)
    ai_pick = picked if note else ""
    # How far the AI's pick is from the site: only for a confirmed site position, as in design_weather.for_site.
    position = site.get("location") if isinstance(site.get("location"), dict) else {}
    distance = None
    if table and ai_pick in design_weather.LOCATIONS and site.get("confirmed_address") and \
            position.get("latitude_deg") is not None and position.get("longitude_deg") is not None:
        latitude, longitude, _state = design_weather.LOCATIONS[ai_pick]
        try:
            distance = round(design_weather.distance_km(float(position["latitude_deg"]), float(position["longitude_deg"]),
                                                        latitude, longitude))
        except (TypeError, ValueError):
            distance = None
    return {"weather_location": setup.get("weather_location", ""),
            "weather_locations": sorted((table or {}).get("locations") or {}),
            # The AI's pick (used by Phase 1 until someone chooses) comes before the address-only suggestion.
            "weather_ai_pick": ai_pick if table else "",
            "weather_ai_distance_km": distance,
            "weather_ai_far": distance is not None and distance > design_weather.FAR_KM,
            "weather_ai_why": _read(root / weather_pick_service.PICK_FILE, {}).get("why", "") if ai_pick else "",
            "weather_suggestion": (ai_pick or design_weather.suggested_location(address, site if site.get("confirmed_address") else None, table))
            if table else ""}


def save_job_setup(project, data):
    current = job_setup(project)
    updated = dict(current)
    for key, limit in (("name", 160), ("address", 300)):
        if key in data:
            updated[key] = " ".join(str(data.get(key) or "").split())[:limit]
    # "Confirm site" on Review marks the address as the user's own; a different address needs confirming again. Only
    # the review list reads the mark (result_status_service): the calculation's site basis is unchanged.
    if data.get("address_confirmed") is True:
        updated["address_confirmed"] = bool(updated.get("address"))
    elif "address" in data and updated.get("address") != current.get("address"):
        updated["address_confirmed"] = False
    if "building_type" in data:
        value = str(data.get("building_type") or "")
        if value and value not in BUILDING_TYPES:
            raise ValueError("Choose a building type from the list.")
        updated["building_type"] = value
    if "weather_location" in data:
        from ai import design_weather
        value = design_weather.canonical(data.get("weather_location")) if str(data.get("weather_location") or "").strip() else ""
        if str(data.get("weather_location") or "").strip() and not value:
            raise ValueError("Choose a weather location from the list.")
        updated["weather_location"] = value
    if "above" in data:
        value = str(data.get("above") or "")
        if value not in ABOVE_CHOICES:
            raise ValueError("Choose what is above the tenancy: the roof, another floor, or not sure.")
        updated["above"] = value
    updated["updated_by"] = " ".join(str(data.get("edited_by") or current.get("updated_by") or "").split())[:80]
    updated["updated_at"] = _now()
    _write(_root(project) / "job_setup.json", updated)
    return updated


def house_above(root):
    """{"dwelling": bool, "above_summary": text} for the job facts. "Above the tenancy" is a shop question; in a house
    what is over each room follows from its level (the top storey under the roof, each lower storey under the storey
    above: ai_preliminary_service._house_level_roof), so the facts say that instead. Empty summary when no level is
    named yet; {"dwelling": False} for any other building, which keeps the tenancy question."""
    from ai import house_envelope
    from backend import house_windows_service
    try:
        dwelling = house_windows_service.is_dwelling(root)
    except (OSError, ValueError, TypeError, KeyError):
        dwelling = False
    if not dwelling:
        return {"dwelling": False}
    use = _read(Path(root) / "room_use_resolution.json", {})
    levels = {}
    for row in (use.get("records") or []) if isinstance(use, dict) else []:
        rank = house_envelope.level_rank((row or {}).get("level_name")) if isinstance(row, dict) else None
        if rank is not None:
            levels.setdefault(rank, str(row["level_name"]))
    if not levels:
        return {"dwelling": True, "above_summary": ""}
    order = sorted(levels, reverse=True)
    parts = [f"Roof above: {levels[order[0]]} rooms"]
    parts += [f"{levels[lower]} under the {levels[upper]}" for upper, lower in zip(order, order[1:])]
    return {"dwelling": True, "above_summary": "; ".join(parts) + "."}


def apply_roof_answer(web, project, *, defer_evidence_rebuild=False):
    """Answer every open roof question with the job-level answer (one answer per tenancy, not per room)."""
    from backend import autonomous_tasks_service, house_windows_service
    if house_windows_service.is_dwelling(_root(project)):
        return 0        # a house's levels decide what is over each room; the tenancy answer never applies to it
    above = job_setup(project).get("above", "")
    answer = ROOF_ANSWER.get(above)
    if not answer:
        return 0
    answered = 0
    changed_envelope = False
    for record in autonomous_tasks_service._all_current(_root(project)):
        if record.get("task") == "P5_roof" and record.get("status") == "needs_contractor_answer":
            autonomous_tasks_service.post(web, project, {"action": "answer_roof", "task": "P5_roof",
                                                         "target": record.get("target"), "answer": answer},
                                           defer_evidence_rebuild=True)
            answered += 1
            changed_envelope = changed_envelope or above != "not_sure"
    # P5 applies the same job-level answer to rooms waiting on a contractor.
    # Also complete current hand traces, without replacing any reviewer decision.
    if above in {"roof", "floor"}:
        from backend import reviewer_room_geometry_service
        root = _root(project)
        artifact = _read(root / "reviewer_room_geometry.json", {})
        records = artifact.get("records", []) if isinstance(artifact, dict) else []
        for trace in reviewer_room_geometry_service.current_records(
                reviewer_room_geometry_service._paths(project), artifact):
            if trace.get("roof", "unknown") != "unknown":
                continue
            if trace.get("roof_source") == "reviewer":
                continue
            reviewer_room_geometry_service.post(web, project, {
                "action": "classify_envelope", "trace_id": trace["trace_id"],
                "edges": trace.get("edges", []), "roof": "exposed" if above == "roof" else "not_exposed",
                "openings": trace.get("openings", []),
                "openings_none_edges": trace.get("openings_none_edges", []),
                "reviewer": "Answered on the Project tab", "confirm_roof": True,
            }, _defer_evidence_rebuild=True)
            answered += 1
            changed_envelope = True
    if changed_envelope and not defer_evidence_rebuild:
        # The answer can update several parts. Rebuild shared geometry evidence once
        # after every trace has the new roof value.
        from backend import calculation_extraction_service
        calculation_extraction_service.post(web, project, {"action": "build"})
    return answered


# ---------------------------------------------------------------- typed room areas
def area_overrides(root):
    data = _read(Path(root) / "room_area_overrides.json", {})
    rows = data.get("overrides", []) if isinstance(data, dict) else []
    return [row for row in rows if isinstance(row, dict) and row.get("room_id")]


def save_area_override(project, data):
    """Set or clear (area_m2 null) the typed area of a room (found on the drawings or added in the workspace)."""
    from ai.room_use_resolution import room_identity
    label = " ".join(str(data.get("label") or "").split())[:80]
    level = " ".join(str(data.get("level_name") or "Unassigned level").split())[:80] or "Unassigned level"
    room_id = str(data.get("room_id") or "") or (room_identity(label, level) if label else "")
    if not room_id:
        raise ValueError("Give the room a name.")
    area = data.get("area_m2")
    if area is not None:
        if type(area) not in (int, float) or not 0 < float(area) <= MAX_AREA_M2:
            raise ValueError("Enter the room area in m², between 0 and 20,000.")
        area = round(float(area), 2)
    root = _root(project)
    rows = [row for row in area_overrides(root) if row.get("room_id") != room_id]
    previous = next((row for row in area_overrides(root) if row.get("room_id") == room_id), {})
    if area is not None:
        rows.append({"room_id": room_id, "room_label": label or previous.get("room_label", ""), "level_name": level,
                     "area_m2": area,
                     "edited_by": " ".join(str(data.get("edited_by") or "").split())[:80], "edited_at": _now()})
    _write(root / "room_area_overrides.json", {"schema_version": 1, "overrides": rows})
    return {"room_id": room_id, "area_m2": area, "overrides": rows}


# ---------------------------------------------------------------- typed ceiling heights
def height_overrides(root):
    data = _read(Path(root) / "room_height_overrides.json", {})
    rows = data.get("overrides", []) if isinstance(data, dict) else []
    return [row for row in rows if isinstance(row, dict) and row.get("room_id")]


def save_height_override(project, data):
    """Set or clear (ceiling_height_mm null) the typed ceiling height of a room, by its name and level.

    Stored under the ceiling resolver's room identity ("room:<level>:<name>"), which differs from the
    room list's key ("room-use:..."); room_key keeps the latter for the workspace.
    """
    from ai.ceiling_volume_resolution import room_identity
    label = " ".join(str(data.get("label") or "").split())[:80]
    level = " ".join(str(data.get("level_name") or "Unassigned level").split())[:80] or "Unassigned level"
    if not label:
        raise ValueError("Choose the room.")
    room_id = room_identity(label, level)
    height = data.get("ceiling_height_mm")
    if height is not None:
        if type(height) not in (int, float) or not HEIGHT_RANGE_MM[0] <= float(height) <= HEIGHT_RANGE_MM[1]:
            raise ValueError("Enter the ceiling height in metres, between 1.8 and 15.")
        height = round(float(height))
    root = _root(project)
    rows = [row for row in height_overrides(root) if row.get("room_id") != room_id]
    if height is not None:
        rows.append({"room_id": room_id, "room_key": str(data.get("room_key") or "")[:200], "room_label": label,
                     "level_name": level, "ceiling_height_mm": height,
                     "edited_by": " ".join(str(data.get("edited_by") or "").split())[:80], "edited_at": _now()})
    _write(root / "room_height_overrides.json", {"schema_version": 1, "overrides": rows})
    return {"room_id": room_id, "ceiling_height_mm": height, "overrides": rows}


def with_typed_heights(existing, root):
    """The previous ceiling artifact with typed heights as contractor overrides, for the ceiling resolver.

    A typed height replaces an earlier override for that room. Rooms the resolver no longer lists are
    dropped afterwards by drop_typed_height_stubs, so a typed height never leaves a half-empty record.
    """
    typed = {row["room_id"]: row for row in height_overrides(root)}
    base = dict(existing) if isinstance(existing, dict) else {}
    records = [dict(row) for row in base.get("records", []) if isinstance(row, dict)]
    # A typed height that has since been cleared leaves its override behind in the last artifact: drop it, so the
    # drawing's (or the default) height comes back. Overrides from anywhere else stay.
    cleared = [row for row in records if row.get("room_id") not in typed and _from_typed_height(row.get("override"))]
    if not typed and not cleared:
        return existing
    for row in cleared:
        row.pop("override", None)
    known = {row.get("room_id") for row in records}
    records += [{"room_id": room_id, "typed_height_stub": True} for room_id in typed if room_id not in known]
    for row in records:
        if row.get("room_id") in typed:
            entry = typed[row["room_id"]]
            row["override"] = {"height_mm": float(entry["ceiling_height_mm"]), "reviewer": entry.get("edited_by") or TYPED_HEIGHT_REVIEWER,
                               "note": TYPED_HEIGHT_NOTE, "updated_at": entry.get("edited_at", "")}
    base["records"] = records
    return base


def _from_typed_height(override):
    return isinstance(override, dict) and override.get("note") == TYPED_HEIGHT_NOTE


def drop_typed_height_stubs(artifact):
    """Remove typed heights for rooms the resolver no longer lists, then restate status and fingerprint as resolve does."""
    from ai import ceiling_volume_resolution
    records = [row for row in artifact.get("records", []) if not row.get("typed_height_stub")]
    if len(records) == len(artifact.get("records", [])):
        return artifact
    result = {key: value for key, value in artifact.items() if key not in {"fingerprint", "stale_reasons"}}
    result["records"] = records
    result["status"] = ("needs_review" if any(row["status"] in {"conflict", "needs_review", "stale"} for row in records)
                        else "draft_ready" if records else "needs_review")
    retained = [row for row in records if row.get("status") == "stale"]
    if retained:
        result["stale_reasons"] = [f"{len(retained)} room(s) no longer appear in the current proposal; "
                                   "saved ceiling overrides were retained for review."]
    result["fingerprint"] = ceiling_volume_resolution.fingerprint(result)
    return result


# ---------------------------------------------------------------- status for the rail
def traced_rooms(root):
    """Area of each room traced on a plan, from the saved outline and its printed-dimension scale.

    Cheap enough for the status call (no evidence rebuild); the calculation itself uses the
    geometry proofs, which are rebuilt when a trace is saved.
    """
    data = _read(Path(root) / "reviewer_room_geometry.json", {})
    rooms = {}
    for row in data.get("records", []) if isinstance(data, dict) else []:
        if not isinstance(row, dict) or not row.get("room_id"):
            continue
        calibration = row.get("calibration") if isinstance(row.get("calibration"), dict) else {}
        points = row.get("points_image_px") or []
        scale = calibration.get("mm_per_px")
        from ai.autonomous_tasks import usable_calibration
        if not usable_calibration(calibration.get("status")) or not isinstance(scale, (int, float)) or len(points) < 4:
            continue
        try:
            twice = sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(points, points[1:]))
        except (TypeError, IndexError):
            continue
        area = abs(twice) / 2 * scale * scale / 1e6
        if area <= 0:
            continue
        room = rooms.setdefault(row["room_id"], {"area_m2": 0.0, "pages": [], "source": "traced"})
        room["area_m2"] = round(room["area_m2"] + area, 2)
        room["pages"].append(row.get("page"))
        if row.get("declaration_source") in {"ai_determined", "ai_fallback"}:
            room["source"] = "ai_determined"
    return rooms


def edge_length_m(record, index):
    """A traced wall's length as drawn: the outline edge times the page scale, in metres (None when it can't be told)."""
    points = record.get("points_image_px") or []
    calibration = record.get("calibration") if isinstance(record.get("calibration"), dict) else {}
    try:
        if type(index) is not int or not 0 <= index < len(points) - 1:
            return None
        return math.hypot(points[index + 1][0] - points[index][0],
                          points[index + 1][1] - points[index][1]) * float(calibration.get("mm_per_px")) / 1000
    except (TypeError, ValueError, IndexError):
        return None


def envelope_rooms(root):
    """Read current envelope decisions directly from the geometry artifact."""
    from backend import quick_fix_service
    typed = quick_fix_service.read(root)
    artifact = _read(Path(root) / "reviewer_room_geometry.json", {})
    current = artifact.get("records", []) if isinstance(artifact, dict) else []
    rooms = {}
    for row in current:
        room_id = row.get("room_id")
        if not room_id:
            continue
        points = row.get("points_image_px") or []
        edges = []
        for edge in row.get("edges", []):
            index = edge.get("index")
            if type(index) is not int or index + 1 >= len(points):
                continue
            length = edge_length_m(row, index)
            typed_length = (typed["wall_lengths"].get(quick_fix_service.wall_key(row.get("trace_id"), index)) or {}).get("length_m")
            source = (row.get("edge_sources", {}).get(str(index)) or row.get("envelope_declaration_source")
                      or row.get("declaration_source") or "")
            edges.append({"trace_id": row.get("trace_id"), "page": row.get("page"), "index": index,
                          "boundary": edge.get("boundary", "unknown"),
                          "length_m": round(length, 3) if length is not None else None, "source": source,
                          **({"typed_length_m": typed_length} if typed_length is not None else {})})
        source = row.get("roof_source") or row.get("envelope_declaration_source") or row.get("declaration_source") or ""
        room = rooms.setdefault(room_id, {"traces": [], "edges": [], "openings": [], "no_glazing_edges": [],
                                           "roof": "unknown", "roof_source": ""})
        room["traces"].append({"trace_id": row.get("trace_id"), "page": row.get("page"),
                               "ai_quality_label": row.get("ai_quality_label", ""),
                               "edge_sources": row.get("edge_sources", {}),
                               "roof_source": row.get("roof_source", "")})
        room["edges"].extend(edges)
        room["openings"].extend([{**opening, "trace_id": row.get("trace_id"), "page": row.get("page"),
                                  "source": opening.get("source") or row.get("envelope_declaration_source")
                                  or row.get("declaration_source", ""),
                                  # A size typed on the Rooms step (quick_fix_service.apply_sizes), shown with the drawn one.
                                  **({"typed_size": typed["window_sizes"][opening.get("opening_id")]}
                                     if opening.get("opening_id") in typed["window_sizes"] else {})}
                                 for opening in row.get("openings", [])])
        room["no_glazing_edges"].extend({"trace_id": row.get("trace_id"), "index": index}
                                        for index in row.get("openings_none_edges", []))
        if row.get("roof", "unknown") != "unknown":
            room["roof"], room["roof_source"] = row["roof"], source
    for room in rooms.values():
        room["has_outline"] = bool(room["traces"])
        room["window_count"] = len(room["openings"])
        room["below_accuracy_bar"] = any(
            "below accuracy bar" in str(trace.get("ai_quality_label", "")).lower()
            or any(source == "ai_fallback" for source in trace.get("edge_sources", {}).values())
            or trace.get("roof_source") == "ai_fallback"
            for trace in room["traces"])
    return rooms


def _typed_since_result(root):
    """True when a typed area or height, or a room trace, was saved after the last result (the next Calculate uses it)."""
    report = root / "hourly_ai_preliminary_load_report.json"
    if not report.exists():
        return False
    typed = [root / "room_area_overrides.json", root / "room_height_overrides.json", root / "reviewer_room_geometry.json"]
    return any(path.exists() and path.stat().st_mtime > report.stat().st_mtime for path in typed)


AREA_STEPS = {"P0_dimensions", "P0_wall_styles", "P0_room_names", "P0_room_outlines", "P0_unnamed_space", "P0_tenancy_outline", "P0_outline_corners", "S1_printed_areas", "P0_room_sizes"}


def _areas_still_being_found(tasks):
    """Whether an AI area step is still to answer (a step is answered at most twice before it gives up)."""
    return any(row.get("task") in AREA_STEPS and row.get("status") == "waiting_for_reply"
               and len(row.get("reply_attempts") or []) < 2 for row in tasks)


def open_information_needs(root):
    """How many questions on the current "What we need to find" list are still open for the operators.

    This is the list Operating loads asks; an item is closed once it is answered, accepted or rejected.
    The draft's low-confidence review queue is not counted: the AI resolves those values itself.
    """
    manifest = _read(root / "skill_workflow_run.json", {})
    run_id = manifest.get("run_id") if isinstance(manifest, dict) else None
    if not run_id:
        return 0
    proposal = _read(root / "skill_workflow_runs" / str(run_id) / "proposals" / "information_needs.json", {})
    fields = proposal.get("proposal_fields") if isinstance(proposal, dict) else {}
    needs = (fields or {}).get("needs") if isinstance(fields, dict) else None
    needs = needs if isinstance(needs, list) else ([needs] if needs else [])
    decisions = _read(root / "skill_review_decisions.json", {}).get("decisions", {})
    answers = _read(root / "information_answers.json", {}).get("answers", {})
    decisions = decisions if isinstance(decisions, dict) else {}
    answers = answers if isinstance(answers, dict) else {}
    open_count = 0
    for index, _need in enumerate(needs):
        finding_id = f"information_needs:needs:{index}"
        decision = decisions.get(finding_id) if isinstance(decisions.get(finding_id), dict) else {}
        if finding_id in answers or decision.get("status") in {"accepted", "rejected"}:
            continue
        open_count += 1
    return open_count


def status(web, project):
    """Header facts, the job's stage (job_progress.milestones) and the room facts the job screens show."""
    from backend import ai_preliminary_service, autonomous_tasks_service, job_progress
    root = _root(project)
    setup = job_setup(project)
    tasks = autonomous_tasks_service._all_current(root)
    progress = autonomous_tasks_service._task_progress(root)

    site_task = next((row for row in tasks if row.get("task") == "P1_site" and row.get("applied_value")), None)
    found_site = (site_task or {}).get("applied_value", {}).get("site_text", "") if site_task else ""
    address = setup.get("address") or ""
    confirmed = bool(project.get("reasoning_packet"))

    model = ai_preliminary_service.get(web, project, "workspace", check_freshness=True) if confirmed else {}
    scope = model.get("room_scope") or {}
    overrides = area_overrides(root)
    typed = {row["room_id"]: row for row in overrides}
    # Typed areas count straight away; the draft model picks them up when Calculate rebuilds it.
    traced = traced_rooms(root)
    candidates = [dict(row, area_m2=typed[row.get("key")]["area_m2"], area_origin="edited", include=True)
                  if row.get("key") in typed else
                  dict(row, area_m2=traced[row.get("key")]["area_m2"], area_origin="reviewer_traced"
                       if traced[row.get("key")]["source"] == "traced" else "ai_determined", include=True)
                  if row.get("key") in traced else row for row in (scope.get("candidates") or [])]
    known = {row.get("key") for row in candidates}
    # Rooms added in the workspace have a typed area before the next Calculate rebuilds the model.
    candidates += [{"key": row["room_id"], "label": row.get("room_label", ""), "level": row.get("level_name", ""), "area_m2": row["area_m2"],
                    "area_origin": "edited", "include": True, "status": "added"}
                   for row in overrides if row["room_id"] not in known]
    included = [row for row in candidates if row.get("include")]
    with_area = [row for row in included if row.get("area_m2") is not None]

    report = model.get("hourly_ai_preliminary_load_report") or {}
    peak = report.get("included_scope_peak") or {}
    total = peak.get("final_design_total_kw", peak.get("design_total_kw"))
    stale = (scope.get("status") != "confirmed" or _typed_since_result(root) or model.get("status") == "stale"
             or model.get("hourly_ai_preliminary_load_report_stale", False))
    base_report = model.get("phase1_base_room_load_report") or {}
    base_coverage = base_report.get("phase1_coverage") if isinstance(base_report.get("phase1_coverage"), dict) else {}
    phase1_complete = bool(base_report and not model.get("phase1_base_room_load_report_stale")
                           and not base_report.get("blocked_reasons") and base_coverage.get("complete") is True)
    progress_facts = job_progress.milestones(
        drawings_confirmed=confirmed, checks=progress, phase1_complete=phase1_complete,
        result_exists=total is not None, result_stale=stale,
        rooms=[(row.get("area_m2") is None, row.get("status") == "needs_use") for row in candidates],
        areas_still_being_found=_areas_still_being_found(tasks), open_needs=open_information_needs(root))

    # Ceiling height per room-list key: typed first, otherwise the last resolved height (drawing or default).
    from ai.ceiling_volume_resolution import room_identity as ceiling_identity
    typed_heights = {row["room_id"]: row for row in height_overrides(root)}
    ceiling = _read(root / "ceiling_volume_resolution.json", {})
    resolved = {row["room_id"]: row for row in (ceiling.get("records", []) if isinstance(ceiling, dict) else [])
                if isinstance(row, dict) and row.get("room_id") and row.get("ceiling_height_mm") is not None}
    room_heights = {}
    for row in candidates:
        cid = ceiling_identity(row.get("label", ""), row.get("level") or "Unassigned level")
        if cid in typed_heights:
            room_heights[row.get("key")] = {"ceiling_height_mm": typed_heights[cid]["ceiling_height_mm"], "origin": "edited"}
        elif cid in resolved:
            room_heights[row.get("key")] = {"ceiling_height_mm": resolved[cid]["ceiling_height_mm"],
                                            "origin": resolved[cid].get("origin", "")}
    return {
        "id": project["id"],
        "name": setup.get("name") or str(project.get("name") or "").removesuffix(".pdf"),
        "address": address, "found_site": found_site,
        "building_type": setup.get("building_type", ""), "above": setup.get("above", ""),
        **house_above(root),
        **_weather_choice(root, setup, address or found_site),
        **progress_facts,
        "rooms": {"total": len(candidates), "included": len(included), "with_area": len(with_area)},
        "area_overrides": overrides, "room_heights": room_heights,
        "envelope": envelope_rooms(root),
        # The frame shows the Check step only for a job that went through it; an older job has no start_status.
        **({"start_status": project["start_status"]} if "start_status" in project else {}),
    }


_RESULT_FACTS = {}
_RESULT_FACTS_LOCK = threading.Lock()
RESULT_FILES = ("ai_preliminary_input_set.json", "phase1_base_room_load_report.json",
                "hourly_ai_preliminary_load_report.json", "ai_preliminary_model.json")
# The facts are also saved beside the job, so the first jobs list after a server restart doesn't re-read every job's
# large result files (~5 s on 26 jobs). Bump the version whenever the facts below change shape or meaning.
RESULT_FACTS_FILE = "job_list_facts.cache"
RESULT_FACTS_VERSION = 1


def _saved_result_facts(root):
    """The few facts the jobs list needs from a job's large result files, read once per saved version.

    The four files run to megabytes per job; re-reading them for every job made the jobs list take ~1.5 s.
    Only these small facts are kept in memory, keyed on each file's size, modification time and inode.
    """
    version = []
    for name in RESULT_FILES:
        try:
            stat = (root / name).stat()
            version.append((stat.st_mtime_ns, stat.st_size, getattr(stat, "st_ino", 0)))
        except OSError:
            version.append(None)
    key = str(root)
    with _RESULT_FACTS_LOCK:
        hit = _RESULT_FACTS.get(key)
        if hit and hit[0] == version:
            return hit[1]
    saved = _read(root / RESULT_FACTS_FILE, {})
    disk_version = json.loads(json.dumps(version))         # tuples as the saved JSON lists them
    if (isinstance(saved, dict) and saved.get("schema") == RESULT_FACTS_VERSION
            and isinstance(saved.get("facts"), dict)):
        from backend import job_runner
        if job_runner.folder_busy(root):
            return saved["facts"]
        if saved.get("version") == disk_version:
            with _RESULT_FACTS_LOCK:
                _RESULT_FACTS[key] = (version, saved["facts"])
            return saved["facts"]
    input_set, base_report, full_report, model = (_read(root / name, {}) for name in RESULT_FILES)
    input_set, base_report, full_report, model = (value if isinstance(value, dict) else {}
                                                  for value in (input_set, base_report, full_report, model))
    scope = model.get("room_scope") if isinstance(model.get("room_scope"), dict) else {}
    coverage = base_report.get("phase1_coverage") if isinstance(base_report.get("phase1_coverage"), dict) else {}
    facts = {
        "current_fingerprint": input_set.get("input_fingerprint"),
        "base_exists": bool(base_report),
        "base_fingerprint": base_report.get("preliminary_input_set_fingerprint"),
        "phase1_input_fingerprint": input_set.get("phase1_input_fingerprint"),
        "base_phase1_fingerprint": base_report.get("phase1_input_fingerprint"),
        "coverage_complete": coverage.get("complete") is True,
        "base_blocked": bool(base_report.get("blocked_reasons")),
        "full_exists": bool(full_report),
        "full_fingerprint": full_report.get("preliminary_input_set_fingerprint") or full_report.get("input_fingerprint"),
        "full_has_result": bool(full_report.get("included_scope_peak") or full_report.get("scenario_results")),
        "full_catalogue_hash": full_report.get("equipment_catalogue_hash"),
        "candidates": [{"no_area": row.get("area_m2") is None, "needs_use": row.get("status") == "needs_use"}
                       for row in (scope.get("candidates") or []) if isinstance(row, dict)],
    }
    with _RESULT_FACTS_LOCK:
        _RESULT_FACTS[key] = (version, facts)
    try:
        _write(root / RESULT_FACTS_FILE, {"schema": RESULT_FACTS_VERSION, "version": version, "facts": facts})
    except OSError:
        pass                                                # the in-memory copy still serves this server run
    return facts


def project_list_summary(web, project):
    """Return quick job-list facts from saved JSON, without rebuilding model freshness.

    Opening a job still calls :func:`status` for the complete, current answer; both use job_progress.milestones,
    so the list and the job agree on the stage. The jobs page can contain many projects, so it must not perform the
    expensive per-project geometry and input-fingerprint checks before it can render.
    """
    from backend import autonomous_tasks_service, job_progress

    root = _root(project)
    setup = job_setup(project)
    tasks = autonomous_tasks_service._all_current(root)
    site = next((row.get("applied_value", {}).get("site_text", "") for row in tasks
                 if row.get("task") == "P1_site" and isinstance(row.get("applied_value"), dict)), "")
    facts = _saved_result_facts(root)
    current_fingerprint = facts["current_fingerprint"]
    phase1_fingerprint_matches = (facts["base_phase1_fingerprint"] == facts["phase1_input_fingerprint"]
                                  if facts["base_phase1_fingerprint"] else facts["base_fingerprint"] == current_fingerprint)
    phase1_current = bool(facts["base_exists"] and current_fingerprint
                          and phase1_fingerprint_matches
                          and facts["coverage_complete"] and not facts["base_blocked"])
    from ai import equipment_catalogue
    # A change to either equipment workbook makes the saved Phase 2 result out of date.
    catalogue_current = facts["full_catalogue_hash"] == equipment_catalogue.current_hash()
    full_current = bool(catalogue_current and facts["full_exists"] and current_fingerprint and facts["full_fingerprint"] == current_fingerprint
                        and not _typed_since_result(root))
    return {
        "name": setup.get("name") or str(project.get("name") or "").removesuffix(".pdf"),
        "address": setup.get("address", ""),
        "found_site": site,
        **job_progress.milestones(
            drawings_confirmed=bool(project.get("reasoning_packet")),
            checks=autonomous_tasks_service._task_progress(root), phase1_complete=phase1_current,
            result_exists=facts["full_has_result"], result_stale=not full_current,
            rooms=[(row["no_area"], row["needs_use"]) for row in facts["candidates"]],
            areas_still_being_found=_areas_still_being_found(tasks), open_needs=open_information_needs(root)),
    }
