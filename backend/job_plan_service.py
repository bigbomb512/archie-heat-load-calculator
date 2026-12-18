"""Read-only plan and room data for the redesigned job workspace."""

import json
import math
from pathlib import Path

from shapely.geometry import Polygon

from backend import ai_preliminary_service, job_service, reviewer_room_geometry_service


def _read_windows(project):
    try:
        data = json.loads((Path(project["review_dir"]) / "house_windows.json").read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError, KeyError):
        return None
    return data if isinstance(data, dict) else None


def _window_span(row, trace):
    """Where a placed window sits along its wall, as fractions of the edge from its first corner: [start, end].
    Worked out as the window placer does (ai/house_windows.py): centred on the tag's projection onto the edge, its
    scheduled width at the trace's scale, kept inside the edge. None when the trace, edge, tag or scale is unknown."""
    try:
        points = trace["points_image_px"]
        index = int(row["edge_index"])
        (ax, ay), (bx, by) = points[index], points[(index + 1) % len(points)]
        ax, ay, bx, by = float(ax), float(ay), float(bx), float(by)
        tag = row["tag_position"]
        x, y = float(tag["x"]), float(tag["y"])
        edge_m = math.hypot(bx - ax, by - ay) * float(trace["calibration"]["mm_per_px"]) / 1000
        width_m = float(row["width_m"])
    except (KeyError, IndexError, TypeError, ValueError):
        return None
    if not (edge_m > 0 and width_m > 0):
        return None
    dx, dy = bx - ax, by - ay
    fraction = max(0.0, min(1.0, ((x - ax) * dx + (y - ay) * dy) / (dx * dx + dy * dy)))
    width_m = min(width_m, edge_m)
    offset_m = max(0.0, min(edge_m - width_m, fraction * edge_m - width_m / 2))
    return [round(offset_m / edge_m, 4), round((offset_m + width_m) / edge_m, 4)]


def _plan_windows(saved, traces=()):
    """The windows the review desk draws: placed ones on their wall edge at their own position, missing ones at their
    tag where known."""
    by_trace = {row.get("trace_id"): row for row in traces if isinstance(row, dict) and row.get("trace_id")}
    rows = []
    for row in (saved or {}).get("placed") or []:
        tag = row.get("tag_position") or {}
        span = _window_span(row, by_trace.get(row.get("trace_id")))
        rows.append({"mark": row.get("mark"), "page": tag.get("page", row.get("page")), "state": "placed",
                     "trace_id": row.get("trace_id"), "edge_index": row.get("edge_index"),
                     **({"span": span} if span else {}),
                     "tag": {"x": tag["x"], "y": tag["y"]} if "x" in tag and "y" in tag else None})
    for row in [*((saved or {}).get("assigned_without_wall") or []), *((saved or {}).get("unplaced") or [])]:
        if not row.get("mark") or row.get("skipped"):
            continue
        tag = row.get("tag_position") or {}
        rows.append({"mark": row["mark"], "page": row.get("page"), "state": "missing", "trace_id": None,
                     "edge_index": None, "tag": {"x": tag["x"], "y": tag["y"]} if "x" in tag and "y" in tag else None})
    return rows


def _number(value):
    try:
        number = float(value)
        return number if number > 0 else None
    except (TypeError, ValueError):
        return None


def _load_number(value):
    try:
        number = float(value)
        return number if number >= 0 else None
    except (TypeError, ValueError):
        return None


# How an area was found, in the words and line style the plan legend uses:
# solid = measured from the drawing, dashed = assumed (sheet scale only), dotted = estimate.
AREA_BASIS = {
    "typed": ("Typed by you", "solid"),
    "printed": ("Printed on the drawing", "solid"),
    "measured": ("Measured from a printed dimension", "solid"),
    "sheet_scale": ("Measured at the sheet's printed scale only", "dashed"),
    "printed_dimensions": ("Worked out from printed dimensions", "dashed"),
    "ai_outline": ("Measured from the AI's room outline", "dashed"),
    "remainder": ("What is left of the tenancy area", "dotted"),
    "estimate": ("AI estimate from the plan", "dotted"),
}
MEASURED_CALIBRATIONS = {"agreed", "declared_scale_rejected"}


def _area_basis(area_source, calibration_status="", declaration_source=""):
    """One of AREA_BASIS's keys, from the saved area source and, for an outline, its scale check."""
    source = str(area_source or "").casefold()
    if source in {"edited", "typed"}:
        return "typed"
    if source in {"printed_on_drawing", "pdf_evidence"} or source.startswith("printed (") or source == "printed":
        return "printed"
    if "remainder" in source:
        return "remainder"
    if "estimate" in source:
        return "estimate"
    if "printed dimensions" in source:
        return "printed_dimensions"
    if source == "reviewer_traced":
        return "measured"
    if source == "ai_determined" and not calibration_status:
        return "ai_outline"
    if calibration_status in MEASURED_CALIBRATIONS or (declaration_source == "reviewer" and not calibration_status):
        return "measured"
    if calibration_status in {"declared_scale_only", "scale_bar"}:
        return "sheet_scale"
    return "estimate"


def _kind(space_scope):
    if space_scope == "refrigeration_process":
        return "refrigeration"
    if space_scope == "not_a_room":
        return "not_a_room"
    if space_scope == "not_cooled":
        # A house's bathrooms, robes, laundry and garage (set 16, 2026-11-07: shown as "Not calculated yet").
        return "not_cooled"
    return "comfort"


def _room_state(candidate, kind, area, load, areas_still_being_found, phase1_current, final_kw=None,
                cooled_choice=None):
    """Where one room is: sized_separately, left_out, needs_use, finding_area, needs_area, finding_surfaces or done.

    A room the model left out only because it has no area is not "left out": its area is still being found,
    or, once every area step has answered, it is the one thing the operators type.
    """
    if kind == "refrigeration":
        return "sized_separately"
    if kind == "not_a_room":
        return "left_out"
    # Not cooled by the drawings unless the person marked it cooled, or by the person's own "Not a cooled room" (full
    # sample-house run and Codex review, 10 Dec 2026).
    if (kind == "not_cooled" and cooled_choice is not True) or cooled_choice is False:
        return "not_cooled"
    if candidate.get("status") == "needs_use":
        return "needs_use"
    if area is None:
        return "finding_area" if areas_still_being_found else "needs_area"
    if candidate.get("include") is False and candidate.get("status") != "no_area":
        return "left_out"
    # A room in the current full load is counted, even when the building load is out of date: the full run rebuilds
    # out-of-date inputs and calculates only the full load (10 Dec 2026).
    if (load is not None and phase1_current) or final_kw is not None:
        return "done"
    return "finding_surfaces"


def _label_point(points):
    try:
        polygon = Polygon(points)
        if not polygon.is_valid or polygon.area <= 0:
            return None
        # The point deepest inside the room (its pole of inaccessibility), so the name sits in the middle of the
        # floor, not against a wall as an arbitrary inside point can.
        from shapely.ops import polylabel
        size = max(polygon.bounds[2] - polygon.bounds[0], polygon.bounds[3] - polygon.bounds[1])
        point = polylabel(polygon, tolerance=max(size / 200.0, 0.5))
        if not polygon.contains(point):
            point = polygon.representative_point()
        return [round(point.x, 2), round(point.y, 2)]
    except (TypeError, ValueError):
        return None


def get(web, project):
    """Assemble current plan polygons and room facts without changing evidence."""
    # The job status and the plan read the same draft model: it is built once for this request.
    with ai_preliminary_service.one_request():
        return _get(web, project)


def _get(web, project):
    from ai.room_use_resolution import room_identity, load_taxonomy
    from backend import autonomous_tasks_service

    if not project.get("review_dir"):
        # A new upload whose PDF hasn't been read yet: nothing to draw, and the Drawings step is still first.
        name = str(project.get("name") or "").removesuffix(".pdf")
        from backend import job_progress
        status = {"id": project["id"], "name": name, "area_overrides": [], **job_progress.milestones(
            drawings_confirmed=False, checks={}, phase1_complete=False, result_exists=False, result_stale=False,
            rooms=[], areas_still_being_found=False, open_needs=0),
            **({"start_status": project["start_status"]} if "start_status" in project else {})}
        return {"project_id": project["id"], "status": status, "rooms": [], "joined_rooms": [], "outlines": [], "pages": [],
                "rooms_without_outline": [], "area_basis_labels": {key: {"label": label, "line_style": style}
                                                                   for key, (label, style) in AREA_BASIS.items()},
                "phase1_current": False, "phase1_report": {}, "final_report": {}}
    root = Path(project["review_dir"])
    from backend import room_join_service
    joins = room_join_service.read(root)
    join_by_member = {member_id: join for join in joins for member_id in join.get("member_ids", [])}
    from backend import quick_fix_service
    cooled_choices = quick_fix_service.cooled_choices(root)
    status = job_service.status(web, project)
    # The same view job_service.status has just built: one_request() hands back its copy.
    model = ai_preliminary_service.get(web, project, "workspace", check_freshness=True)
    scope = model.get("room_scope") if isinstance(model.get("room_scope"), dict) else {}
    candidates = [row for row in scope.get("candidates", []) if isinstance(row, dict)]
    traces = reviewer_room_geometry_service.current_artifact_input(root).get("records", [])
    pages = reviewer_room_geometry_service._page_context(reviewer_room_geometry_service._paths(project), web)
    page_by_number = {row.get("page"): row for row in pages}
    overrides = {row["room_id"]: row for row in status.get("area_overrides", []) if row.get("room_id")}
    traced_areas = reviewer_room_geometry_service.current_traced_areas(root)
    uses = job_service._read(root / "room_use_resolution.json", {})
    gains = job_service._read(root / "internal_gains_resolution.json", {})
    gains_by_id = {row.get("room_id"): row for row in gains.get("records", []) if isinstance(row, dict)}
    use_by_id = {str(row.get("room_id")): row for row in (uses.get("records") or [])
                 if isinstance(row, dict) and row.get("room_id")} if isinstance(uses, dict) else {}
    areas_still_being_found = job_service._areas_still_being_found(autonomous_tasks_service._all_current(root))

    # A room's Phase 1 load is shown only from a current, unblocked Phase 1 result that included the room;
    # its final load only from a current full result. Anything else would show an old or blocked 0 kW.
    base = model.get("phase1_base_room_load_report") or {}
    phase1_current = bool(base and not model.get("phase1_base_room_load_report_stale")
                          and not base.get("blocked_reasons") and base.get("status") != "blocked")
    included_in_phase1 = set((base.get("phase1_coverage") or {}).get("rooms_included") or [])
    final = model.get("hourly_ai_preliminary_load_report") or {}
    final_current = bool(status.get("results_ready") and not status.get("result_stale"))

    def peaks_by_identity(report):
        """Peaks by the room list's identity where the report records it (a label can repeat on another level), and
        by name for a report from before rooms carried their identity."""
        rows = [row for row in (report.get("room_peaks") or []) if isinstance(row, dict) and row.get("name")]
        result = {room_identity(row.get("name", ""), "Unassigned level"): row for row in rows if not row.get("source_room_id")}
        result.update({str(row["source_room_id"]): row for row in rows if row.get("source_room_id")})
        return result
    phase1_peaks, final_peaks = peaks_by_identity(base), peaks_by_identity(final)

    def area_for(room_id, candidate):
        """(area m², basis key) from a typed area, then the current trace or area record, then the room list."""
        typed = _number(overrides.get(room_id, {}).get("area_m2"))
        if typed is not None:
            return typed, "typed"
        trace = traced_areas.get(room_id, {})
        area = _number(trace.get("area_m2"))
        if area is not None:
            return area, _area_basis(trace.get("area_source"), trace.get("calibration_status"),
                                     trace.get("declaration_source"))
        area = _number(candidate.get("area_m2"))
        if area is not None:
            return area, _area_basis(candidate.get("area_origin") or candidate.get("area_source"))
        return None, ""

    name_counts = {}
    for row in candidates:
        if row.get("key"):
            # Counted by the name lookup's own key, so two spellings of one name count as one name.
            label = room_identity(row.get("label") or str(row.get("key", "")), "Unassigned level")
            name_counts[label] = name_counts.get(label, 0) + 1

    def room_row(room_id, name, level, candidate, source_pages):
        join = join_by_member.get(room_id, {})
        use = use_by_id.get(room_id) or use_by_id.get(join.get("primary_id"), {})
        kind = _kind(use.get("space_scope") or candidate.get("scope"))
        area, basis = area_for(room_id, candidate)
        identity = room_identity(name, "Unassigned level")
        phase1_peak = phase1_peaks.get(room_id) or phase1_peaks.get(identity, {})
        final_peak = final_peaks.get(room_id) or final_peaks.get(identity, {})
        load = (_load_number(phase1_peak.get("design_total_kw"))
                if phase1_current and name in included_in_phase1 else None)
        final_kw = _load_number(final_peak.get("design_total_kw")) if final_current else None
        level = "" if not level or level == "Unassigned level" else level
        return {"room_id": room_id, "name": name, "level": level, "area_m2": area,
                "join_id": join.get("id"), "join_name": join.get("name"),
                "occupancy": (gains_by_id.get(room_id, {}).get("fields") or {}).get("occupancy_count", {}),
                "seating": gains_by_id.get(room_id, {}).get("seating", {}),
                "use": {key: use.get(key) for key in ("taxonomy_id", "taxonomy_label", "rationale", "confidence_band", "classification_origin", "use_assessment")},
                "area_basis": basis, "area_label": AREA_BASIS.get(basis, ("", ""))[0],
                "phase1_kw": load, "final_kw": final_kw,
                "w_m2": round(load * 1000 / area, 1) if load is not None and area else None,
                "final_w_m2": round(final_kw * 1000 / area, 1) if final_kw is not None and area else None,
                "kind": kind, "included": cooled_choices.get(room_id, kind == "comfort" and candidate.get("include") is not False),
                # The person's own answer (True, False, or None if they haven't given one): "not cooled" from a person is
                # not a room the selection left out (10 Dec 2026).
                "cooled_choice": cooled_choices.get(room_id),
                # A full-load figure counts the room only when it is this room's own: matched by its id, or by a name
                # no other room shares (two "Storage" rooms would both match one figure by name).
                "state": _room_state(candidate, kind, area, load, areas_still_being_found, phase1_current,
                                     final_kw if room_id in final_peaks or name_counts.get(identity, 0) == 1 else None,
                                     cooled_choices.get(room_id)),
                "source_pages": source_pages}

    rooms = [room_row(str(row.get("key", "")), row.get("label") or str(row.get("key", "")), row.get("level"),
                      row, row.get("source_pages", [])) for row in candidates if row.get("key")]
    room_by_id = {row["room_id"]: row for row in rooms}
    # Rooms the comfort list leaves out (a coolroom, a freezer) still show on the plan with their area.
    for room_id, use in use_by_id.items():
        if room_id not in room_by_id and use.get("space_scope") in {"refrigeration_process", "not_a_room"}:
            room = room_row(room_id, use.get("original_label") or room_id, use.get("level"), {}, [])
            rooms.append(room)
            room_by_id[room_id] = room

    outlines = []
    for trace in traces:
        room_id = str(trace.get("room_id", ""))
        page_number = trace.get("page")
        points = trace.get("points_image_px") or []
        if not room_id or len(points) < 3:
            continue
        room = room_by_id.get(room_id)
        if room is None:
            room = room_row(room_id, trace.get("room_label") or room_id, trace.get("level_name"), {},
                            [page_number] if isinstance(page_number, int) else [])
            rooms.append(room)
            room_by_id[room_id] = room
        calibration = trace.get("calibration") if isinstance(trace.get("calibration"), dict) else {}
        source = str(trace.get("declaration_source") or "reviewer")
        basis = _area_basis("printed_on_drawing" if trace.get("printed_area_m2") else "",
                            calibration.get("status", ""), source)
        outlines.append({"room_id": room_id, "name": room["name"], "level": room["level"],
                         "join_id": room.get("join_id"), "join_name": room.get("join_name"),
                         "page": page_number, "points": points, "label_point": _label_point(points),
                         "line_style": AREA_BASIS[basis][1], "area_basis": basis,
                         "kind": room["kind"], "state": room["state"], "source": source,
                         "trace_id": trace.get("trace_id"), "_mm_per_px": calibration.get("mm_per_px")})
    saved_windows = _read_windows(project)
    _tidy_outlines(outlines, saved_windows)

    outlined = {row["room_id"] for row in outlines}
    # Names given on the quick-fix screen are shown in place of the drawing's label ("name" stays the label: it is the
    # room's identity for the area, people and glass answers and for matching the load report).
    from backend import quick_fix_service
    shown = quick_fix_service.display_names(project["review_dir"])
    # A label on rooms of two levels (Turramurra's Basement and First Floor Storage) is shown with its level; one name
    # printed on separate rooms of one level is already numbered in the label ("Ensuite (1)", "Ensuite (2)").
    levels_by_name = {}
    for room in rooms:
        levels_by_name.setdefault(" ".join(str(room["name"]).casefold().split()), set()).add(room["room_id"])
    def default_name(room):
        repeated = len(levels_by_name.get(" ".join(str(room["name"]).casefold().split()), ())) > 1
        from ai.page_inventory import level_display_name
        return f"{room['name']} ({level_display_name(room['level'])})" if repeated and room.get("level") else room["name"]
    for room in rooms:
        room["has_outline"] = room["room_id"] in outlined
        room["default_name"] = default_name(room)
        room["display_name"] = shown.get(room["room_id"]) or room["default_name"]
    for outline in outlines:
        outline["display_name"] = shown.get(outline["room_id"]) or room_by_id[outline["room_id"]]["display_name"]

    joined_rooms = []
    for join in joins:
        members = [room_by_id[room_id] for room_id in join["member_ids"] if room_id in room_by_id]
        primary = room_by_id.get(join["primary_id"], {})
        area = sum(room["area_m2"] for room in members if room.get("area_m2") is not None)
        final_peak = final_peaks.get(join["id"], {}) if final_current else {}
        phase1_peak = phase1_peaks.get(join["id"], {}) if phase1_current else {}
        final_kw = _load_number(final_peak.get("design_total_kw"))
        joined_rooms.append({"id": join["id"], "name": join["name"], "level": join["level"],
                             "member_ids": join["member_ids"], "area_m2": area,
                             "use": primary.get("use", {}), "cooled": bool(primary.get("included")),
                             "people": (primary.get("occupancy") or {}).get("value"),
                             "final_kw": final_kw, "phase1_kw": _load_number(phase1_peak.get("design_total_kw")),
                             "final_w_m2": round(final_kw * 1000 / area, 1) if final_kw is not None and area else None})

    return {"project_id": project["id"], "status": status, "rooms": rooms,
            "joined_rooms": joined_rooms,
            "room_use_options": {key: row["label"] for key, row in load_taxonomy()["categories"].items()},
            "outlines": outlines, "pages": pages, "windows": _plan_windows(saved_windows, traces),
            "rooms_without_outline": [row for row in rooms if row["room_id"] not in outlined],
            "rooms_not_on_plan": _rooms_not_on_plan(project),
            "area_basis_labels": {key: {"label": label, "line_style": style}
                                  for key, (label, style) in AREA_BASIS.items()},
            "phase1_current": phase1_current,
            "phase1_report": base,
            "final_report": final}


def _tidy_outlines(outlines, saved_windows=None):
    """Squares up the drawn outlines page by page (plan_tidy: display only; traces, areas and the load keep the traced
    points). Each page uses its traces' median scale. A room narrower than 600 mm everywhere (no point inside it 300 mm
    from its edge: the sample house's Alfresco strip) is a sliver, drawn as its numbered marker only."""
    from backend import plan_tidy
    window_edges = {}
    for row in (saved_windows or {}).get("placed") or []:
        if isinstance(row, dict) and isinstance(row.get("edge_index"), int):
            window_edges.setdefault(row.get("trace_id"), set()).add(row["edge_index"])
    by_page = {}
    for outline in outlines:
        outline["sliver"] = False
        by_page.setdefault(outline["page"], []).append(outline)
    for rows in by_page.values():
        scales = sorted(number for number in (_number(row.pop("_mm_per_px", None)) for row in rows) if number)
        if not scales:
            continue
        tidied = plan_tidy.tidy_floor([{"id": index, "points": row["points"],
                                        "window_edges": window_edges.get(row.get("trace_id"), set())}
                                       for index, row in enumerate(rows)],
                                      scales[len(scales) // 2])
        for row, tidy in zip(rows, tidied):
            row["points"] = [[round(x, 2), round(y, 2)] for x, y in tidy["points"]]
            row["label_point"] = _label_point(row["points"])
            try:
                row["sliver"] = Polygon(row["points"]).buffer(-300 / scales[len(scales) // 2]).is_empty
            except (ValueError, TypeError):
                pass
    for outline in outlines:
        outline.pop("_mm_per_px", None)


def _rooms_not_on_plan(project):
    """Rooms named only in a note or legend that the plan doesn't show, with why they aren't counted."""
    from backend import autonomous_tasks_service
    try:
        return sorted(autonomous_tasks_service.rooms_not_on_plan(Path(project["review_dir"])).values(), key=lambda row: row["label"])
    except (OSError, ValueError, KeyError, TypeError):
        return []
