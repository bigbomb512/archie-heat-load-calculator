"""Packet builders and strict reply validators for Card P tasks.

This module deliberately contains no transport. The operator copies each
bounded packet to ChatGPT and pastes its JSON reply into the local workspace.
"""

from copy import deepcopy
import hashlib
import json
import math
import re
from functools import lru_cache
from pathlib import Path

from ai import reviewer_room_geometry, site_location_resolution, room_outline, kitchen_equipment


TASKS = {
    "P0_dimensions": {"id": "room_geometry_dimensions", "inputs": ["plan_page", "dimension_line_candidates"], "budget_chars": 1500, "media": "image", "prompt_builder": "build_p0_packets", "reply_validator": "validate_dimension_reply", "apply_function": "_apply_p0_dimension", "fallback": None},
    "P0_scale_read": {"id": "printed_plan_scale", "inputs": ["plan_page", "scale_bar"], "budget_chars": 1200, "media": "image", "prompt_builder": "scale_read_prompt", "reply_validator": "validate_scale_read_reply", "apply_function": "_apply_p0_scale_read", "fallback": None},
    "P0_scale_objects": {"id": "standard_object_scale", "inputs": ["plan_page", "standard_size_objects"], "budget_chars": 1500, "media": "image", "prompt_builder": "scale_objects_prompt", "reply_validator": "validate_scale_objects_reply", "apply_function": "_apply_p0_scale_objects", "fallback": None},
    "P0_wall_styles": {"id": "room_geometry_wall_styles", "inputs": ["plan_page_styles"], "budget_chars": 3000, "media": "image", "prompt_builder": "build_p0_packets", "reply_validator": "validate_wall_style_batch_reply", "apply_function": "_apply_p0_wall_styles", "fallback": None},
    "P0_room_names": {"id": "room_geometry_room_names", "inputs": ["calibrated_enclosed_areas", "room_registry"], "budget_chars": 4000, "media": "image", "prompt_builder": "build_p0_packets", "reply_validator": "validate_p0_room_names", "apply_function": "_apply_p0_room_names", "fallback": None},
    "P0_room_outlines": {"id": "room_geometry_outlines", "inputs": ["rooms_without_area", "plan_page"], "budget_chars": 3000, "media": "image", "prompt_builder": "build_p0_packets", "reply_validator": "validate_p0_outlines", "apply_function": "_apply_p0_outlines", "fallback": None},
    "P0_tenancy_outline": {"id": "tenancy_outline", "inputs": ["plan_page"], "budget_chars": 1500, "media": "image", "prompt_builder": "tenancy_outline_prompt", "reply_validator": "validate_p0_tenancy_outline", "apply_function": "_apply_p0_tenancy_outline", "fallback": None},
    "P0_outline_corners": {"id": "outline_corners", "inputs": ["outline_sketch", "drawn_corners"], "budget_chars": 1500, "media": "image", "prompt_builder": "corner_outline_prompt", "reply_validator": "validate_p0_outline_corners", "apply_function": "_apply_p0_outline_corners", "fallback": None},
    "P0_unnamed_space": {"id": "floor_with_no_room", "inputs": ["traced_rooms", "plan_page"], "budget_chars": 2000, "media": "image", "prompt_builder": "unnamed_space_prompt", "reply_validator": "validate_p0_unnamed_space", "apply_function": "_apply_p0_unnamed_space", "fallback": None},
    "P0_room_sizes": {"id": "room_sizes_without_outline", "inputs": ["rooms_without_area", "plan_page", "name_sheets"], "budget_chars": 3000, "media": "image", "prompt_builder": "room_size_prompt", "reply_validator": "validate_room_size_reply", "apply_function": "_apply_p0_sizes", "fallback": "tenancy_remainder"},
    "S1_printed_areas": {"id": "scanned_printed_room_areas", "inputs": ["scanned_plan_tiles", "raster_room_outlines"], "budget_chars": 3000, "media": "image", "prompt_builder": "scan_reading.area_prompt", "reply_validator": "scan_reading.validate_area_reply", "apply_function": "_apply_s1_areas", "fallback": None},
    "S3_title_transcription": {"id": "scanned_title_transcription", "inputs": ["scanned_title_block"], "budget_chars": 1000, "media": "image", "prompt_builder": "scan_reading.transcription_prompt", "reply_validator": "scan_reading.validate_transcription", "apply_function": "_apply_s3_transcription", "fallback": None},
    "P3_boundaries": {"id": "boundary_classification", "inputs": ["current_room_trace", "boundary_evidence"], "budget_chars": 1500, "media": "image", "prompt_builder": "build_boundary_packets", "reply_validator": "validate_boundary_reply", "apply_function": "_apply_p3", "fallback": "tenancy_boundary"},
    "P3_surroundings": {"id": "surroundings", "inputs": ["numbered_outside_walls", "site_or_context_plan", "street_elevation"], "budget_chars": 2000, "media": "image", "prompt_builder": "_p3_surroundings_packets", "reply_validator": "validate_surroundings_reply", "apply_function": "_apply_p3_surroundings", "fallback": None},
    "P7_ceiling_heights": {"id": "ceiling_heights", "inputs": ["ceiling_plan_or_elevation", "printed_height_labels", "room_names"], "budget_chars": 2000, "media": "image", "prompt_builder": "_p7_packets", "reply_validator": "validate_ceiling_height_reply", "apply_function": "_apply_p7", "fallback": "preliminary_ceiling_height"},
    "P8_glazing_certificate": {"id": "glazing_certificate", "inputs": ["certificate_page_sections"], "budget_chars": 2500, "media": "image", "prompt_builder": "_p8_packets", "reply_validator": "validate_glazing_certificate_reply", "apply_function": "_apply_p8", "fallback": "nathers_default_windows"},
    "P4_storefront_wall": {"id": "storefront_wall", "inputs": ["numbered_outside_walls", "storefront_elevation"], "budget_chars": 1500, "media": "image", "prompt_builder": "_storefront_runs", "reply_validator": "validate_storefront_wall_reply", "apply_function": "_apply_p4_wall", "fallback": None},
    "P4_openings": {"id": "storefront_openings", "inputs": ["storefront_elevation", "current_room_trace"], "budget_chars": 2000, "media": "image", "prompt_builder": "build_opening_packets", "reply_validator": "validate_opening_reply", "apply_function": "_apply_p4", "fallback": "opening_dimensions"},
    "P1_site": {"id": "site_identification", "inputs": ["site_location_resolution.infer_pdf_context"],
                "budget_chars": 4000, "media": "text", "prompt_builder": "build_site_packet",
                "reply_validator": "validate_site_reply", "apply_function": "_apply_p1", "fallback": None},
    "P2_north": {"id": "north_arrow", "inputs": ["full_resolution_plan_renders"], "transport": "manual_chatgpt",
                 "max_crops_per_page": 3, "max_crop_px": 1024, "prompt_builder": "north_prompt",
                 "reply_validator": "validate_north_reply", "apply_function": "_apply_p2", "fallback": None},
    "P5_roof": {"id": "roof_exposure", "inputs": ["drawing_facts", "P1_site", "current_room_traces"],
                "budget_chars": 3000, "max_crops": 1, "prompt_builder": "roof_prompt",
                "reply_validator": "validate_roof_reply", "apply_function": "_apply_p5", "fallback": "roof_fallback"},
    "P6_kitchen": {"id": "kitchen_equipment", "inputs": ["current_kitchen_trace", "kitchen_elevation_pages"],
                   "budget_chars": kitchen_equipment.BUDGET_CHARS, "max_images": 3,
                   "prompt_builder": "kitchen_equipment.build_packet", "reply_validator": "kitchen_equipment.validate_reply",
                   "apply_function": "_apply_p6", "fallback": None},
}


def usable_calibration(status):
    """Every scale a page can end with (best first): printed areas or dimensions agreeing, the sheet scale, a printed
    scale or scale bar the AI read, standard-size objects, and last an assumed 1:100 (all but the first labelled)."""
    return status in {"agreed", "declared_scale_rejected", "declared_scale_only", "scale_bar", "standard_objects", "assumed_scale"}


def calibration_from_dimensions(dimensions, declared_mm_per_px=None, tolerance=0.02):
    """Build P0 calibration from printed dimensions, requiring independent agreement."""
    valid = []
    for row in dimensions:
        points = row.get("points_image_px")
        value = row.get("value_mm")
        if (not isinstance(points, list) or len(points) != 2 or
                not all(isinstance(point, list) and len(point) == 2 for point in points) or
                any(type(coordinate) not in (int,float) or not math.isfinite(coordinate) for point in points for coordinate in point) or
                type(value) not in (int, float) or not math.isfinite(value) or value <= 0):
            continue
        span = math.dist(points[0], points[1])
        if span > 0:
            valid.append({"points_image_px": points, "value_mm": float(value), "mm_per_px": float(value) / span,
                          "printed_text": str(row.get("printed_text", "")), "source": row.get("source", "ai_read_printed_dimension")})
    # A number paired with a line from the text layer is only used when it agrees with the sheet's printed scale: the
    # pairing alone can't be trusted (saved jobs 2026-11-06: Butcher Buffet p20 sheet 14.1 mm/px, first pairing 0.81).
    text_layer = [row for row in valid if row.get("source") == "drawing_text"]
    valid = [row for row in valid if row.get("source") != "drawing_text"]
    agreeing = [row for row in text_layer if declared_mm_per_px
                and abs(row["mm_per_px"] / float(declared_mm_per_px) - 1) <= tolerance]
    if agreeing:
        selected = agreeing[0]
        return {"source": "drawing_text", "status": "agreed", "mm_per_px": selected["mm_per_px"],
                "dimension_points_image_px": deepcopy(selected["points_image_px"]),
                "dimension_value_mm": selected["value_mm"], "printed_text": selected["printed_text"],
                "label": "Scale calibrated from a dimension read from the drawing's text, agreeing with the sheet's scale."}
    selected = []
    if declared_mm_per_px and valid:
        # Use the same scale check as the standalone room-outline workflow.
        from ai import room_outline
        accepted, rejected = [], []
        for row in valid:
            try:
                result = room_outline.calibration_from_dimension(row["value_mm"],
                    math.dist(*row["points_image_px"]), float(declared_mm_per_px), tolerance)
                accepted.append({**row, **result})
            except ValueError:
                rejected.append(row)
        if accepted:
            status, rate = _agree_dimensions(accepted, tolerance) if len(accepted) > 1 else ("agreed", accepted[0]["mm_per_px"])
            if status == "agreed":
                selected = accepted
        elif len(valid) >= 2:
            status, rate = _agree_dimensions(valid, tolerance)
            if status == "agreed":
                status = "declared_scale_rejected"
                selected = valid
        else:
            raise ValueError("The printed dimension does not agree with the declared scale within 2%; another dimension is required.")
    elif len(valid) >= 2:
        status, rate = _agree_dimensions(valid, tolerance)
        if status == "agreed":
            selected = valid
    elif declared_mm_per_px:
        raise ValueError("No printed dimension has been read on this page yet.")
    else:
        raise ValueError("Without a declared scale, at least two printed dimensions agreeing within 2% are required.")
    if status != "agreed" and status != "declared_scale_rejected":
        raise ValueError("Printed dimensions disagree by more than 2%; P0 cannot calibrate this page.")
    selected = selected[:2]
    return {"source": "ai_read_printed_dimension", "status": status, "mm_per_px": rate,
            "dimension_points_image_px": deepcopy(selected[0]["points_image_px"]),
            "dimension_value_mm": selected[0]["value_mm"], "printed_text": selected[0]["printed_text"],
            "scale_consistency_tolerance": tolerance,
            **({"second_dimension": deepcopy(selected[1])} if len(selected) > 1 else {})}


def _agree_dimensions(rows, tolerance):
    if len(rows) < 2:
        return "unresolved", None
    first, second = rows[:2]
    difference = abs(first["mm_per_px"] - second["mm_per_px"]) / ((first["mm_per_px"] + second["mm_per_px"]) / 2)
    if difference > tolerance:
        return "unresolved", None
    return "agreed", (first["mm_per_px"] + second["mm_per_px"]) / 2


def validate_dimension_reply(packet, reply):
    value = parse_json_reply(reply)
    number = value.get("value_mm")
    if type(number) not in (int, float) or not math.isfinite(number) or number <= 0:
        raise ValueError("value_mm must be a positive printed dimension in millimetres; try the next dimension line if unreadable.")
    printed = str(value.get("printed_text", "")).strip()
    if not printed:
        raise ValueError("Quote the printed dimension text used to read the value.")
    printed_digits = re.sub(r"\D", "", printed)
    value_digits = str(int(number)) if float(number).is_integer() else re.sub(r"\D", "", str(number))
    if value_digits and value_digits not in printed_digits:
        raise ValueError("The quoted printed text does not contain the returned dimension value.")
    return {"value_mm": float(number), "printed_text": printed[:120],
            "points_image_px": deepcopy(packet["line"]["tick_centres_image_px"])}


def scale_read_prompt():
    return ("Read the plan's printed scale notation, or the scale bar. Return JSON with scale_text (for example "
            "1:100 @ A3), or scale_bar containing two endpoint pixel coordinates and the printed real length in mm. "
            "Use null when unreadable. Reply with JSON only.")


def validate_scale_read_reply(packet, reply):
    value = parse_json_reply(reply)
    from ai.scan_reading import parse_scale
    text = str(value.get("scale_text") or "").strip()[:120]
    if text and parse_scale(text):
        return {"kind": "notation", "scale_text": text, "denominator": float(parse_scale(text))}
    bar = value.get("scale_bar")
    if isinstance(bar, dict):
        points, length = bar.get("points_image_px"), bar.get("length_mm")
        if (isinstance(points, list) and len(points) == 2 and all(isinstance(p, list) and len(p) == 2 for p in points)
                and all(type(n) in (int, float) and math.isfinite(n) for p in points for n in p)
                and type(length) in (int, float) and math.isfinite(length) and length > 0):
            span = math.dist(*points)
            if span:
                return {"kind": "bar", "points_image_px": points, "length_mm": float(length), "mm_per_px": float(length) / span}
    raise ValueError("Return a readable scale notation or scale bar, or null so the standard-object estimate can be used.")


STANDARD_OBJECTS_MM = {"door_820": 820, "door_870": 870, "door_920": 920, "wc_pan_depth": 700,
                       "kitchen_bench_depth": 600, "parking_bay_width": 2400}


def scale_objects_prompt():
    return ("Mark at least two standard-size objects on this plan, preferably of different kinds. object_kind must be "
            "one of: door_820 (an internal door leaf, the usual one), door_870, door_920 (an entry door), wc_pan_depth "
            "(front to back of a toilet pan, about 700 mm), kitchen_bench_depth (600 mm), parking_bay_width (2400 mm). "
            "For each give two pixel points spanning that dimension on the plan. "
            "Reply JSON only: {\"objects\":[{\"object_kind\":string,\"points_image_px\":[[x,y],[x,y]]}]}.")


def validate_scale_objects_reply(packet, reply):
    value = parse_json_reply(reply)
    known = STANDARD_OBJECTS_MM
    rates = []
    for row in value.get("objects", []) if isinstance(value.get("objects"), list) else []:
        kind, points = row.get("object_kind"), row.get("points_image_px")
        if kind not in known or not isinstance(points, list) or len(points) != 2:
            continue
        if not all(isinstance(p, list) and len(p) == 2 and all(type(n) in (int, float) and math.isfinite(n) for n in p) for p in points):
            continue
        span = math.dist(*points)
        if span:
            rates.append(known[kind] / span)
    if len(rates) < 2:
        raise ValueError("At least two valid standard objects are required.")
    rate = sorted(rates)[len(rates) // 2] if len(rates) % 2 else sum(sorted(rates)[len(rates)//2-1:len(rates)//2+1]) / 2
    if max(abs(item - rate) / rate for item in rates) > 0.15:
        raise ValueError("Standard-object scale estimates must agree within 15%.")
    viewport = packet.get("viewport") or [0, 0, 0, 0]
    plan_length = max(viewport[2] - viewport[0], viewport[3] - viewport[1]) * rate / 1000
    if not 2 <= plan_length <= 400:
        raise ValueError("The implied plan length must be between 2 and 400 m.")
    return {"mm_per_px": rate, "status": "standard_objects", "source": "standard_objects", "label": "Estimated from standard objects."}


def validate_p0_room_names(packet, reply):
    value = parse_json_reply(reply)
    from ai import room_outline as ro
    names, splits = ro.validate_naming_reply(value, packet["area_count"], packet["room_names"], packet["transform"],
                                             require_all=True, dwelling=packet.get("dwelling") is True,
                                             on_page_text=packet.get("on_page_text", ()), page=packet.get("page"))
    listed = {str(name).casefold() for name in packet["room_names"]}
    used = set(names.values()) | {item["room"] for split in splits for item in split["rooms"]}
    return {"names": names, "splits": splits,
            "use_named_rooms": sorted(name for name in used if name != ro.NOT_A_ROOM and name.casefold() not in listed)}


def validate_p0_tenancy_outline(packet, reply):
    return room_outline.validate_tenancy_outline_reply(parse_json_reply(reply), packet["transform"])


CORNER_MIN_SKETCH_SHARE = 0.6


def validate_p0_outline_corners(packet, reply):
    # Not judged against the AI's sketch: on Casa Nova (2026-10-24) the tenancy sketch was 58 m² of a ~260 m² tenancy
    # and good corner answers were refused for differing from it. A room may not exceed the corner-built tenancy.
    # A room's corners may enclose more than its sketch (the sketch may be a fragment of the room) but not much less:
    # on the Turramurra house (2026-11-20) three corners made the kitchen a 4.4 m² triangle of its 13.8 m² sketch.
    room = packet.get("room")
    return room_outline.validate_corner_outline_reply(parse_json_reply(reply), packet["corners"], packet.get("sketch"),
                                                      room or "the tenancy",
                                                      sketch_area=packet.get("sketch_area_px") if room else None,
                                                      max_area=packet.get("tenancy_area_px") if room else None,
                                                      min_area=(CORNER_MIN_SKETCH_SHARE * packet["sketch_area_px"]
                                                                if room and packet.get("sketch_area_px") else None),
                                                      check_area_tolerance=False)


def validate_p0_unnamed_space(packet, reply):
    return room_outline.validate_unnamed_space_reply(parse_json_reply(reply), packet["traced_names"], packet["transform"], dwelling=packet.get("dwelling") is True)


def validate_p0_outlines(packet, reply, diagnostics=None):
    value = parse_json_reply(reply)
    return room_outline.validate_outline_reply(value, packet["room_names"], packet["transform"],
        dwelling=packet.get("dwelling") is True, on_page_text=packet.get("on_page_text", ()), page=packet.get("page"),
        diagnostics=diagnostics)


ROOM_SIZE_BASES = {"printed_area", "printed_dimensions", "estimated"}


def room_size_prompt(rooms, references=(), mm_per_image_px=None, scale_label=""):
    """Last steps for a room the outline steps could not measure (user decision 2026-10-16: every room's area is
    found without anyone tracing): a printed area, else its printed dimensions, else the AI's measurement off the plan
    at the sheet's scale; and the tenancy's printed total area, for a remainder."""
    sheets = " ".join(f"Image {index + 2} is page {row['page']} of the same set, which mentions {', '.join(row['rooms'])}."
                      for index, row in enumerate(references))
    scale = (f"On image 1, one pixel is about {mm_per_image_px:.0f} mm ({scale_label})." if mm_per_image_px else
             "Use the plan's printed scale, scale bar or any printed dimension to judge sizes.")
    return ("Image 1 is an architectural floor plan. These rooms still have no floor area: " + ", ".join(rooms) + ". "
            + (sheets + " " if sheets else "") + scale + " For each room give its floor area: use an area printed for "
            "it on any image (a room tag such as \"24.5 m²\" or an area schedule; basis printed_area, quote the text); "
            "otherwise its length and width from printed dimensions (basis printed_dimensions, quote them); otherwise "
            "measure its length and width on image 1 at that scale (basis estimated). Answer every room; only if a "
            "room is not part of this building put it under not_found with the reason. If the drawings print the whole "
            "tenancy's or floor's area (e.g. \"Tenancy area 216 m²\", GLA, lease area), give it and quote it. Reply "
            "with JSON only:\n"
            '{"rooms": [{"room": string, "basis": "printed_area"|"printed_dimensions"|"estimated", "area_m2": number|null, '
            '"length_mm": number|null, "width_mm": number|null, "evidence": string}], '
            '"not_found": [{"room": string, "reason": string}], "tenancy_area_m2": number|null, "tenancy_evidence": string}')


def validate_room_size_reply(packet, reply):
    """Each listed room with a plausible area (0.5 to 5,000 m²) and its basis; printed answers must quote what they
    read. Returns {"rooms": [{room, basis, area_m2, evidence}], "not_found": [...], "tenancy_area_m2", "tenancy_evidence"}."""
    value = parse_json_reply(reply)
    allowed = {str(name).casefold(): name for name in packet.get("room_names", [])}
    rooms, seen = [], set()
    for row in value.get("rooms") if isinstance(value.get("rooms"), list) else []:
        if not isinstance(row, dict):
            continue
        name = allowed.get(str(row.get("room", "")).strip().casefold())
        if not name or name.casefold() in seen:
            continue
        basis = str(row.get("basis", "")).strip()
        if basis not in ROOM_SIZE_BASES:
            raise ValueError(f"The basis for {name} must be printed_area, printed_dimensions or estimated.")
        evidence = str(row.get("evidence", "")).strip()[:200]
        area = row.get("area_m2")
        length, width = row.get("length_mm"), row.get("width_mm")
        number = lambda item: isinstance(item, (int, float)) and not isinstance(item, bool) and math.isfinite(item) and item > 0
        if basis == "printed_area":
            if not number(area) or not evidence:
                raise ValueError(f"A printed area for {name} needs the area and the printed text it was read from.")
            if re.search(r"\b(?:site|lot|land|driveway|landscape)\s+area\b", evidence, re.I):
                raise ValueError(f"The printed area for {name} describes a site or whole-floor area, not that room.")
            whole_floor = re.search(r"\b(?:tenancy|floor)\s+area\b", evidence, re.I)
            if whole_floor and len(allowed) != 1 and "tenancy" not in name.casefold():
                raise ValueError(f"The printed area for {name} describes a whole-floor area, not that room.")
            area = float(area)
        else:
            if not (number(length) and number(width)):
                if number(area) and basis == "estimated":
                    area = float(area)
                else:
                    raise ValueError(f"Give the length and width of {name} in millimetres.")
            else:
                area = float(length) * float(width) / 1e6
            if basis == "printed_dimensions" and not evidence:
                raise ValueError(f"Quote the printed dimensions used for {name}.")
        maximum = 500 if packet.get("dwelling") else 5000
        if not 0.5 <= area <= maximum:
            raise ValueError(f"{name} would be {area:.1f} m², which is not a plausible room area.")
        seen.add(name.casefold())
        rooms.append({"room": name, "basis": basis, "area_m2": round(area, 2), "evidence": evidence})
    not_found = [{"room": allowed[str(row.get("room", "")).strip().casefold()], "reason": str(row.get("reason", ""))[:200]}
                 for row in (value.get("not_found") if isinstance(value.get("not_found"), list) else [])
                 if isinstance(row, dict) and str(row.get("room", "")).strip().casefold() in allowed
                 and str(row.get("room", "")).strip().casefold() not in seen]
    tenancy = value.get("tenancy_area_m2")
    tenancy_evidence = str(value.get("tenancy_evidence") or "").strip()[:200]
    tenancy = float(tenancy) if (isinstance(tenancy, (int, float)) and not isinstance(tenancy, bool)
                                 and 1 <= tenancy <= 100000 and tenancy_evidence) else None
    return {"rooms": rooms, "not_found": not_found, "tenancy_area_m2": tenancy, "tenancy_evidence": tenancy_evidence if tenancy else ""}


def validate_wall_style_batch_reply(packet, reply):
    """Validate one complete legend batch; an explicit empty batch is allowed."""
    value = parse_json_reply(reply)
    if not isinstance(value.get("wall_styles"), list):
        raise ValueError("Wall-style reply must contain a wall_styles list.")
    if value["wall_styles"]:
        return {"wall_style_ids": room_outline.validate_wall_style_reply(value, packet.get("summary", [])),
                "uncertain": value.get("uncertain", [])}
    uncertain = value.get("uncertain", [])
    if not isinstance(uncertain, list) or any(type(index) is not int or index < 1 or index > len(packet.get("summary", [])) for index in uncertain):
        raise ValueError("An empty wall-style batch must have a valid uncertain list.")
    return {"wall_style_ids": [], "uncertain": uncertain,
            "notes": str(value.get("notes", "No wall styles in this legend batch."))[:300]}


def validate_boundary_reply(packet, reply):
    value = parse_json_reply(reply)
    edges = value.get("runs", value.get("edges"))
    if not isinstance(edges, list):
        raise ValueError("Boundary reply must contain a runs list.")
    dwelling = packet.get("dwelling") is True
    allowed = ({"external", "adjacent_tenancy", "internal", "unknown"} if dwelling
               else room_outline_boundary_values())
    expected = {int(row["index"]): row for row in packet.get("edges", [])}
    result, seen = [], set()
    for row in edges:
        if not isinstance(row, dict):
            raise ValueError("Boundary reply contains an invalid or repeated edge index.")
        index = row.get("index")
        if type(row.get("run_number")) is int:
            index = row["run_number"] - 1
        elif type(row.get("edge_number")) is int:
            index = row["edge_number"] - 1
        if type(index) is not int or index not in expected or index in seen:
            raise ValueError("Boundary reply contains an invalid or repeated run number.")
        boundary = row.get("boundary")
        if boundary not in allowed:
            raise ValueError("Boundary must be external, adjacent_tenancy (party wall), internal or unknown." if dwelling
                             else "Boundary must be external, mall, adjacent_tenancy, internal or unknown.")
        evidence = str(row.get("evidence", "")).strip()
        shared_question_runs = packet.get("shared_run_indices", packet.get("shared_edges", []))
        if boundary != "unknown" and index not in shared_question_runs and not evidence:
            raise ValueError(f"Run {index + 1} needs quoted evidence for a non-unknown classification.")
        storefront_index = packet.get("storefront_run_index", packet.get("storefront_edge_index"))
        if (index == storefront_index or index in packet.get("storefront_run_indices", [])) and boundary in {"adjacent_tenancy", "internal"}:
            raise ValueError(f"Run {index + 1} is the storefront wall (it matches the storefront elevation), so it "
                             "can't be internal or adjacent_tenancy.")
        result.append({"index": index, "boundary": boundary, "evidence": evidence[:300]})
        seen.add(index)
    if seen != set(expected):
        raise ValueError("Classify every numbered edge, including unknown edges.")
    return {"edges": result}


def room_outline_boundary_values():
    return {"external", "mall", "adjacent_tenancy", "internal", "unknown"}


def storefront_width_matches(total_mm, span_mm):
    """Compare overall elevation width with an inside-face traced span."""
    return (math.isfinite(total_mm) and math.isfinite(span_mm) and span_mm > 0
            and total_mm > 0 and (0 <= total_mm - span_mm <= 600
                                 or abs(total_mm - span_mm) / span_mm <= .02))


# Printed ceiling heights. Ceiling plans: "CH:2600MM", "C.H. 2700", "CLG HT 2400", "CEILING 3000"; elevations and
# sections: "2600AFFL", "2700 MM AFFL". Rotated labels come out of the text layer backwards ("MM0062:HC").
_CEILING_LABEL = re.compile(r"^\s*(?:(?:C\.?\s?H\.?|CLG\.?|C\.\s?L\.)(?:\s*(?:HT|HEIGHT))?\s*[:=@\-]?\s*(\d{4})\s*(?:MM)?|(?:FTC|F\.T\.C\.)\s*[:=@\-]?\s*(\d{4})\s*(?:MM)?|(\d{4})\s*(?:MM)?\s*(?:FTC|F\.T\.C\.)|(?:CEILING(?:\s*(?:HT|HEIGHT))?\s*[:=@\-]?\s*(\d{4})\s*(?:MM)?))\s*$", re.I)
# An open ceiling: "U/S OF SLAB 3750MM", "U/S SOFFIT 3600".
_SOFFIT_LABEL = re.compile(r"^\s*U\s*/\s*S\.?\s*(?:OF\s+)?(?:SLAB|SOFFIT|ROOF|DECK)\s*[:=@\-]?\s*(\d{4})\s*(?:MM)?\s*$", re.I)
_LEVEL_LABEL = re.compile(r"^\s*(\d{4})\s*(?:MM)?\s*(?:AFFL|A\.F\.F\.L\.?|ABOVE\s+FFL)\s*$", re.I)
CEILING_HEIGHT_RANGE_MM = (1800, 8000)


def height_labels(items, kind):
    """The printed height labels on a page, from its text layer: [{"id": "H1", "height_mm", "text", "center", "box"}].
    The height is read from the printed text here, never typed by the AI (it only says which label is which room's)."""
    patterns = (_CEILING_LABEL, _SOFFIT_LABEL) if kind == "ceiling_plan" else (_LEVEL_LABEL,)
    found, seen = [], set()
    for item in [*(items or []), *_joined_words(items)]:
        text = str(item.get("text", "") if isinstance(item, dict) else item)
        for candidate in (text, text[::-1]):
            match = next((m for m in (pattern.match(candidate) for pattern in patterns) if m), None)
            if not match:
                continue
            height = int(next(group for group in match.groups() if group is not None))
            box = item.get("bbox") if isinstance(item, dict) else None
            center = [round((box[0] + box[2]) / 2, 1), round((box[1] + box[3]) / 2, 1)] if isinstance(box, list) and len(box) == 4 else None
            key = (height, tuple(round(value / 5) for value in center) if center else text)
            if CEILING_HEIGHT_RANGE_MM[0] <= height <= CEILING_HEIGHT_RANGE_MM[1] and key not in seen:
                seen.add(key)
                found.append({"id": f"H{len(found) + 1}", "height_mm": height, "text": candidate.strip(), "center": center,
                              **({"box": [round(value, 1) for value in box]} if center else {})})
            break
    return found


def _joined_words(items, max_gap_pt=8.0):
    """Words printed on one line joined into phrases ("U/S" "SLAB" "3750MM" -> "U/S SLAB 3750MM"): the text layer
    often stores a label's words separately. Only horizontal words with boxes are joined."""
    words = sorted((item for item in items or [] if isinstance(item, dict) and isinstance(item.get("bbox"), list)
                    and len(item["bbox"]) == 4 and item.get("orientation", "horizontal") == "horizontal"),
                   key=lambda item: (round(item["bbox"][1]), item["bbox"][0]))
    phrases, current = [], []
    for word in words:
        if current:
            last = current[-1]["bbox"]
            box = word["bbox"]
            if abs(box[1] - last[1]) <= 1.5 and 0 <= box[0] - last[2] <= max_gap_pt:
                current.append(word)
                continue
            if len(current) > 1:
                phrases.append(current)
        current = [word]
    if len(current) > 1:
        phrases.append(current)
    return [{"text": " ".join(str(word.get("text", "")) for word in phrase),
             "bbox": [min(w["bbox"][0] for w in phrase), min(w["bbox"][1] for w in phrase),
                      max(w["bbox"][2] for w in phrase), max(w["bbox"][3] for w in phrase)]} for phrase in phrases]


def validate_ceiling_height_reply(packet, reply):
    """Each room: the printed label(s) of its ceiling, or not shown on this sheet with the reason. Heights come from
    the labels; a room with two ceiling heights lists both with the share of its floor under each."""
    value = parse_json_reply(reply)
    rows = value.get("rooms")
    if not isinstance(rows, list):
        raise ValueError("Return a rooms list.")
    labels = {row["id"]: row for row in packet["labels"]}
    wanted = {name.casefold(): name for name in packet["rooms"]}
    heights, not_shown = {}, {}
    for row in rows:
        name = wanted.get(str(row.get("room", "")).casefold()) if isinstance(row, dict) else None
        if not name:
            raise ValueError(f"Answer for each of these rooms, by name: {sorted(wanted.values())}.")
        ids = row.get("label_ids") or []
        if not isinstance(ids, list) or any(item not in labels for item in ids):
            raise ValueError(f"label_ids must be marked labels on the image: {sorted(labels)}.")
        if not ids:
            reason = " ".join(str(row.get("not_shown") or "").split())
            if len(reason) < 8:
                raise ValueError(f"{name}: give the label of its ceiling, or say why this sheet doesn't show it.")
            not_shown[name] = reason
            continue
        shares = row.get("shares") or [1 / len(ids)] * len(ids)
        if (not isinstance(shares, list) or len(shares) != len(ids)
                or any(type(share) not in (int, float) or share <= 0 for share in shares) or abs(sum(shares) - 1) > .02):
            raise ValueError(f"{name}: shares must give the part of the floor under each label and add up to 1.")
        if len(ids) > 1 and not row.get("shares") and len({labels[item]["height_mm"] for item in ids}) > 1:
            raise ValueError(f"{name} has labels of different heights: give the share of its floor under each.")
        heights[name] = {"height_mm": round(sum(labels[item]["height_mm"] * share for item, share in zip(ids, shares))),
                         "labels": [labels[item]["text"] for item in ids], "shares": shares,
                         "evidence": " ".join(str(row.get("evidence") or "").split())[:200]}
    missing = sorted(set(wanted.values()) - set(heights) - set(not_shown))
    if missing:
        raise ValueError(f"Answer for {', '.join(missing)} too: its label, or why this sheet doesn't show it.")
    return {"heights": heights, "not_shown": not_shown}


ORIENTATIONS = {"N", "NE", "E", "SE", "S", "SW", "W", "NW", "NNE", "ENE", "ESE", "SSE", "SSW", "WSW", "WNW", "NNW"}


def validate_glazing_certificate_reply(packet, reply):
    """A NatHERS or BASIX certificate's windows, transcribed (P8): the window types with their U-value and SHGC, and
    the window schedule (room, window type, height, width, orientation). A sheet with no window table says why."""
    value = parse_json_reply(reply)
    types, windows = value.get("types") or [], value.get("windows") or []
    if not isinstance(types, list) or not isinstance(windows, list):
        raise ValueError("types and windows must be lists.")
    clean_types = {}
    for row in types:
        if not isinstance(row, dict):
            raise ValueError("Each window type must be an object.")
        window_id = " ".join(str(row.get("window_id") or "").split())[:40]
        u_value, shgc = row.get("u_value"), row.get("shgc")
        if not window_id:
            raise ValueError("Each window type needs its window ID as printed.")
        if type(u_value) not in (int, float) or not 0.5 <= u_value <= 7.5:
            raise ValueError(f"{window_id}: the U-value must be the printed number, 0.5 to 7.5 W/m²K.")
        if type(shgc) not in (int, float) or not 0.05 <= shgc <= 0.95:
            raise ValueError(f"{window_id}: the SHGC must be the printed number, 0.05 to 0.95.")
        clean_types[window_id] = {"window_id": window_id, "description": " ".join(str(row.get("description") or "").split())[:120],
                                  "u_value": float(u_value), "shgc": float(shgc)}
    clean_windows = []
    for row in windows:
        if not isinstance(row, dict):
            raise ValueError("Each window must be an object.")
        window_id = " ".join(str(row.get("window_id") or "").split())[:40]
        location = " ".join(str(row.get("location") or "").split())[:60]
        height, width = row.get("height_mm"), row.get("width_mm")
        orientation = str(row.get("orientation") or "").strip().upper()
        if not location:
            raise ValueError("Each window needs its location (room) as printed.")
        if window_id not in clean_types:
            raise ValueError(f"{location}: window ID {window_id!r} must be one of the window types listed: {sorted(clean_types)}.")
        if any(type(size) not in (int, float) or not 100 <= size <= 12000 for size in (height, width)):
            raise ValueError(f"{location} {window_id}: height_mm and width_mm must be the printed sizes in mm.")
        if orientation and orientation not in ORIENTATIONS:
            raise ValueError(f"{location} {window_id}: orientation must be a compass direction as printed (N, NE, ...).")
        clean_windows.append({"location": location, "window_id": window_id, "height_mm": float(height),
                              "width_mm": float(width), "orientation": orientation})
    not_shown = " ".join(str(value.get("not_shown") or "").split())[:200]
    if not clean_types and len(not_shown) < 8:
        raise ValueError("Give the window types with their U-value and SHGC, or say in not_shown why this sheet has none.")
    return {"certificate": str(value.get("certificate") or "")[:20], "dwelling": " ".join(str(value.get("dwelling") or "").split())[:40],
            "types": list(clean_types.values()), "windows": clean_windows, "not_shown": not_shown}


STOREY_HEIGHT_M = 3.3         # a building drawn with no height is taken as one storey (user decision 2026-10-26)
OPPOSITE_KINDS = ("building", "open", "inside_building", "not_shown")


def surroundings_prompt(walls, context_titles):
    """What stands outside each numbered outside wall (user decision 2026-10-26: one call per plan with outside walls)."""
    return ("Image 1 is the tenancy plan with its outside walls numbered in red. The other images are "
            + ", ".join(context_titles) + ". For each numbered wall (the direction it faces is given), say what stands "
            "opposite it outside, in that direction: a building, open ground (street, car park, park, open space), "
            "inside_building when the site plan shows the wall isn't really outside (another tenancy, a mall or another part "
            "of the same building is there), or not_shown when these drawings don't show it. For a building: distance_m from the wall to the building's "
            "face (printed, or measured with the drawing's scale bar or printed scale), height_m if printed or shown on "
            "an elevation (to its roof or parapet), else storeys if labelled (e.g. \"2 STOREY\"), else null; full_length "
            "= true when it runs along the whole wall. Find the tenancy on the site plan and judge directions by the site "
            "plan's own north arrow (it may be turned differently from the tenancy plan). Don't guess a value that isn't "
            "shown: use null. Quote what you used "
            "as evidence. JSON only: {\"walls\":[{\"wall_number\":int,\"opposite\":\"building|open|not_shown\","
            "\"distance_m\":number|null,\"height_m\":number|null,\"storeys\":int|null,\"full_length\":bool,"
            "\"evidence\":string}]}\n\n"
            + json.dumps({"walls": walls}, ensure_ascii=False, separators=(",", ":")))


def house_boundaries_prompt(packet):
    return ("For each numbered outside wall of this house, choose outside, adjacent_tenancy (a wall shared with the "
            "neighbouring dwelling, also called a party wall), inside the house, or unknown. A party wall has zero "
            "temperature difference, as it does now. Quote drawing evidence for each answer. "
            "Return the shared-wall choice as adjacent_tenancy internally. JSON only: "
            "{\"runs\":[{\"run_number\":int,\"boundary\":"
            "\"external|adjacent_tenancy|internal|unknown\",\"evidence\":string}]}\n\n"
            + json.dumps({key: value for key, value in packet.items() if key != "dwelling"},
                         ensure_ascii=False, separators=(",", ":")))


def validate_surroundings_reply(packet, reply):
    """Every asked wall answered; numbers within plain bounds. A building with no height is one storey; with no
    distance it can't shade anything and is kept as unmeasured."""
    value = parse_json_reply(reply)
    rows = value.get("walls")
    asked = {int(number) for number in packet.get("walls", {})}
    if not isinstance(rows, list):
        raise ValueError("Reply must contain a walls list.")
    result = {}
    for row in rows:
        if not isinstance(row, dict) or type(row.get("wall_number")) is not int or row["wall_number"] not in asked:
            raise ValueError(f"wall_number must be one of the numbered outside walls: {sorted(asked)}.")
        opposite = str(row.get("opposite") or "").casefold()
        if opposite not in OPPOSITE_KINDS:
            raise ValueError("opposite must be building, open, inside_building or not_shown.")
        evidence = " ".join(str(row.get("evidence") or "").split())[:300]
        if opposite != "not_shown" and len(evidence) < 10:
            raise ValueError(f"Wall {row['wall_number']}: give the drawing evidence for what is opposite.")
        def number(key, low, high):
            item = row.get(key)
            if item is None or opposite != "building":
                return None
            if isinstance(item, bool) or not isinstance(item, (int, float)) or not math.isfinite(item) or not low <= item <= high:
                raise ValueError(f"Wall {row['wall_number']}: {key} must be between {low:g} and {high:g}, or null.")
            return float(item)
        distance, height, storeys = number("distance_m", 0.5, 300), number("height_m", 2, 300), number("storeys", 1, 80)
        if height is not None:
            height_basis = "printed or shown on an elevation"
        elif storeys is not None:
            height, height_basis = round(storeys * STOREY_HEIGHT_M, 2), f"{int(storeys)} storeys × {STOREY_HEIGHT_M:g} m"
        elif opposite == "building":
            height, height_basis = STOREY_HEIGHT_M, f"height not shown: one storey assumed ({STOREY_HEIGHT_M:g} m)"
        else:
            height_basis = ""
        result[row["wall_number"]] = {"opposite": opposite, "distance_m": distance, "height_m": height,
                                      "height_basis": height_basis, "full_length": bool(row.get("full_length", True)),
                                      "evidence": evidence}
    missing = sorted(asked - set(result))
    if missing:
        raise ValueError(f"Answer for wall(s) {missing} too (not_shown when the drawings don't show it).")
    return {"walls": result}


def validate_storefront_wall_reply(packet, reply):
    """Which numbered outside wall(s) each storefront elevation shows. A shopfront elevation always shows at least one
    (user decision 2026-10-20: the AI always places the storefront); an overall width it reads must match the walls."""
    value = parse_json_reply(reply)
    rows = value.get("elevations")
    if not isinstance(rows, list) or not rows:
        raise ValueError("Say which numbered outside wall each storefront elevation shows.")
    spans = {int(number): float(span) for number, span in packet["run_spans_m"].items()}
    titles = {int(page): str(title) for page, title in packet["elevation_titles"].items()}
    result = {}
    for row in rows:
        if not isinstance(row, dict) or row.get("page") not in titles:
            raise ValueError(f"Each answer needs the page of one of the elevations: {sorted(titles)}.")
        numbers, evidence = row.get("run_numbers"), " ".join(str(row.get("evidence") or "").split())
        if not isinstance(numbers, list) or any(type(n) is not int or n not in spans for n in numbers):
            raise ValueError(f"run_numbers must list the numbered outside walls the elevation shows: {sorted(spans)}.")
        if not numbers and re.search(r"\b(?:shopfront|storefront)\b", titles[row["page"]], re.I) and not packet.get("allow_none"):
            raise ValueError(f"Page {row['page']} is the storefront elevation: it shows at least one of the numbered walls "
                             "(look for the entry doors and glazing on the plan, and the street or mall it faces).")
        if len(evidence) < 10:
            raise ValueError("Give the drawing evidence for each choice (doors, glazing, street or mall, gridlines, width).")
        width = row.get("overall_width_mm")
        if width is not None:
            if type(width) not in (int, float) or not math.isfinite(width) or width <= 0:
                raise ValueError("overall_width_mm must be a positive number, or null when it isn't printed.")
            total = sum(spans[n] for n in numbers) * 1000
            if numbers and not storefront_width_matches(float(width), total):
                raise ValueError(f"The elevation's overall width ({width:g} mm) doesn't match wall(s) {numbers} "
                                 f"({total / 1000:.2f} m). Check which walls it shows: a front split by a setback or a "
                                 "column can be more than one numbered wall.")
        faces = row.get("faces")
        if numbers and faces not in {"street", "mall"}:
            raise ValueError(f"Page {row['page']}: say whether the storefront faces a street (outside) or the inside of "
                             "a shopping centre (mall).")
        result[row["page"]] = {"run_indices": sorted({n - 1 for n in numbers}), "faces": faces if numbers else None,
                               "overall_width_mm": width, "evidence": evidence}
    missing = sorted(set(titles) - set(result))
    if missing:
        raise ValueError(f"Say which wall elevation page(s) {missing} show.")
    return {"elevations": result}


def validate_opening_reply(packet, reply):
    value = parse_json_reply(reply)
    panels = value.get("panels")
    if not isinstance(panels, list):
        raise ValueError("Opening reply must contain a panels list.")
    text_layer = [str(item) for item in packet.get("text_layer", [])]
    edge_width = float(packet.get("edge_length_mm", 0))
    total = value.get("total_width_mm")
    total_text = str(value.get("total_width_text") or "")
    if type(total) not in (int, float) or total <= 0:
        raise ValueError("A positive printed shopfront total width is required.")
    # Dimensions drawn as outlines aren't in the text layer (Butcher Buffet's storefront elevation, 2026-10-21): such
    # a value is accepted as read from the image, labelled so, when the independent checks hold: the total matches
    # the traced storefront wall, and the glazed plus excluded widths add up to it.
    def in_text_layer(text):
        return bool(text_layer) and any(str(text).casefold() in line.casefold() for line in text_layer)
    image_read = not total_text or not in_text_layer(total_text)
    if not storefront_width_matches(total, edge_width):
        raise ValueError("The printed elevation total must match the traced storefront edge within 2% or exceed it by no more than 600 mm.")
    result, width_sum = [], 0.0
    ceiling = float(packet.get("ceiling_height_mm") or 0)
    excluded = deepcopy(value.get("excluded", []))
    if not isinstance(excluded, list) or any(not isinstance(item, dict) for item in excluded):
        raise ValueError("excluded must be a list of objects.")
    excluded_width_sum = 0.0
    has_unmeasured_excluded = False
    for item in excluded:
        width = item.get("width_mm")
        if width is None:
            has_unmeasured_excluded = True
        elif type(width) not in (int, float) or not math.isfinite(width) or width <= 0:
            raise ValueError("Each stated excluded width must be a positive number of millimetres.")
        else:
            excluded_width_sum += float(width)
    for index, panel in enumerate(panels):
        if not isinstance(panel, dict):
            raise ValueError("Every glazed panel must be an object.")
        width, sill, head = panel.get("width_mm"), panel.get("sill_mm"), panel.get("head_mm")
        printed = panel.get("printed_text") if isinstance(panel.get("printed_text"), list) else []
        source = ("printed_text" if panel.get("source", "printed_text") != "read_from_image" and printed
                  and all(in_text_layer(text) for text in printed) else "read_from_image")
        image_read = image_read or source == "read_from_image"
        if width is None:
            excluded.append({"label": str(panel.get("label", f"Panel {index + 1}")),
                             "why": "Panel width is not printed; panel was not applied."})
            has_unmeasured_excluded = True
            continue
        if type(width) not in (int, float) or width <= 0:
            raise ValueError("Each applied glazing panel needs a positive printed width.")
        if sill is None:
            sill, sill_assumption = 0.0, "Assumed glass to floor"
        else:
            sill_assumption = ""
        if head is None:
            head, head_assumption = ceiling, "Assumed glass to ceiling"
        else:
            head_assumption = ""
        if type(sill) not in (int, float) or type(head) not in (int, float) or head <= sill or head <= 0:
            raise ValueError("Glazing head height must be above its sill height.")
        head_read = float(head)
        capped = head > ceiling > 0
        if capped:
            head = ceiling
            head_assumption = "Head above ceiling; capped at ceiling height"
        result.append({"panel_index": index + 1, "width_mm": float(width), "sill_mm": float(sill),
                       "head_mm": float(head), "head_read_mm": head_read, "source": source, "printed_text": printed,
                       "sill_assumption": sill_assumption, "head_assumption": head_assumption})
        width_sum += float(width)
    if width_sum > total + 1e-6:
        raise ValueError("Glazed panel widths cannot exceed the printed total width.")
    notes = []
    if image_read:
        if has_unmeasured_excluded:
            notes.append("Some widths were read from the image and an excluded part has no width, so the sum check was skipped.")
        elif abs(width_sum + excluded_width_sum - total) / total > .05:
            raise ValueError("Widths read from the image: the glazed and excluded widths must add up to the total within "
                             f"5% (they add up to {width_sum + excluded_width_sum:g} mm of {total:g} mm). List every part "
                             "of the front, glazed or not.")
    return {"total_width_mm": float(total), "total_width_text": total_text, "panels": result,
            "excluded": excluded, "notes": notes, "read_from_image": image_read, "shade": _opening_shade_reply(value.get("shade"))}


SHADE_KINDS = ("awning", "verandah", "canopy", "eave", "balcony")


def _opening_shade_reply(raw):
    """The awning/verandah/canopy over the shopfront, from the same reply (user decision 2026-10-25: read in this
    step, no extra call). None when the reply has none or says "none"; an unprinted depth or height stays null."""
    if raw is None or (isinstance(raw, dict) and str(raw.get("kind", "")).casefold() in {"", "none"}):
        return None
    if not isinstance(raw, dict) or str(raw.get("kind", "")).casefold() not in SHADE_KINDS:
        raise ValueError(f"shade.kind must be one of {', '.join(SHADE_KINDS)} or none.")
    def millimetres(key):
        value = raw.get(key)
        if value is None:
            return None
        if type(value) not in (int, float) or not math.isfinite(value) or not 0 < value <= 10000:
            raise ValueError(f"shade.{key} must be a positive number of millimetres (at most 10,000), or null when not printed.")
        return float(value)
    printed = raw.get("printed_text") if isinstance(raw.get("printed_text"), list) else []
    return {"kind": str(raw["kind"]).casefold(), "depth_mm": millimetres("depth_mm"), "underside_mm": millimetres("underside_mm"),
            "full_width": bool(raw.get("full_width", True)), "printed_text": [str(item)[:120] for item in printed][:4]}


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")).hexdigest()


def parse_json_reply(reply):
    text = str(reply or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.I)
    try:
        value = json.loads(text)
    except json.JSONDecodeError as error:
        raise ValueError(f"Reply must be valid JSON: {error.msg}.") from error
    if not isinstance(value, dict):
        raise ValueError("Reply must be a JSON object.")
    return value


def build_site_packet(ai_input, spatial_ocr, building_evidence, page_inventory=None):
    context = site_location_resolution.infer_pdf_context(ai_input, spatial_ocr, building_evidence)
    excerpts = []
    for group in ("address_candidates", "site_name_candidates", "excluded_address_candidates"):
        for row in context.get(group, []):
            source = row.get("source", {})
            excerpt = source.get("excerpt", "")
            if excerpt:
                excerpts.append({"page": source.get("page"), "drawing_number": source.get("drawing_number", ""),
                                 "text": excerpt, "clue_type": group})
    inventory_pages = (page_inventory or {}).get("pages", {})
    inventory_rows = ((int(key) + 1 if str(key).isdigit() else None, row)
                      for key, row in inventory_pages.items()) if isinstance(inventory_pages, dict) else ((None, row) for row in inventory_pages)
    for inventory_page, page_row in inventory_rows:
        if not isinstance(page_row, dict):
            continue
        page_number = page_row.get("page", inventory_page)
        for fact in page_row.get("information", []):
            if fact.get("kind") == "location_orientation" and fact.get("what"):
                excerpts.append({"page": page_number, "drawing_number": page_row.get("drawing_number", ""),
                                 "text": str(fact["what"]), "clue_type": "site_location_fact"})
    unique = {(row["page"], row["text"]): row for row in excerpts}
    excerpts = sorted(unique.values(), key=lambda row: (row["page"] or 0, row["clue_type"], row["text"]))
    candidates = []
    for group, kind in (("site_name_candidates", "tenancy_in_centre"), ("address_candidates", "street_address")):
        for row in context.get(group, []):
            source = row.get("source", {})
            text = source.get("excerpt", "")
            if text:
                candidates.append({"text": text, "page": source.get("page"), "kind": kind,
                                   "confidence": float(row.get("confidence") or 0), "candidate_id": row.get("candidate_id", "")})
    top_candidate = max(candidates, key=lambda row: row["confidence"]) if candidates else None
    packet = {"task": "P1_site", "excerpts": excerpts, "rule_based_top_candidate": top_candidate}
    prompt = (
        "Here are short excerpts from the title blocks and notes of one drawing set, each with its page number. "
        "Decide which excerpt names the project site (a street address, or a tenancy in a named centre or building), "
        "and which addresses belong to consultants (architect, engineer, builder offices). Use only the excerpts given; "
        "do not add a suburb, postcode or state that is not printed. If no excerpt names the site, return \"site\": null.\n"
        'JSON only: {"site": {"text": string, "page": int, "kind": "street_address"|"tenancy_in_centre"} | null, '
        '"consultant_addresses": [{"text": string, "page": int, "why": string}]}\n\n'
        + json.dumps(packet["excerpts"], ensure_ascii=False, separators=(",", ":"))
    )
    return packet, prompt


def validate_site_reply(packet, reply):
    value = parse_json_reply(reply)
    excerpts = packet.get("excerpts", [])
    site = value.get("site")
    if site is not None:
        if not isinstance(site, dict) or site.get("kind") not in {"street_address", "tenancy_in_centre"}:
            raise ValueError("site must be null or an object with a supported kind.")
        text, page = str(site.get("text", "")).strip(), site.get("page")
        submitted_text = text
        page_excerpts = [str(row.get("text", "")) for row in excerpts if row.get("page") == page]
        site_facts = [str(row.get("text", "")) for row in excerpts if row.get("clue_type") == "site_location_fact"
                      and row.get("text", "").casefold().startswith("site is")]
        parcel_pattern = r"\bLot\s+\d+\s+(?:DP|SP)\s*\d+\b"
        parcel = next((match.group(0) for excerpt in page_excerpts
                       for match in re.finditer(parcel_pattern, excerpt, re.I)), "")
        if not parcel:
            address_core = re.sub(r"\s+Lot\s*$", "", text, flags=re.I).rstrip(" ,")
            parcel = next((match.group(0) for excerpt in site_facts if address_core.casefold() in excerpt.casefold()
                           for match in re.finditer(parcel_pattern, excerpt, re.I)), "")
        if parcel and not re.search(r"\bLot\s+\d+\s+(?:DP|SP)\s*\d+\b", text, re.I):
            text = re.sub(r"\s+Lot\s*$", "", text, flags=re.I).rstrip(" ,") + " " + parcel
        else:
            text = re.sub(r"\s+Lot\s*$", "", text, flags=re.I).rstrip(" ,")
        site = {**site, "text": text}
        page_evidence = " ".join(page_excerpts)
        cited_text = any(row.get("page") == page and submitted_text in row.get("text", "") for row in excerpts)
        parcel_is_cited = not parcel or parcel in page_evidence or any(parcel in excerpt for excerpt in site_facts)
        if not text or type(page) is not int or not cited_text or not parcel_is_cited:
            raise ValueError("Site text must be an exact substring of a supplied excerpt on the cited page.")
    consultants = value.get("consultant_addresses", [])
    if not isinstance(consultants, list):
        raise ValueError("consultant_addresses must be a list.")
    checked_consultants = []
    for row in consultants:
        if not isinstance(row, dict) or not str(row.get("why", "")).strip():
            raise ValueError("Each consultant address needs text, page and a reason.")
        text, page = str(row.get("text", "")).strip(), row.get("page")
        if not text or type(page) is not int or not any(item.get("page") == page and text in item.get("text", "") for item in excerpts):
            raise ValueError("Consultant address text must be an exact substring of a supplied excerpt on the cited page.")
        if site and text == str(site.get("text", "")).strip() and page == site.get("page"):
            raise ValueError("The site excerpt cannot also be classified as a consultant address.")
        checked_consultants.append({"text": text, "page": page, "why": str(row["why"]).strip()[:300]})
    return {"site": deepcopy(site), "consultant_addresses": checked_consultants}


def site_cross_check(packet, validated):
    candidate = packet.get("rule_based_top_candidate")
    site = validated.get("site")
    if not candidate:
        return {"status": "unavailable", "reason": "No rule-based site candidate was produced."}
    normalise = lambda value: " ".join(str(value or "").casefold().split())
    ai_text, candidate_text = normalise((site or {}).get("text")), normalise(candidate.get("text"))
    agrees = bool(site and ai_text and candidate_text and (ai_text in candidate_text or candidate_text in ai_text))
    if not agrees:
        street = re.compile(r"\b(\d+[a-z]?)\s+([a-z][a-z\s]+?)\s+(road|rd|street|st|avenue|ave|drive|dr|lane|ln)\b", re.I)
        ai_street, rule_street = street.search(ai_text), street.search(candidate_text)
        if ai_street and rule_street and ai_street.groups() == rule_street.groups():
            suburb = lambda text, match: re.split(r"\b(?:lot|dp|plan|nsw|\d{4})\b", text[match.end():].lstrip(" ,"), 1)[0].strip(" ,")
            ai_suburb, rule_suburb = suburb(ai_text, ai_street), suburb(candidate_text, rule_street)
            agrees = bool(ai_suburb and rule_suburb and min(len(ai_suburb), len(rule_suburb)) >= 4
                          and (ai_suburb.startswith(rule_suburb) or rule_suburb.startswith(ai_suburb)))
    return {"status": "agrees" if agrees else "disagrees",
            "rule_based_candidate": {key: candidate.get(key) for key in ("text", "page", "kind", "confidence")},
            "ai_site": deepcopy(site)}


def plan_pages(ai_input):
    pages = (ai_input or {}).get("drawing_set", {}).get("pages", [])
    selected = []
    for row in pages:
        if not isinstance(row, dict):
            continue
        role = str(row.get("plan_role", "")).casefold()
        kind = str(row.get("type", row.get("sheet_classification", ""))).casefold()
        plan_roles = {"main_floor_plan", "primary_geometry_plan", "supporting_geometry_plan", "enlarged_plan",
                      "floor_plan", "reflected_ceiling_plan", "reflected_ceiling_or_service_plan",
                      "services_or_lighting_plan", "services_plan", "existing_hvac_plan",
                      "existing_hvac_or_services_plan", "architect_lighting_plan", "architect_electrical_plan"}
        title = str(row.get("title", "")).casefold()
        if (kind in plan_roles or role in plan_roles or "floor_plan" in kind
                or re.search(r"\b(?:floor|reflected ceiling|rcp|services?|mechanical|electrical|lighting|hydraulic)\s+plans?\b", title)):
            selected.append(row)
    return sorted({row.get("page"): row for row in selected if type(row.get("page")) is int}.values(), key=lambda row: row["page"])


def _page_screenshot(root, page):
    packet = Path(root) / "chatgpt_packet" / "screenshots"
    matches = sorted(packet.glob(f"page_{int(page):03d}_*.png"))
    if not matches:
        fallback = packet / f"page_{int(page):03d}.png"
        if fallback.is_file():
            return fallback
        return None
    return matches[0]


NORTH_CROP_DEFAULTS = (      # (left, top, right, bottom) as page fractions, in the order they are tried
    (.62, .62, 1, 1),         # bottom-right corner and title block
    (0, .78, .62, 1),         # the rest of a bottom title-block band (sets 16 and 18 put the arrow there)
    (.62, 0, 1, .38),         # top-right corner
    (0, 0, .38, .38),         # top-left corner
)
NORTH_WORD_BOX = (.22, .16)   # a crop this share of the page around a printed "NORTH"
NOT_AN_ARROW_AFTER = {"elevation", "elevations", "east", "west", "boundary", "side", "facing", "wall", "facade", "façade",
                      "western", "eastern", "and", "&", "-", "of", "to"}


def north_crop_boxes(width, height, word_points=()):
    """Up to three title-block/corner crops in full-page pixel coordinates. A printed "NORTH" (an arrow's label, e.g.
    "PROJECT NORTH") gets its own crop first, then the corners and title-block band that don't already hold one."""
    boxes = []
    for fx, fy in list(word_points)[:2]:
        half_w, half_h = NORTH_WORD_BOX[0] / 2, NORTH_WORD_BOX[1] / 2
        left = min(max(fx - half_w, 0), 1 - NORTH_WORD_BOX[0])
        top = min(max(fy - half_h, 0), 1 - NORTH_WORD_BOX[1])
        boxes.append((left, top, left + NORTH_WORD_BOX[0], top + NORTH_WORD_BOX[1]))
    for box in NORTH_CROP_DEFAULTS:
        if len(boxes) >= 3:
            break
        if any(box[0] <= fx <= box[2] and box[1] <= fy <= box[3] for fx, fy in word_points):
            continue
        boxes.append(box)
    return [(round(width * l), round(height * t), round(width * r), round(height * b)) for l, t, r, b in boxes[:3]]


def north_word_points(pdf_path, page, root=None):
    """Page fractions (x, y) of a printed "NORTH" that labels an arrow, title-block band first; none for a scan or an
    unreadable PDF. "NORTH ELEVATION", "north boundary" and the like aren't arrow labels.

    Read once per page of each version of the PDF: the north questions are rebuilt every round of drawing questions,
    and reading a page's words took about 9 s on a 30-sheet house set (Turramurra 2026-11-18)."""
    try:
        stat = Path(str(pdf_path)).stat()
    except (OSError, TypeError, ValueError):
        return []
    if root is not None:
        # The job's saved page words (pdf_page_text_cache, the same pdfplumber words): a fresh process, such as the job
        # worker of each drawing-questions run, parsed the plan pages again otherwise, about 5 s on Mosman (2026-11-30).
        try:
            from backend import pdf_page_text_cache
            text = pdf_page_text_cache.PdfText(root, pdf_path)
            words, size = text.words(int(page)), text.size(int(page))
            if words is not None and size:
                return _north_points([{"text": word["text"], "x0": word["bbox"][0], "top": word["bbox"][1],
                                       "x1": word["bbox"][2], "bottom": word["bbox"][3]} for word in words], *size)
        except Exception:      # any cache or PDF failure: read the page directly as before
            pass
    return list(_cached_north_word_points(str(pdf_path), stat.st_mtime_ns, stat.st_size, getattr(stat, "st_ino", 0), int(page)))


@lru_cache(maxsize=64)
def _cached_north_word_points(pdf_path, _mtime_ns, _size, _inode, page):
    return tuple(_read_north_word_points(pdf_path, page))


def _read_north_word_points(pdf_path, page):
    try:
        import pdfplumber
        with pdfplumber.open(str(pdf_path)) as pdf:
            sheet = pdf.pages[page - 1]
            words = sheet.extract_words()
            width, height = float(sheet.width), float(sheet.height)
    except Exception:
        return []
    return _north_points(words, width, height)


def _north_points(words, width, height):
    points = []
    for index, word in enumerate(words):
        if word["text"].strip(".:").casefold() != "north":
            continue
        following = words[index + 1]["text"].casefold() if index + 1 < len(words) else ""
        if following in NOT_AN_ARROW_AFTER:
            continue
        points.append(((word["x0"] + word["x1"]) / 2 / width, (word["top"] + word["bottom"]) / 2 / height))
    return sorted(points, key=lambda point: -point[1])[:2]      # title blocks sit low on the sheet


def crop_to_page(point, crop):
    """Map resized crop pixels back to page pixels using its saved transform."""
    x, y = point
    box = crop["page_bbox"]
    return [box[0] + float(x) * box[2] / crop["width_px"],
            box[1] + float(y) * box[3] / crop["height_px"]]


def make_north_crops(root, page, output_dir):
    try:
        from PIL import Image
    except ImportError as error:
        raise ValueError("North-arrow crop generation requires the bundled Pillow image library.") from error
    source = _page_screenshot(root, page)
    if not source:
        raise ValueError(f"No full-resolution page render is available for page {page}; the north task is blocked.")
    crops, rows = [], []
    with Image.open(source) as original:
        image = original.convert("RGB")
        width, height = image.size
        source_pdf = (json.loads((Path(root) / "ai_input.json").read_text(encoding="utf-8")) if (Path(root) / "ai_input.json").exists()
                      else {}).get("source_pdf") or ""
        words = north_word_points(source_pdf, page, root) if source_pdf and Path(source_pdf).is_file() else []
        for index, box in enumerate(north_crop_boxes(width, height, words)):
            left, top, right, bottom = box
            region = image.crop(box)
            scale = min(1.0, 1024.0 / max(region.size))
            size = (max(1, round(region.width * scale)), max(1, round(region.height * scale)))
            if size != region.size:
                region = region.resize(size)
            output_dir.mkdir(parents=True, exist_ok=True)
            target = output_dir / f"crop-{index + 1}.png"
            region.save(target, format="PNG", optimize=True)
            crop = {"crop_index": index, "file": target.name,
                    "page_bbox": [left, top, right - left, bottom - top],
                    "width_px": size[0], "height_px": size[1],
                    "source_width_px": width, "source_height_px": height}
            crops.append(crop)
            rows.append(target)
    return crops, rows


def north_prompt(packet):
    return (
        "These images are crops of one architectural plan page. Find the north arrow (an arrow, a needle in a circle, "
        "or an N with a pointer). Give the pixel position of its tail and tip in the crop where you see it. If there is "
        "no north arrow, or you cannot tell which end is the tip, return \"found\": false. Do not use the sheet orientation, "
        "text direction or building shape. Coordinates are pixels in the attached crop; choose only a listed crop_index. "
        "label: what the arrow is marked as: true (TN, True North), project (PN, Project North), magnetic (MN, Magnetic "
        "North), grid (GN, MGA/Grid North) or unlabelled (just N or no mark). When a sheet shows more than one north arrow, "
        "give the true-north one. declination_deg: a magnetic declination printed beside the arrow (e.g. MN 12°30'E = "
        "12.5; west negative), else null.\n"
        'JSON only: {"found": bool, "crop_index": int|null, "tail_px": [x,y]|null, "tip_px": [x,y]|null, '
        '"labelled_north": bool, "label": "true|project|magnetic|grid|unlabelled", "declination_deg": number|null, '
        '"description": string}\n\n'
        + json.dumps({"page": packet["page"], "crops": [{key: crop[key] for key in ("crop_index", "width_px", "height_px")} for crop in packet["crops"]]}, separators=(",", ":"))
    )


NORTH_LABELS = ("true", "project", "magnetic", "grid", "unlabelled")


def _north_label(value):
    """The arrow's label and any printed declination (user decision 2026-10-26: an unlabelled arrow is true north; a
    project-north arrow isn't used; a magnetic one is corrected to true north)."""
    label = str(value.get("label") or "unlabelled").casefold()
    if label not in NORTH_LABELS:
        raise ValueError(f"label must be one of {', '.join(NORTH_LABELS)}.")
    declination = value.get("declination_deg")
    if declination is not None and (isinstance(declination, bool) or not isinstance(declination, (int, float))
                                    or not math.isfinite(declination) or abs(declination) > 30):
        raise ValueError("declination_deg must be a number of degrees between -30 and 30 (east positive), or null.")
    return {"label": label, "declination_deg": float(declination) if declination is not None and label == "magnetic" else None}


def validate_north_reply(packet, reply):
    value = parse_json_reply(reply)
    if type(value.get("found")) is not bool:
        raise ValueError("found must be true or false.")
    if not value["found"]:
        if any(value.get(field) is not None for field in ("crop_index", "tail_px", "tip_px")):
            raise ValueError("When found is false, crop_index, tail_px and tip_px must be null.")
        return {"found": False, "description": str(value.get("description", ""))[:300], "labelled_north": bool(value.get("labelled_north"))}
    labelled = _north_label(value)
    index = value.get("crop_index")
    crop = next((row for row in packet.get("crops", []) if row.get("crop_index") == index), None)
    if crop is None:
        raise ValueError("crop_index must identify one supplied crop.")
    points = []
    for name in ("tail_px", "tip_px"):
        point = value.get(name)
        if (not isinstance(point, list) or len(point) != 2 or
                any(isinstance(item, bool) or not isinstance(item, (int, float)) or not math.isfinite(item) for item in point)):
            raise ValueError(f"{name} must be a finite [x, y] crop-pixel pair.")
        if not (0 <= point[0] < crop["width_px"] and 0 <= point[1] < crop["height_px"]):
            raise ValueError(f"{name} must lie inside the selected crop.")
        points.append(point)
    if math.dist(*points) < 2:
        raise ValueError("North-arrow tail and tip must be distinct points at least 2 crop pixels apart.")
    page_points = [crop_to_page(point, crop) for point in points]
    bearing = reviewer_room_geometry.page_up_bearing_from_north_arrow(page_points)
    return {"found": True, "crop_index": index, "tail_px": points[0], "tip_px": points[1],
            "tail_page_px": page_points[0], "tip_page_px": page_points[1], "plan_up_azimuth_deg": bearing,
            "labelled_north": bool(value.get("labelled_north")), **labelled,
            "description": str(value.get("description", ""))[:300]}


SURVEY_TOLERANCE_DEG = 10.0   # an arrow read within 10° of the boundary bearings' axis is that axis


def true_north(validated, site_declination_deg=None, survey_axis=None):
    """(page-up bearing from true north, basis) for a validated north answer, or (None, basis) when it can't be used:
    no arrow, or a project-north arrow the survey bearings don't confirm. A magnetic arrow is corrected by its printed
    declination, else the site's (ai/magnetic.py); with neither it is used as drawn and the basis says so.

    `survey_axis` is ai/survey_bearings.axis() for the drawing set: the sheet's orientation from its boundary bearings,
    exact but either way round. An arrow within 10° of it takes the bearings' exact angle (an arrow read from an image
    is good to a few degrees). A project-north arrow is used only when the bearings confirm it this way: then it is
    the site's true orientation, not a convenience rotation (extends the user's 2026-10-26 rule, 2026-11-15)."""
    if not isinstance(validated, dict) or not validated.get("found"):
        return None, {"label": "", "reason": "No north arrow on this sheet."}
    label = validated.get("label") or "unlabelled"
    bearing = float(validated["plan_up_azimuth_deg"])
    axis_deg = (survey_axis or {}).get("axis_deg")
    if label == "project":
        if axis_deg is not None:
            from ai import survey_bearings
            refined, difference = survey_bearings.refine(bearing, axis_deg, SURVEY_TOLERANCE_DEG)
            if refined is not None:
                return refined, {"label": label, "survey_axis_deg": axis_deg, "arrow_deg": round(bearing, 2),
                                 "reason": f"Project-north arrow confirmed by the survey's boundary bearings ({difference:.1f}° apart); "
                                           f"the bearings' exact angle is used."}
            return None, {"label": label, "survey_axis_deg": axis_deg, "arrow_deg": round(bearing, 2),
                          "reason": f"Project-north arrow {difference:.0f}° from the survey's boundary bearings: not used for the sun."}
        return None, {"label": label, "reason": "Only a project-north arrow: not used for the sun (a true-north arrow is looked for on other sheets)."}
    found_bearing, basis = _arrow_true_north(label, bearing, validated, site_declination_deg)
    if axis_deg is None or found_bearing is None:
        return found_bearing, basis
    from ai import survey_bearings
    refined, difference = survey_bearings.refine(found_bearing, axis_deg, SURVEY_TOLERANCE_DEG)
    if refined is None:
        return found_bearing, {**basis, "survey_axis_deg": axis_deg,
                               "reason": basis["reason"] + f" The survey's boundary bearings are {difference:.0f}° away; the arrow is used."}
    return refined, {**basis, "survey_axis_deg": axis_deg, "arrow_deg": round(found_bearing, 2),
                     "reason": basis["reason"] + f" Refined to the survey's boundary bearings ({difference:.1f}° from the arrow as read)."}


def _arrow_true_north(label, bearing, validated, site_declination_deg):
    """The arrow's own true-north bearing and basis, before any survey refinement."""
    if label == "magnetic":
        printed = validated.get("declination_deg")
        declination = printed if printed is not None else site_declination_deg
        if declination is None:
            return bearing, {"label": label, "declination_deg": None, "declination_source": "",
                             "reason": "Magnetic north arrow; the site's declination isn't known, so it is used as drawn."}
        source = "printed on the drawing" if printed is not None else "World Magnetic Model 2025 at the site"
        return round((bearing + declination) % 360, 3), {
            "label": label, "declination_deg": round(float(declination), 2), "declination_source": source,
            "reason": f"Magnetic north arrow corrected to true north by {declination:+.1f}° ({source})."}
    reason = {"true": "True-north arrow.", "grid": "Grid (MGA) north arrow, within about 2° of true north; used as true north.",
              "unlabelled": "North arrow with no label; taken as true north (the usual Australian convention)."}[label]
    return bearing, {"label": label, "reason": reason}


def angular_difference(a, b):
    return abs((float(a) - float(b) + 180) % 360 - 180)


def north_consensus(values, tolerance=5.0):
    """Return a winning angle only when a strict majority forms a 5° cluster."""
    rows = [(int(page), float(angle)) for page, angle in values]
    if not rows:
        return {"status": "no_north", "winner": None, "pages": []}
    best = []
    for candidate in rows:
        cluster = [row for row in rows if angular_difference(candidate[1], row[1]) <= tolerance]
        if len(cluster) > len(best):
            best = cluster
    if len(rows) == 1 or len(best) > len(rows) / 2:
        # Circular mean avoids a 359°/0° split.
        x = sum(math.cos(math.radians(row[1])) for row in best)
        y = sum(math.sin(math.radians(row[1])) for row in best)
        return {"status": "agreed" if len(best) == len(rows) else "majority", "winner": math.degrees(math.atan2(y, x)) % 360,
                "pages": [row[0] for row in best], "conflict_pages": [row[0] for row in rows if row not in best]}
    return {"status": "disagreement", "winner": None, "pages": [row[0] for row in best],
            "conflict_pages": [row[0] for row in rows if row not in best]}


ROOF_TERMS = re.compile(
    r"\b(?:slab\s+over|roof\s+over|level\s+above|floor\s+above|tenancy\s+above|apartments?|residences?|podium|"
    r"stand[- ]alone|single[- ]storey|ground\s+floor|level\s+\d+|u/?s\.?\s+of\s+(?:slab|roof)|underside\s+of\s+(?:slab|roof)|"
    r"structure\s+above|roof\s+(?:slabs?|sheet(?:ing|s)?|deck|space|insulation|plan|lights?)|metal\s+deck|skylights?|"
    r"car\s*park|soffit)\b", re.I)
MAX_ROOF_FACTS = 8


def build_roof_facts(ai_input, site_determination, room):
    """The drawing facts about what is above the tenancy: levels, slabs and structure above (ceiling plans say
    "U/S of slab"), roof sheeting, skylights, apartments, car parks. Repeated notes (the same note on the ceiling and
    lighting plans) are kept once, at most two per term, so the packet stays small."""
    pages = (ai_input or {}).get("drawing_set", {}).get("pages", [])
    facts, seen, per_term = [], set(), {}
    levels = set()
    tenancy_prefix = ""
    for page in pages:
        if not isinstance(page, dict):
            continue
        number = page.get("page")
        title = str(page.get("title", ""))
        level = str(page.get("level_name", ""))
        if level:
            levels.add(level)
        text = " ".join(str(page.get("structured_content", {}).get("markdown", "")).split())
        body_start = 0
        if title:
            text = title + " | " + text
            body_start = len(title) + 3
        for match in ROOF_TERMS.finditer(text):
            term = re.sub(r"[^a-z]+", " ", match.group().casefold()).strip()
            excerpt = text[max(0, match.start() - 70):min(len(text), match.end() + 110)].strip()
            # The same note on two sheets is one fact: compare the note's words around the match, not the sheet title.
            key = re.sub(r"[^a-z0-9]+", " ", text[max(body_start if match.start() >= body_start else 0, match.start() - 30):
                                                   match.end() + 30].casefold()).strip()
            if key in seen or per_term.get(term, 0) >= 2:
                continue
            seen.add(key)
            per_term[term] = per_term.get(term, 0) + 1
            facts.append({"page": number, "text": excerpt[:200]})
        tenancy = re.search(r"\b(?:TENANCY|SHOP|SUITE)\s+([A-Z]\d{1,4})\b", text, re.I)
        if tenancy and not tenancy_prefix:
            tenancy_prefix = tenancy.group(1).upper()
    facts = facts[:MAX_ROOF_FACTS]
    fact_text = "\n".join(row["text"] for row in facts)
    names = (site_determination or {}).get("site", {}) if isinstance(site_determination, dict) else {}
    site_name = names.get("text", "") if isinstance(names, dict) else ""
    site_kind = names.get("kind", "") if isinstance(names, dict) else ""
    site_name = site_name or (site_determination or {}).get("site_text", "")
    site_kind = site_kind or (site_determination or {}).get("site_kind", "")
    return {"levels_present": sorted(levels), "facts": facts, "site_name": str(site_name),
            "site_kind": str(site_kind), "tenancy_prefix": tenancy_prefix,
            "room": {key: (room or {}).get(key) for key in ("room_id", "room_label", "level_name", "page")},
            "mentions": {term: bool(re.search(term, fact_text, re.I)) for term in
                         ("slab over", "roof over", "level above", "apartments", "residences", "podium",
                          "floor above", "car ?park", "structure above", "u/?s\\.? of slab", "underside of slab",
                          "roof sheet", "metal deck", "skylight")}}


def roof_prompt(packet):
    return (
        "Is the roof directly above this tenancy's ceiling exposed to the sky (exposed), or is there a floor, another "
        "tenancy, apartments or a car park above it (not_exposed)? Decide from the drawing facts below and quote the "
        "fact you relied on, word for word. \"U/S of slab\" or \"structure above\" means a concrete slab over the "
        "ceiling: over a shop in a centre that is most often a floor or car park above, while roof sheeting, a metal "
        "deck or skylights mean the roof. Weigh all the facts (levels, apartments, the site). Answer unknown only if "
        "the facts point neither way.\n"
        'JSON only: {"roof": "exposed"|"not_exposed"|"unknown", "evidence": string}\n\n'
        + json.dumps(packet, ensure_ascii=False, separators=(",", ":"))
    )


ROOF_ABOVE_MENTIONS = ("level above", "apartments", "residences", "podium", "floor above", "car ?park")
SLAB_ABOVE_MENTIONS = ("u/?s\\.? of slab", "underside of slab", "structure above", "slab over")
ROOF_SHOWN_MENTIONS = ("roof sheet", "metal deck", "skylight", "roof over")


def roof_fallback(packet):
    """The most likely roof when the drawings don't settle it (user decision 2026-10-15). Not exposed when the
    drawings show levels or a building above (apartments, a podium, a car park, a floor above), or a concrete slab
    over the ceiling ("U/S of slab") with no roof sheeting, metal deck or skylight shown, since a slab over a shop is
    most often a floor (Butcher Buffet: apartments above). Otherwise exposed, as for a single-storey shop.
    Returns (roof, reason); the reason is shown in the result."""
    mentions = (packet or {}).get("mentions") or {}
    above = [term.replace(" ?", " ") for term in ROOF_ABOVE_MENTIONS if mentions.get(term)]
    slab = any(mentions.get(term) for term in SLAB_ABOVE_MENTIONS)
    roof_shown = any(mentions.get(term) for term in ROOF_SHOWN_MENTIONS)
    if slab and not roof_shown and not above:
        return "not_exposed", ("Assumed: a floor above, not the roof (the ceiling plans show a concrete slab over the "
                               "ceiling and no roof sheeting or skylights). Correct it on Walls & roof if the roof is "
                               "directly above.")
    if len((packet or {}).get("levels_present") or []) > 1 or above:
        why = (f"the drawings mention {', '.join(above)}" if above else "the drawing set has more than one level")
        return "not_exposed", (f"Assumed: a floor or other space above, not the roof ({why}). Correct it on Walls & "
                               "roof if the roof is directly above.")
    return "exposed", ("Assumed: the roof is directly above (most likely for a single-storey shop; the drawings don't "
                       "say). Correct it on Walls & roof if there is a floor above.")


def validate_roof_reply(packet, reply):
    value = parse_json_reply(reply)
    if value.get("roof") not in {"exposed", "not_exposed", "unknown"}:
        raise ValueError("roof must be exposed, not_exposed or unknown.")
    evidence = str(value.get("evidence", "")).strip()
    if value["roof"] != "unknown":
        squash = lambda text: " ".join(str(text).split()).casefold()
        sources = [squash(row.get("text", "")) for row in packet.get("facts", []) if isinstance(row, dict)]
        if not evidence or not any(squash(evidence) in source for source in sources):
            raise ValueError("A roof determination needs a drawing fact quoted word for word from the facts given.")
    return {"roof": value["roof"], "evidence": evidence[:300]}
