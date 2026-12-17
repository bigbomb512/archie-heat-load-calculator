"""The case file a skill works from (idea 1): what pass 1 and pass 2 found that is relevant to it.

A sub-skill needs context from across the drawing set: glazing needs the elevations, the window schedule
and the finishes; equipment needs the schedule, the plans and the elevations. Its case file holds:
- an index of every page (type, title, level, kinds of information), so it knows the whole set;
- every pass 1 reading of the kinds of information it works on, with page references;
- the pass 2 values already read for those kinds (equipment so far), with their evidence labels;
- images of the pages that matter most to it (most relevant readings first), from pass 1's renders.

Mostly text, so a skill gets far more context than images alone would allow within the plan's usage.
"""

import json
from pathlib import Path

from backend import page_extraction_service as pass2, page_inventory_service as pass1
from backend.job_runner import read_json

ALL_KINDS = ("room_geometry", "ceiling_height", "materials_construction", "windows_glazing", "equipment_appliances",
             "lighting", "people_occupancy", "operating_hours", "airflow_ventilation", "hvac_plant", "location_orientation")
ENVELOPE = ("materials_construction", "room_geometry", "windows_glazing", "location_orientation")
AIR = ("airflow_ventilation", "hvac_plant", "people_occupancy", "room_geometry")
# The kinds of pass 1 information each sub-skill works on. Unlisted sub-skills get the page index only.
SUBSKILL_KINDS = {
    "sheet_identity": (), "revision_scope": (), "page_relationships": (),
    "site_clue_extraction": ("location_orientation",),
    "room_identity_use": ("room_geometry", "people_occupancy", "equipment_appliances"),
    "room_boundaries_areas": ("room_geometry",),
    "ceiling_height_volume": ("ceiling_height", "room_geometry"),
    "occupancy_seating": ("people_occupancy", "room_geometry"),
    "lighting_evidence": ("lighting",),
    "equipment_evidence": ("equipment_appliances",),
    "schedule_evidence": ("operating_hours", "people_occupancy"),
    "surface_inventory": ENVELOPE, "surface_area": ENVELOPE, "construction_matching": ENVELOPE, "boundary_resolution": ENVELOPE,
    "cross_sheet_opening_match": ("windows_glazing", "room_geometry"),
    "glazing_properties": ("windows_glazing", "materials_construction"),
    "exposure_orientation": ("windows_glazing", "location_orientation"),
    "shading": ("windows_glazing", "materials_construction"),
    "solar_source": ("location_orientation",),
    "outside_air": AIR, "infiltration": AIR, "process_exhaust": AIR, "make_up_air": AIR, "airflow_deduplication": AIR,
    "system_detection": ("hvac_plant", "airflow_ventilation"), "zone_ownership": ("hvac_plant", "airflow_ventilation"),
    "plant_detection": ("hvac_plant",),
    "air_path_reconciliation": ("hvac_plant", "airflow_ventilation"), "component_inputs": ("hvac_plant", "airflow_ventilation"),
    "coil_duty": ("hvac_plant", "airflow_ventilation"),
    "circuit_mapping": ("hvac_plant",), "pump_inputs": ("hvac_plant",), "pipe_effects": ("hvac_plant",), "coincident_duty": ("hvac_plant",),
    "information_needs": ALL_KINDS,
}
# Each attached page costs about 2,300 tokens (measured on a page reading), so pages go only where reading the
# drawing itself matters. Tasks that work from earlier skills' results and the readings get none.
IMAGE_LIMIT = {"room_boundaries_areas": 4, "room_identity_use": 3, "cross_sheet_opening_match": 3, "glazing_properties": 3,
               "equipment_evidence": 4,
               **{task: 0 for task in ("information_needs", "solar_source", "surface_area", "boundary_resolution",
                                       "outside_air", "infiltration", "make_up_air", "airflow_deduplication",
                                       "air_path_reconciliation", "component_inputs", "coil_duty", "coincident_duty")}}
DEFAULT_IMAGES = 2
MAX_READINGS = 400
# Pages that carry values first: schedules and plans before renders and covers.
TYPE_RANK = {"schedule": 0, "floor_plan": 1, "reflected_ceiling_plan": 1, "elevation": 2, "section": 2, "services_plan": 2,
             "detail": 3, "notes_or_specification": 3, "site_or_location_plan": 3}


def _readings(project):
    """Pass 1's page readings, only for the pages the user chose on the check screen (every page for an older job)."""
    from backend import page_choice
    pages = read_json(Path(project["review_dir"]) / pass1.RESULT_FILE).get("pages") or {}
    return page_choice.keep(pages, page_choice.chosen_pages(project))


def available(project):
    """The case-file route can run: page reading is on for the job and pass 1 has read the pages."""
    root = Path(project["review_dir"])
    return pass1.enabled(project) and bool(read_json(root / pass1.RESULT_FILE).get("pages"))


def worth_a_call(subskill_id, project):
    """False when no page holds any of the kinds of information this skill works on, so it is skipped without an
    AI call. Skills without listed kinds (document mapping, site and weather) are always worth a call."""
    kinds = set(SUBSKILL_KINDS.get(subskill_id, ()))
    if not kinds:
        return True
    root = Path(project["review_dir"])
    pages = _readings(project)
    if any(item.get("kind") in kinds for row in pages.values() for item in row.get("information", [])):
        return True
    return any(read_json(root / pass2.RESULT_FILE).get(kind, {}).get("findings") for kind in kinds)


def build(subskill_id, project):
    """(case file dict, [page image paths]) for one sub-skill."""
    return build_for((subskill_id,), project)


def build_for(subskill_ids, project):
    """(case file dict, [page image paths]) for sub-skills answered together: the kinds of information any of them
    works on, and as many key pages as the one that needs most."""
    root = Path(project["review_dir"])
    pages = {int(page): row for page, row in _readings(project).items()}
    kinds = {kind for subskill_id in subskill_ids for kind in SUBSKILL_KINDS.get(subskill_id, ())}
    # One line per page ("19 | floor_plan | PROPOSED FLOOR LAYOUT | level | kinds"): the same facts at half the size.
    index = [" | ".join(str(part) for part in (page, row.get("page_type", ""), row.get("title", ""), row.get("level", ""),
                                                ",".join(sorted({item.get("kind") for item in row.get("information", [])}))))
             for page, row in sorted(pages.items())]
    readings, counts = [], {}
    for page, row in sorted(pages.items()):
        for item in row.get("information", []):
            if item.get("kind") in kinds:
                # "p<page> <kind>: <what> — <evidence>": a line per reading rather than a keyed object.
                quote = "" if set(subskill_ids) <= READINGS_WITHOUT_QUOTES else f" — {item.get('evidence', '')[:160]}"
                readings.append(f"p{page} {item['kind']}: {item.get('what', '')}{quote}")
                counts[page] = counts.get(page, 0) + 1
    extracted = {}
    results = read_json(root / pass2.RESULT_FILE)
    for kind in sorted(kinds & set(results)) if not set(subskill_ids) <= WITHOUT_EXTRACTED else []:
        extracted[kind] = [{"value": {key: value for key, value in row["value"].items() if value not in ("", None)},
                            "pages": row["pages"], "evidence": row["evidence"], "conflicts": row.get("conflicts", {}),
                            "name_found_in_page_text": row.get("text_match")}
                           for row in results[kind].get("findings", [])]
    limit = max(IMAGE_LIMIT.get(subskill_id, DEFAULT_IMAGES) for subskill_id in subskill_ids)
    ranked = sorted(counts, key=lambda page: (-counts[page], TYPE_RANK.get(pages[page].get("page_type"), 4), page))[:limit]
    renders = {int(path.stem.split("-")[1]): path for path in (root / pass1.WORK_DIR / "pages").glob("p-*.png")}
    images = [renders[page] for page in ranked if page in renders]
    case = {"job": job_context(project, room_types=bool(ROOM_TYPE_TASKS & set(subskill_ids))),
            "note": ("Pages are numbered as in the PDF; page_index lines are page | type | title | level | kinds. 'readings' are what an AI page-by-page pass found on each page; "
                     "'extracted' are values already read for these kinds. Attached images are the listed pages. Cite pages "
                     "for every value; treat readings as leads to check, not as approved values."),
            "page_index": index, "readings": readings[:MAX_READINGS], "readings_omitted": max(0, len(readings) - MAX_READINGS),
            "extracted": extracted, "attached_pages": [page for page in ranked if page in renders]}
    return case, images


# The needs list sees every kind of reading, so its case file is the largest (about 120,000 characters on Butcher
# Buffet, at its budget): it gets each reading without the quote (what is shown, and where, is what it needs) and no
# pass 2 values (the equipment skill's result, one of its prerequisites, already carries them).
READINGS_WITHOUT_QUOTES = frozenset({"information_needs"})
WITHOUT_EXTRACTED = frozenset({"information_needs"})
# The room-type list (about 730 characters) goes only to the task that assigns room types.
ROOM_TYPE_TASKS = frozenset({"room_identity_use"})


def job_context(project, room_types=True):
    """What every skill needs to name things the way the app does: the source, ID formats, rooms and (for the task
    that assigns them) room types."""
    import hashlib
    import re
    root = Path(project["review_dir"])
    pages = read_json(root / pass1.RESULT_FILE).get("pages") or {}
    pdf = Path(str(project.get("pdf") or ""))
    source_id = "pdf-" + hashlib.sha256(json_bytes(pages)).hexdigest()[:12]
    rooms = []
    for row in read_json(root / "room_use_resolution.json").get("records", []):
        if isinstance(row, dict) and row.get("room_id"):
            rooms.append({"room_id": row["room_id"], "label": row.get("original_label") or row.get("label", ""),
                          "level": row.get("level", ""), "taxonomy_id": row.get("taxonomy_id", ""), "scope": row.get("space_scope", "")})
    types = []
    if room_types:
        try:
            taxonomy = json.loads((Path(__file__).resolve().parents[1] / "config" / "au_room_use_taxonomy_v1.json").read_text(encoding="utf-8"))
            types = [{"taxonomy_id": key, "label": value.get("label", key)} for key, value in taxonomy.get("categories", {}).items()]
        except (OSError, ValueError):
            types = []
    slug = lambda value: re.sub(r"[^a-z0-9]+", "-", str(value or "").casefold()).strip("-") or "unassigned"
    return {
        "source_document": {"source_document_id": source_id, "file_name": pdf.name, "page_count": len(pages),
                            "note": "This is the project's source identity and version. Physical page numbers are the PDF's pages."},
        "id_formats": {"room_id": "room-use:<level slug>:<room label slug> (e.g. " + ", ".join(
                           f"room-use:{slug(row['level'] or 'Unassigned level')}:{slug(row['label'])}" for row in rooms[:3]) + ")",
                       "component_id": "<source_document_id>:<drawing number or p<page>>:<printed tag or label slug>"},
        "known_rooms": rooms,
        **({"room_types": types} if room_types else {}),
        "when_prerequisites_are_empty": ("If a prerequisite proposal is empty, failed or missing, use known_rooms, the readings and the "
                                          "attached pages directly. Do not refuse for lack of validated prerequisites: give the values the "
                                          "evidence supports, record how you matched each to a room as an inference, and leave a field "
                                          "unresolved only when the drawings really don't show it."),
    }


def json_bytes(value):
    return json.dumps(value, sort_keys=True, default=str).encode("utf-8")
