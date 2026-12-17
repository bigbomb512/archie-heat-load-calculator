"""What in a job's result is still assumed, a placeholder, or still to find, so a draft is never taken as final.

Each item says what it is, what kind of gap it is, and which tab fixes it:
- placeholder  a generic value waiting for the licensed source (AIRAH DA09 weather and appliance data);
- typical      a typical value used because the drawings and answers don't give one (room densities, ratings);
- assumed      a method chosen by default (e.g. kitchen exhaust replaced through the conditioned space);
- to_find      an item on the What-we-need-to-find list without an answer, or an open finding that would set an input;
- not_set      an input the calculation needs that nobody has set (site address, what is above the tenancy).
Read-only: it gathers from the result and the answer files and changes nothing.
"""

import json
from pathlib import Path


# Findings whose acceptance applies room areas or outlines to the calculation (skill_workflow_service.decide).
AREA_FINDINGS = {"scanned_printed_areas", "room_boundaries_areas"}
ORDER = {"to_find": 0, "not_set": 1, "assumed": 2, "typical": 3, "placeholder": 4}
# The calculation uses a room's own value only from these origins; anything else falls back to the room type's typical
# value (ai.ai_preliminary._resolved_internal_value), so it is listed as typical.
EVIDENCE_ORIGINS = {"direct_project_evidence", "contractor_override", "project_evidence", "ai_interpretation", "ai_estimated"}


def _read(path, default):
    try:
        value = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default
    return value if isinstance(value, type(default)) else default


def _mentions(value, text):
    """Whether a name containing text appears anywhere in a report section (e.g. an equipment line's name)."""
    if isinstance(value, dict):
        return any(_mentions(item, text) for item in value.values())
    if isinstance(value, list):
        return any(_mentions(item, text) for item in value)
    return isinstance(value, str) and text in value


def _item(kind, topic, text, tab, detail=""):
    return {"kind": kind, "topic": topic, "text": text, "tab": tab, "detail": detail}


def _typed_at_start(project, root):
    """The user confirmed the site address themselves: typed on the check screen (a job that went through Start, with a
    confirmed address), or confirmed on Review ("Confirm site", job_setup.json). Only this line reads it; the
    calculation's site basis is unchanged."""
    setup = _read(root / "job_setup.json", {})
    if isinstance(setup, dict) and setup.get("address_confirmed") is True and str(setup.get("address") or "").strip():
        return True
    if "start_status" not in project:
        return False
    return bool(str(_read(root / "site_location_resolution.json", {}).get("confirmed_address") or "").strip())


def gather(web, project):
    root = Path(project["review_dir"])
    report = _read(root / "hourly_ai_preliminary_load_report.json", {})
    items = []

    # Design conditions (the report says whether they are site-specific).
    basis = report.get("design_conditions_basis") or {}
    if basis.get("design_day") and not basis["design_day"].get("site_specific"):
        items.append(_item("placeholder", "Weather", "Generic Australian design day, not specific to this site (AIRAH DA09 pending).", "project"))
    elif (basis.get("design_day") or {}).get("origin") == "design_temperature_table_ai_picked_location":
        day = basis["design_day"]
        items.append({**_item("assumed", "Weather", f"Design days for {day.get('location', '')}, picked by the AI from the "
                                                    "site details; choose the location on the Project tab to confirm it.",
                              "project", day.get("label", "")), "location": day.get("location", "")})
    elif (basis.get("design_day") or {}).get("origin") == "design_temperature_table_nearest_location":
        day = basis["design_day"]
        items.append({**_item("assumed", "Weather", f"Design days for {day.get('location', '')}, the nearest listed location "
                                                 f"({day.get('distance_km', 0):g} km), from the AIRAH Technical Handbook (2007)"
                                                 + ("; it is far from the site, so check it suits." if day.get("far_from_site") else "."),
                           "project", day.get("label", "")), "location": day.get("location", "")})
    months = (basis.get("design_day") or {}).get("months") or {}
    if months and not months.get("calculated"):
        items.append(_item("assumed", "Seasons", "Only the summer design day is calculated: no monthly temperatures are "
                                                 "available for this location, so the other months' loads aren't checked.",
                           "project", months.get("label", "")))
    elif months.get("warning"):
        items.append(_item("assumed", "Seasons", months["warning"], "project", months.get("label", "")))
    if basis.get("sun") and not basis["sun"].get("site_specific"):
        items.append(_item("placeholder", "Sun", "Generic sun values by façade direction, not specific to this site.", "project"))
    if basis.get("site") and not basis["site"].get("confirmed") and not _typed_at_start(project, root):
        items.append(_item("not_set", "Site", "The site address isn't confirmed.", "project"))

    # Room inputs still on typical values.
    gains = _read(root / "internal_gains_resolution.json", {})
    labels = {"occupancy_count": "people (typical density)", "lighting_load_w": "lighting (typical W/m²)",
              "equipment": "equipment (typical W/m² allowance)"}
    for record in gains.get("records", []):
        if not isinstance(record, dict) or record.get("status") in {"excluded", "stale"}:
            continue
        fields = record.get("fields") or {}
        typical = [label for name, label in labels.items() if (fields.get(name) or {}).get("origin") not in EVIDENCE_ORIGINS]
        if typical:
            items.append(_item("typical", record.get("original_label", "Room"), "Uses " + ", ".join(typical) + ".", "rooms"))
    for schedule in gains.get("schedules", []):
        if isinstance(schedule, dict) and schedule.get("origin") == "controlled_preliminary_profile":
            room = next((row.get("original_label") for row in gains.get("records", []) if row.get("room_id") == schedule.get("room_id")), "")
            if room and not any(row.get("original_label") == room and row.get("status") == "excluded" for row in gains.get("records", [])):
                items.append(_item("typical", room, "Opening hours are typical for the room type, not the business's own.", "drawings"))

    # Rooms whose listed equipment is below their typical allowance and were topped up to it.
    for room in ((report.get("scenario_results") or [{}])[0].get("rooms") or []):
        if isinstance(room, dict) and _mentions(room.get("hours"), "Typical equipment allowance top-up"):
            items.append(_item("typical", room.get("name", "Room"), "Equipment is topped up to the typical allowance: the listed items "
                                                                   "give less heat than a typical room of this kind.", "drawings"))

    # Catalogue resolution replaces proposal-by-proposal equipment approval.
    from backend import equipment_catalogue_service, page_extraction_service
    coverage = equipment_catalogue_service.resolve(project, page_extraction_service.rooms(project))
    if coverage.get("reading_note") and report:
        items.append(_item("to_find", "Equipment reading", coverage["reading_note"], "operating"))
    if coverage["catalogue_error"]:
        items.append(_item("to_find", "Equipment catalogue", coverage["catalogue_error"], "operating"))
    by_status = {}
    for row in coverage["records"]:
        name = f"{row['value'].get('code') or ''} {row['name']}".strip()
        by_status.setdefault(row["status"], []).append(f"{name} ({row['room']})" if row.get("room") else name)
    for status, kind, topic, detail in (
            ("no_value", "to_find", "Equipment with no value", "No typical or generic value for these yet; the room's typical "
                                                               "equipment allowance covers them. Add the type to the typical values sheet."),
            ("no_room", "to_find", "Equipment with no room", "The drawings don't show which room these are in, so they aren't counted."),
            ("typical", "typical", "Equipment", "Typical values for the type and size, not the installed model's data sheet."),
            ("generic", "placeholder", "Equipment", "Generic values for the kind of item: check these.")):
        if by_status.get(status):
            items.append(_item(kind, topic, f"{len(by_status[status])} item(s). {detail}", "operating",
                               ", ".join(by_status[status][:12])))

    # Methods assumed by default.
    for room, answer in (_read(root / "exhaust_answers.json", {}).get("rooms") or {}).items():
        if isinstance(answer, dict) and answer.get("method_assumed"):
            items.append(_item("assumed", room, f"Kitchen exhaust {answer.get('lps', 0):g} L/s assumed replaced through the "
                                                "conditioned space (the make-up air arrangement wasn't given).", "drawings"))

    # Walls to unconditioned spaces without the temperature beyond them: counted with the standard buffer-space
    # estimate (outdoor temperature minus 3 K) until the space's temperature is answered.
    current_set = _read(root / "ai_preliminary_input_set.json", {})
    room_names = {str(room.get("room_id")): room.get("name", "") for room in
                  ((current_set.get("material") or {}).get("hourly_load_model") or {}).get("rooms", []) if isinstance(room, dict)}
    estimated = sorted({room_names.get(str(row.get("room_id")), "") or "A room"
                        for row in current_set.get("phase1_assumptions") or []
                        if isinstance(row, dict) and row.get("component") == "adjacent-space boundary"})
    if estimated:
        items.append(_item("assumed", "Walls to unconditioned spaces", "Walls facing an unconditioned space are counted at the "
                                                                        "outdoor temperature minus 3 K (the standard estimate): "
                                                                        "answer that space's design temperature to replace it.",
                           "drawings", ", ".join(estimated)))

    # Walls and roof on the preliminary U-values (no construction answered).
    components = (report.get("included_scope_peak") or {}).get("components") or {}
    if (components.get("envelope") or {}).get("total_kw"):
        constructions = _read(root / "construction_answers.json", {})
        unanswered = [label for surface, label in (("wall", "external walls"), ("roof", "exposed roof"))
                      if not ((constructions.get(surface) or {}).get("all") or (constructions.get(surface) or {}).get("rooms"))]
        if unanswered:
            from ai.ai_preliminary import load_pack
            opaque = load_pack()["preliminary_envelope"]["opaque_constructions"]
            items.append(_item("typical", "Walls and roof", f"The {' and '.join(unanswered)} use the preliminary U-value (walls "
                                                            f"{opaque['wall']['u_value_w_m2k']:g}, roof {opaque['roof']['u_value_w_m2k']:g} W/m²K): "
                                                            "answer the construction to use its own.", "drawings"))

    # Windows on generic glass: named as the calculation used it (a house without a window certificate takes the NatHERS
    # default window, not the pack's U 5.8 / SHGC 0.45, since 12 November 2026).
    glazing = _read(root / "glazing_answers.json", {})
    windows = [surface for room in ((current_set.get("material") or {}).get("hourly_load_model") or {}).get("rooms", [])
               if isinstance(room, dict) for surface in (room.get("cooling_load") or {}).get("glazing_surfaces", [])
               if isinstance(surface, dict)]
    nathers = any("NatHERS default" in str(surface.get("source", "")) for surface in windows)
    certificate = windows and all("certificate" in str(surface.get("source", "")).casefold() for surface in windows)
    generic = ("Glass is the NatHERS default window (aluminium single clear, U 6.7, SHGC 0.57 hinged or 0.70 fixed/sliding): "
               "no window certificate was read, so its real type isn't known." if nathers
               else "Glass is generic single glazing (U 5.8, SHGC 0.45); its real type isn't known.")
    if certificate:
        pass
    elif (components.get("glazing_solar") or components.get("glazing_conduction")) and not (glazing.get("all") or glazing.get("rooms")):
        items.append(_item("typical", "Windows", generic, "drawings"))
    elif components.get("glazing_solar") and glazing.get("rooms") and not glazing.get("all"):
        items.append(_item("typical", "Windows", "Windows outside " + ", ".join(sorted(glazing["rooms"])) + " use "
                           + ("the NatHERS default window." if nathers else "generic single glazing."), "drawings"))

    # What's still to find, and findings still to review.
    try:
        from backend import skill_workflow_service
        review = skill_workflow_service.get(web, project)
    except Exception:
        review = {}
    answers = review.get("answers") or {}
    open_needs = [row for row in review.get("findings", []) if row.get("subskill_id") == "information_needs" and row.get("field") == "needs"
                  and isinstance(row.get("value"), dict) and row["id"] not in answers
                  and not any(item.get("target") == row["value"].get("target") and item.get("field") == row["value"].get("field") for item in answers.values())]
    for row in open_needs:
        items.append(_item("to_find", row["value"].get("target", ""), f"{str(row['value'].get('field', '')).replace('_', ' ')}: "
                                                                      f"{row['value'].get('why', '')}", "drawings", row["value"].get("where_to_look", "")))
    # Only a finding whose acceptance sets an input is still to find: people, lights, equipment
    # (finding_inputs_service), or room areas and outlines (skill_workflow_service.decide applies these on accepting).
    # Sheet identities, revision records, naming notes and site clues change no load (user, 16 Dec 2026), so they stay
    # in the Read page's detail.
    from backend import finding_inputs_service
    open_findings = [row for row in review.get("findings", [])
                     if (finding_inputs_service.applies(row) or row.get("subskill_id") in AREA_FINDINGS)
                     and row.get("status") not in {"accepted", "rejected"}]
    if open_findings:
        items.append(_item("to_find", "PDF review", f"{len(open_findings)} finding(s) from the drawings could set people, lights, "
                                                    "equipment or room areas; they aren't in the number until accepted.", "drawings"))

    # What is above the tenancy.
    try:
        from backend import job_service
        above = job_service.job_setup(project).get("above", "")
    except Exception:
        above = ""
    # A house's levels decide its roof (the top level's rooms are under it), so the tenancy question doesn't apply there,
    # and once roofs are in the model the roof is assessed whatever the question's answer.
    roofed = any(surface.get("kind") == "roof" for room in ((current_set.get("material") or {}).get("hourly_load_model") or {}).get("rooms", [])
                 if isinstance(room, dict) for surface in (room.get("cooling_load") or {}).get("envelope_surfaces", [])
                 if isinstance(surface, dict))
    dwelling = ((current_set.get("room_use_resolution") or {}).get("dwelling_context") or {}).get("is_dwelling") is True
    if above in ("", "not_sure") and not roofed and not dwelling:
        items.append(_item("not_set", "Roof", "What is above the tenancy isn't answered, so roof heat isn't assessed.", "walls"))

    items.sort(key=lambda row: (ORDER[row["kind"]], row["topic"].casefold()))
    counts = {kind: sum(1 for row in items if row["kind"] == kind) for kind in ORDER}
    return {"items": items, "counts": counts, "calculated": bool(report)}
