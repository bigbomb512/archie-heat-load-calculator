"""The job's table of values: the values a person can change, or Archie may need help with, and where each came from.

One row per room the calculation considers (its room-scope candidates), with its name, area, ceiling height, use, people and whether it is
cooled, and its walls (length, what's beyond) and windows (size, glass, blinds, shade). A room outside the load keeps
only what turns it on (name, area, use, cooled), with nothing to help with. Nothing else: no evidence and
no value worked out from others (volumes, wall areas, equipment watts), so the table stays a few kilobytes.

Each value is {"value", "from", "needs_help"}, plus "read" (Archie's own value) when a person changed it.
"from" is one of drawing, ai, default, contractor. "needs_help" means Archie has no value (none, or a wall's far side
"unresolved"). Whether to ask the contractor about a value Archie does have stays with the job's to-do list
(job_summary_service), the one place questions come from: a confidence rule here flagged every default ceiling and
every traced area (Turramurra: all 16 cooled rooms), which says nothing. Design:
docs/superpowers/specs/2026-12-19-job-values-table-design.md.
"""

SCHEMA_VERSION = 1
FILE = "job_values.json"

_CONTRACTOR = {"edited", "edited_by_user", "contractor_override", "operator_answer", "reviewer", "operator"}
_DRAWING = {"pdf_evidence", "project_evidence", "direct_project_evidence", "named_in_clues"}
_AI = {"ai", "ai_determined", "ai_geometry", "ai_profile", "multi_factor_evidence"}


def source(origin):
    """Archie's many origin names, as one of the table's four sources."""
    origin = str(origin or "")
    if origin in _CONTRACTOR:
        return "contractor"
    if origin in _DRAWING:
        return "drawing"
    if origin in _AI:
        return "ai"
    return "default"


def _value(value, origin_source, read=None):
    row = {"value": value, "from": origin_source, "needs_help": value is None or value == "unresolved"}
    if origin_source == "contractor" and read is not None:
        row["read"] = read
    return row


def _from_ledger(entry, value, read=None):
    return _value(value, source((entry or {}).get("origin")), read)


def _walls(model_room, height_mm, fixes=None):
    """One wall per outline edge and far side; a model splits an edge into pieces (by neighbour or window), and a
    person changes the edge (Casa Nova: 460 pieces on 49 edges)."""
    gross_by_wall, typed = {}, set()
    typed_lengths = (fixes or {}).get("wall_lengths") or {}
    for surface in (model_room.get("cooling_load") or {}).get("envelope_surfaces") or []:
        if surface.get("kind") != "opaque_wall" or not isinstance(surface.get("edge_index"), int):
            continue
        gross = (surface.get("area_derivation") or {}).get("gross_area_m2", surface.get("area_m2"))
        key = (surface["edge_index"], surface.get("boundary_condition") or "outside")
        if f"{surface.get('reviewer_trace_id')}:{surface['edge_index']}" in typed_lengths:
            typed.add(key)       # typed on the Rooms step (quick_fix_service.apply_sizes)
        gross_by_wall[key] = None if gross is None or gross_by_wall.get(key, 0) is None else gross_by_wall.get(key, 0) + float(gross)
    walls = []
    for (edge, beyond), gross in sorted(gross_by_wall.items()):
        length = round(gross / (float(height_mm) / 1000.0), 3) if gross and height_mm else None
        walls.append({"edge": edge, "length_m": _value(length, "contractor" if (edge, beyond) in typed else "ai"),
                      "beyond": _value(beyond, "ai")})
    return walls


def _windows(model_room, label, fixes):
    answers = {str(key).casefold(): row for key, row in (fixes.get("windows") or {}).items()}
    answer = {**answers.get("*", {}), **answers.get(str(label).casefold(), {})}
    windows = []
    for glass in (model_room.get("cooling_load") or {}).get("glazing_surfaces") or []:
        window = glass.get("window") or {}
        glass_from = source(glass.get("glazing_value_origin"))
        windows.append({
            "edge": glass.get("edge_index"),
            "area_m2": _value(glass.get("explicit_opening_area_m2"),
                              "contractor" if glass.get("area_value_origin") == "contractor_override" else "ai"),
            "u_value": _value(window.get("u_value_w_m2k"), glass_from),
            "shgc": _value(window.get("shgc"), glass_from),
            "blinds": _value(answer["blinds"], "contractor") if answer.get("blinds") else _value("none", "default"),
            "shade": (_value(answer["shade"], "contractor") if answer.get("shade")
                      else _value(glass.get("shading_category") or "unshaded", "default")),
        })
    return windows


def _room(plan_row, model_room, ledger, fixes, area_read):
    room_id = plan_row["room_id"]
    label = plan_row.get("name", "")
    model_room = model_room or {}
    area = ledger.get("area_m2")
    height = ledger.get("ceiling_height_mm")
    height_mm = model_room.get("ceiling_height_mm", (height or {}).get("value"))
    use = plan_row.get("use") or {}
    use_from = source(use.get("classification_origin")) if use.get("taxonomy_id") else "default"
    people = plan_row.get("occupancy") or {}
    default_cooled = bool(plan_row.get("kind") == "comfort") if "included" not in plan_row else bool(plan_row.get("included"))
    fix = (fixes.get("rooms") or {}).get(room_id, {})
    cooled = fix.get("cooled")
    row = {
        "room_id": room_id, "label": label, "level": plan_row.get("level") or "",
        "name": (_value(fix["name"], "contractor", label) if fix.get("name") else _value(label, "drawing")),
        "area_m2": (_from_ledger(area, plan_row.get("area_m2", area.get("value")), area_read) if area
                    else _value(plan_row.get("area_m2"), "default")),
        "ceiling_height_mm": _from_ledger(height, height_mm) if height else _value(height_mm, "default"),
        "use": _value(use.get("taxonomy_id") or None, use_from),
        "people": _value(people.get("value"), source(people.get("origin"))) if people else _value(None, "default"),
        "cooled": (_value(cooled, "contractor", default_cooled) if isinstance(cooled, bool)
                   else _value(default_cooled, "default")),
        "walls": _walls(model_room, height_mm, fixes),
        "windows": _windows(model_room, label, fixes),
    }
    if row["cooled"]["value"] is not True:
        # Outside the load: only what turns it on, and nothing to help with (no clutter: a driveway's people).
        row = {key: row[key] for key in ("room_id", "label", "level", "name", "area_m2", "use", "cooled")}
        for key in ("name", "area_m2", "use", "cooled"):
            row[key] = {**row[key], "needs_help": False}
    return row


def table(plan_rows, model_rooms, ledger, fixes, area_read, setup):
    """The job's table, from the job plan's room rows, the calculated model's rooms and its materialized ledger, the
    quick-fix answers ({"rooms", "windows"}), Archie's own areas for rooms a person retyped ({room_id: m²}) and the
    job setup."""
    by_source = {room.get("source_room_id") or room.get("room_id"): room for room in model_rooms or [] if isinstance(room, dict)}
    fields = {}
    for entry in ledger or []:
        if isinstance(entry, dict) and entry.get("field") in ("area_m2", "ceiling_height_mm"):
            fields.setdefault(entry.get("room_id"), {})[entry["field"]] = entry
    rooms = []
    for plan_row in plan_rows or []:
        if not isinstance(plan_row, dict) or not plan_row.get("room_id"):
            continue
        model_room = by_source.get(plan_row["room_id"])
        rooms.append(_room(plan_row, model_room, fields.get((model_room or {}).get("room_id"), {}), fixes or {},
                           (area_read or {}).get(plan_row["room_id"])))
    setup = setup or {}
    address = setup.get("address") or None
    return {"schema_version": SCHEMA_VERSION,
            "job": {"address": _value(address, "contractor" if setup.get("address_confirmed") else "drawing"),
                    "building_type": (_value(setup["building_type"], "contractor") if setup.get("building_type")
                                      else _value(None, "default")),
                    "above": _value(setup["above"], "contractor") if setup.get("above") else _value(None, "default")},
            "rooms": rooms}
