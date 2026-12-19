"""Keeps the job's table of values (ai/job_values.py) in the job folder, rewritten after each calculation.

Step 1 of docs/superpowers/plans/2026-12-19-job-values-table-step1.md: the table is written and kept; nothing reads it
yet. Its values still come from the existing answer files, so it can't disagree with them.
"""
import json
import logging
from pathlib import Path

from ai import job_values


def _read(path, default):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def area_readings(input_set):
    """Archie's own area of each room (its traced outline), by room id, from the draft geometry's room proofs."""
    from ai.room_use_resolution import room_identity
    readings = {}
    for entity in ((input_set.get("geometry_resolution") or {}).get("entities") or []):
        if not isinstance(entity, dict) or entity.get("kind") != "room_geometry_proof":
            continue
        area = (entity.get("value") or {}).get("area_m2")
        if isinstance(area, (int, float)) and entity.get("label"):
            level = entity.get("level_candidate") or entity.get("level_name") or "Unassigned level"
            readings.setdefault(room_identity(entity["label"], level), round(float(area), 2))
    return readings


def room_rows(input_set, scope):
    """The calculation's own room list (its room-scope candidates: every room it considers, cooled or not), with each
    room's use and people from the resolutions the input set was assembled from. Cheap: no freshness check, unlike
    the job plan (12 s in a fresh process on Turramurra)."""
    uses = {row.get("room_id"): row for row in ((input_set.get("room_use_resolution") or {}).get("records") or [])
            if isinstance(row, dict)}
    gains = {row.get("room_id"): row for row in ((input_set.get("internal_gains_resolution") or {}).get("records") or [])
             if isinstance(row, dict)}
    rows = []
    for candidate in (scope or {}).get("candidates") or []:
        if not isinstance(candidate, dict) or not candidate.get("key"):
            continue
        use = uses.get(candidate["key"], {})
        gain = gains.get(candidate["key"], {})
        people = (gain.get("fields") or {}).get("occupancy_count") or {}   # a typed count says contractor_override
        rows.append({"room_id": candidate["key"], "name": candidate.get("label", ""), "level": candidate.get("level", ""),
                     "area_m2": candidate.get("area_m2"),
                     "kind": "comfort" if str(candidate.get("scope", "")).startswith("comfort") else "other",
                     "included": candidate.get("include") is not False and str(candidate.get("scope", "")).startswith("comfort"),
                     "use": {"taxonomy_id": use.get("taxonomy_id"),
                             "classification_origin": "contractor_override" if use.get("override") else use.get("classification_origin"),
                             "confidence_band": use.get("confidence_band")},
                     "occupancy": people})
    return rows


def build(web, project):
    from backend import ai_preliminary_service, job_service, quick_fix_service
    paths = ai_preliminary_service._paths(project)
    input_set = _read(paths["current_set"], {})
    scope = ai_preliminary_service._room_scope_state(paths, input_set)
    model = ((input_set.get("material") or {}).get("hourly_load_model") or {})
    return job_values.table(room_rows(input_set, scope), model.get("rooms") or [], input_set.get("materialized_fields") or [],
                            quick_fix_service.read(paths["root"]), area_readings(input_set), job_service.job_setup(project))


def write(web, project):
    """Rewrites the table; a table that can't be built is logged and left as it was (it never stops a calculation)."""
    from backend.ai_preliminary_service import _write
    try:
        _write(Path(project["review_dir"]) / job_values.FILE, build(web, project))
    except Exception:
        logging.getLogger(__name__).warning("Could not write the job's table of values", exc_info=True)
