"""Project-local orchestration for the draft-only AI preliminary cooling path."""

import contextvars
from collections import OrderedDict
import hashlib
import json
import logging
import threading
import math
import os
import pickle
import re
import tempfile
from contextlib import contextmanager
from copy import deepcopy
from functools import lru_cache
from pathlib import Path

from ai import design_weather
from ai import construction_u_values
from ai import ai_preliminary
from ai import reviewer_room_geometry
from ai import room_outline
from ai import value_resolution as value_resolver
from ai import room_use_resolution
from ai import room_scope_confirmation
from ai import ceiling_volume_resolution
from ai import internal_gains_resolution
from ai import airflow_resolution
from ai import ahu_resolution
from ai import plant_resolution
from ai import safety_factor_resolution
from ai.geometry_resolution import build_geometry_resolution
from ai.research_cache import empty_research_cache, validate_cache
from backend import fingerprint_cache, productization, weather_pick_service
from backend.room_proposal import room_proposal
from backend.job_runner import guarded_write


def _read(path, default):
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else default


# Resolution files rebuilt on every load update. One whose content is unchanged apart from its time stamp is left as
# it is: each stamp-only rewrite changed the file's fingerprint and modification time, so the draft geometry was built
# again and every later resolution looked out of date (Turramurra, 19 Dec 2026: three extra geometry builds and a
# second pass of rewrites in one update).
_KEPT_WHEN_UNCHANGED = frozenset({"room_use_resolution.json", "ceiling_volume_resolution.json",
                                  "internal_gains_resolution.json", "airflow_resolution.json", "value_resolution.json"})


def _unchanged_but_stamp(path, value):
    if path.name not in _KEPT_WHEN_UNCHANGED or not isinstance(value, dict):
        return False
    try:
        saved = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    if not isinstance(saved, dict):
        return False
    unstamped = lambda item: {key: part for key, part in item.items() if key != "updated_at"}
    try:   # compared as saved JSON, so a tuple and a list of the same values are the same content
        return unstamped(saved) == json.loads(json.dumps(unstamped(value), allow_nan=False))
    except (TypeError, ValueError):
        return False


@guarded_write
def _write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    if _unchanged_but_stamp(path, value):
        return
    # Keep the automatic local room proposal when provider-status updates are
    # written later in the same run. The proposal is an input artifact, not a
    # provider response, and must not disappear just because no provider is
    # configured.
    if path.name == "ai_preliminary_run.json" and path.exists() and isinstance(value, dict):
        previous = _read(path, {})
        if isinstance(previous, dict):
            value = {**previous, **value}
    staged = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent,
            prefix=f".{path.name}.", suffix=".stage", delete=False
        ) as handle:
            staged = Path(handle.name)
            # One string, one write: json.dump wrote each tiny piece through the temporary file's wrapper (27 million
            # calls in one recalculation), and only one-shot dumps can use the C encoder for the compact files. The
            # bytes written are the same (2026-11-29).
            if path.name in COMPACT_FILES:
                handle.write(json.dumps(value, separators=(",", ":"), allow_nan=False))
            else:
                handle.write(json.dumps(value, indent=2, allow_nan=False))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(staged, path)
    finally:
        if staged is not None and staged.exists():
            staged.unlink(missing_ok=True)


def _paths(project):
    root = Path(project["review_dir"])
    return {
        "root": root,
        "settings": root / "ai_preliminary_settings.json",
        "run": root / "ai_preliminary_run.json",
        "model": root / "ai_preliminary_model.json",
        "sets": root / "ai_preliminary_input_sets",
        "current_set": root / "ai_preliminary_input_set.json",
        "report": root / "hourly_ai_preliminary_load_report.json",
        "thermal_audit_elements": root / "thermal_audit_elements.json",
        "base_report": root / "phase1_base_room_load_report.json",
        "codex_handoff": root / "codex_preliminary_handoff.json",
        "codex_response": root / "codex_preliminary_response.json",
        "value_resolution": root / "value_resolution.json",
        "site_location": root / "site_location_resolution.json",
        "site_design_weather": root / "site_design_weather_resolution.json",
        "room_use": root / "room_use_resolution.json",
        "ceiling_volume": root / "ceiling_volume_resolution.json",
        "internal_gains": root / "internal_gains_resolution.json",
        "airflow": root / "airflow_resolution.json",
        "ahu_resolution": root / "ahu_resolution.json",
        "plant_resolution": root / "plant_resolution.json",
        "safety_factor_resolution": root / "safety_factor_resolution.json",
        "thermal_surface_resolution": root / "thermal_surface_resolution.json",
        "research_cache": root / "research_cache.json",
        "building": root / "building_evidence.json",
        "vision": root / "vision_response.json",
        "fusion": root / "architect_evidence_fusion.json",
        "room_scope": root / "room_scope_confirmation.json",
    }


# One Assemble or Calculate asks for the same derived values many times over (the draft geometry about twenty
# times, the resolved room areas and the internal-gains sources through each resolver and source fingerprint).
# Inside one such call each is worked out once per saved state of the files it reads and handed out as a copy.
_CALL_MEMO = contextvars.ContextVar("ai_preliminary_call_memo", default=None)
# Saved while an Assemble runs but read by none of the values memoised with _once(): traced by recording every
# file each one opens during a whole Assemble, and checked by searching for each file's readers. Leaving them out
# of the key is what lets the room areas and internal-gains sources be reused across those saves.
# _resolve_internal_gains reads its own artifact, so its memo puts that one back (include=...).
_NOT_READ_BY_MEMOISED_VALUES = frozenset({
    "internal_gains_resolution.json", "airflow_resolution.json", "value_resolution.json",
    "safety_factor_resolution.json", "audit_log_head.json",
    "job_values.json",   # the job's table of values, written after the calculation; nothing memoised reads it
})


@contextmanager
def _one_computation():
    """Within this block, _once() works each value out once per saved state of the job's files."""
    if _CALL_MEMO.get() is not None:
        yield
        return
    token = _CALL_MEMO.set({})
    try:
        yield
    finally:
        _CALL_MEMO.reset(token)


def _job_state(paths, include=()):
    """Size, modification time and inode of every saved JSON file in the job folder the memoised values can read."""
    from backend import job_files
    return tuple(entry for entry in job_files.signature(paths["root"])
                 if Path(entry[0]).name not in _NOT_READ_BY_MEMOISED_VALUES or Path(entry[0]).name in include)


def _packed(value):
    try:
        return ("pickle", pickle.dumps(value, pickle.HIGHEST_PROTOCOL))
    except (pickle.PicklingError, TypeError, AttributeError):
        return ("deepcopy", deepcopy(value))


def _unpacked(packed):
    return pickle.loads(packed[1]) if packed[0] == "pickle" else deepcopy(packed[1])


def _once(name, paths, compute, *arguments, state=None):
    """compute(), worked out once per (name, paths, arguments, saved input state) inside _one_computation() and
    handed out as a fresh copy each time; outside one it simply runs. state(paths) gives the saved input state
    (default: _job_state)."""
    memo = _CALL_MEMO.get()
    if memo is None:
        return compute()
    key = (name, tuple(sorted((str(k), str(v)) for k, v in paths.items())), arguments,
           state(paths) if state else _job_state(paths))
    if key in memo:
        return _unpacked(memo[key])
    value = compute()
    memo[key] = _packed(value)
    return value


_FILE_FINGERPRINT_MEMO = {}
_FILE_FINGERPRINT_MEMO_LOCK = threading.Lock()
_FILE_FINGERPRINT_MEMO_LIMIT = 512


def _file_fingerprint(path, default, use_saved=False):
    """ai_preliminary.fingerprint of a JSON file's contents (or its saved "fingerprint" when use_saved),
    worked out once per saved version of the file: a busy job rewrites a few files while the rest stay the same."""
    path = Path(path)
    try:
        stat = path.stat()
        version = (stat.st_mtime_ns, stat.st_size, getattr(stat, "st_ino", 0), use_saved)
    except OSError:
        version = None
    key = str(path)
    if version is not None:
        with _FILE_FINGERPRINT_MEMO_LOCK:
            hit = _FILE_FINGERPRINT_MEMO.get(key)
            if hit and hit[0] == version:
                return hit[1]
    value = fingerprint_cache.lookup(path, use_saved) if version is not None else None
    if value is None:
        artifact = _read(path, default)
        value = ((artifact.get("fingerprint") if use_saved and isinstance(artifact, dict) else None)
                 or ai_preliminary.fingerprint(artifact))
        if version is not None:
            try:
                fingerprint_cache.store(path, use_saved, value)
            except OSError:
                pass  # The cache is optional; the computed fingerprint is still usable.
    if version is not None:
        with _FILE_FINGERPRINT_MEMO_LOCK:
            _FILE_FINGERPRINT_MEMO.pop(key, None)
            _FILE_FINGERPRINT_MEMO[key] = (version, value)
            while len(_FILE_FINGERPRINT_MEMO) > _FILE_FINGERPRINT_MEMO_LIMIT:
                _FILE_FINGERPRINT_MEMO.pop(next(iter(_FILE_FINGERPRINT_MEMO)))
    return value


# Bump when a rule in the code changes what the model is assembled from saved inputs that are themselves unchanged
# (a room's default scope, how an answered construction reaches a surface). Every saved result then shows as out of
# date, and updating it assembles the model again. 2: kitchens not cooled by default; an answered wall or roof's sun
# and thermal mass follow the answer; a house's NatHERS/BASIX certificate walls, ceiling and roof are read (2026-11-23).
# 3: only a commercial kitchen (restaurant, shop) is left uncooled; a house's kitchen is cooled again (2026-11-23).
# 4: outside air drier than the room adds no moisture load instead of a negative one (2026-11-24).
MODEL_RULES_VERSION = 4
VIEW_CACHE_NAME = ".workspace_view.cache"


def _sources(paths):
    run = _read(paths["run"], {})
    proposal = _proposal_for_resolution(paths, equipment=False)
    resolution = _read(paths["value_resolution"], value_resolver.empty_value_resolution())
    state = {
        key: resolution.get(key) for key in ("research_consent", "source_pack_version", "research_jobs", "project_sources", "overrides")
    }
    def artifact_fingerprint(path, default):
        return _file_fingerprint(path, default, use_saved=True)

    skill_manifest = _read(paths["root"] / "skill_workflow_run.json", {})
    skill_run_id = skill_manifest.get("run_id")
    skill_proposal_dir = (paths["root"] / "skill_workflow_runs" / str(skill_run_id) / "proposals"
                          if skill_run_id else None)
    phase1_skill_proposals = {}
    if skill_proposal_dir:
        for skill_id in ("room_identity_use", "room_boundaries_areas", "surface_inventory", "surface_area",
                         "construction_matching", "boundary_resolution", "cross_sheet_opening_match",
                         "glazing_properties", "exposure_orientation"):
            phase1_skill_proposals[skill_id] = _read(skill_proposal_dir / f"{skill_id}.json", {})

    return {
        "building_evidence": _file_fingerprint(paths["building"], {}),
        "vision_response": _file_fingerprint(paths["vision"], {}),
        "evidence_fusion": _file_fingerprint(paths["fusion"], {}),
        "manual_placeholder_entities": ai_preliminary.fingerprint(run.get("manual_placeholder_entities", [])),
        "ai_preliminary_proposal": ai_preliminary.fingerprint(proposal),
        "phase1_skill_proposals": ai_preliminary.fingerprint({
            "source_fingerprint": skill_manifest.get("source_fingerprint", ""),
            "run_id": skill_run_id,
            "proposals": phase1_skill_proposals,
            "decisions": _read(paths["root"] / "skill_review_decisions.json", {}).get("decisions", {}),
        }),
        "research_cache": _file_fingerprint(paths["research_cache"], empty_research_cache()),
        "value_resolution_state": value_resolver.fingerprint(state),
        "site_location_resolution": _file_fingerprint(paths["site_location"], {}),
        "site_design_weather_resolution": _file_fingerprint(paths["site_design_weather"], {}),
        "reviewer_room_geometry_north": ai_preliminary.fingerprint(
            _read(paths["root"] / "reviewer_room_geometry.json", {}).get("page_north", {})
        ),
        "room_use_resolution": artifact_fingerprint(paths["room_use"], {}),
        "ceiling_volume_resolution": artifact_fingerprint(paths["ceiling_volume"], {}),
        "internal_gains_resolution": artifact_fingerprint(paths["internal_gains"], {}),
        "thermal_surface_resolution": artifact_fingerprint(paths["thermal_surface_resolution"], {}),
        "airflow_resolution": artifact_fingerprint(paths["airflow"], {}),
        "ahu_resolution": artifact_fingerprint(paths["ahu_resolution"], ahu_resolution.empty_ahu_resolution()),
        "plant_resolution": artifact_fingerprint(paths["plant_resolution"], plant_resolution.empty_plant_resolution()),
        "safety_factor_resolution": artifact_fingerprint(paths["safety_factor_resolution"], safety_factor_resolution.empty_safety_factor_resolution()),
        "preliminary_geometry_resolution": _preliminary_geometry_fingerprint(paths),
        "house_windows": artifact_fingerprint(paths["root"] / "house_windows.json", {}),
        # Answers from the What-we-need-to-find list that the model reads directly.
        "glazing_answers": _file_fingerprint(paths["root"] / "glazing_answers.json", {}),
        "construction_answers": _file_fingerprint(paths["root"] / "construction_answers.json", {}),
        "weather_location": "|".join(weather_pick_service.effective(paths["root"])),
        "unconditioned_answers": _file_fingerprint(paths["root"] / "unconditioned_answers.json", {}),
        "exhaust_answers": _file_fingerprint(paths["root"] / "exhaust_answers.json", {}),
        "hours_answers": _file_fingerprint(paths["root"] / "hours_answers.json", {}),
        # The quick-fix screen's blinds, shading and cooled-or-not choices (backend/quick_fix_service.py).
        "quick_fixes": _file_fingerprint(paths["root"] / "quick_fixes.json", {}),
        # A house's window glass read from its energy certificate (P8) changes the draft's glazing.
        "glazing_certificates": ai_preliminary.fingerprint(_certificate_answers(paths)),
        # The assembly rules in the code (MODEL_RULES_VERSION): a saved result from older rules is out of date, so
        # "Update the final load" assembles the model again instead of recalculating the old one.
        "model_rules": MODEL_RULES_VERSION,
        # Rooms joined from pieces (backend/room_join_service.py). Only a job with joins carries the key, so the
        # results of every job without one stay current.
        **({"room_joins": _file_fingerprint(paths["root"] / "room_joins.json", {})}
           if (_read(paths["root"] / "room_joins.json", {}) or {}).get("joins") else {}),
        **_height_fingerprint(paths),
        **_area_fingerprint(paths),
    }


def _height_fingerprint(paths):
    """Typed ceiling heights (job_service.save_height_override) reach the model when the ceiling heights are resolved
    during a rebuild, but weren't an input: a typed height alone never made the model out of date, so an update could
    skip the rebuild and leave it unused (Codex review, confirmed on a job copy, 9 Dec 2026). Only a job with typed
    heights carries the key, so every other job's results stay current."""
    path = Path(paths["root"]) / "room_height_overrides.json"
    return ({"room_height_overrides": _file_fingerprint(path, {})}
            if (_read(path, {}) or {}).get("overrides") else {})


def _area_fingerprint(paths):
    """Typed room areas (job_service.save_area_override, from the Rooms step, the needs list and quick fixes) reach the
    model through the traced areas during a rebuild, but changed no input fingerprint: on a shop the next calculation
    kept the old area and the old kW (Happy Cap copy, 19 Dec 2026). Only a job with typed areas carries the key."""
    path = Path(paths["root"]) / "room_area_overrides.json"
    return ({"room_area_overrides": _file_fingerprint(path, {})}
            if (_read(path, {}) or {}).get("overrides") else {})


# Inputs whose fingerprint exists only while their file holds something: a key the last rebuild recorded that is gone
# now means every answer was cleared (every joined room split, every typed height removed), so the model is out of date.
OPTIONAL_SOURCES = ("room_joins", "room_height_overrides", "room_area_overrides")


def _certificate_answers(paths):
    from ai import certificate_constructions
    from backend import autonomous_tasks_service
    try:
        return {"glazing": autonomous_tasks_service.drawing_glazing_certificates(paths["root"]),
                "constructions": certificate_constructions.read_job(paths["root"])}
    except (OSError, ValueError, KeyError, TypeError):
        return []


# Every file the draft geometry is built from (directly, or through room_proposal,
# _room_geometry_skill_proposals and reviewer_room_geometry_service.current_artifact_input). Typed areas
# (room_area_overrides.json) aren't: they change the traced-area records and the proposal, not the geometry, and
# listing them made every typed area rebuild and re-fingerprint the geometry (19 Dec 2026).
_GEOMETRY_INPUT_FILES = ("ai_preliminary_run.json", "ai_input.json", "drawing_coverage.json", "building_evidence.json",
                         "spatial_ocr.json", "vector_geometry.json", "dimension_wall_matches.json",
                         "geometry_confirmation.json", "vision_response.json", "reviewer_room_geometry.json",
                         "room_use_resolution.json", "skill_workflow_run.json")
_GEOMETRY_MEMO = {}
_GEOMETRY_MEMO_LOCK = threading.Lock()
_GEOMETRY_MEMO_LIMIT = 4


# The run file's only parts the draft geometry reads (room_proposal.base_proposal). Every load update rewrites the run
# file's other parts (status, assumptions), which made the geometry build again each time (19 Dec 2026).
_GEOMETRY_RUN_FIELDS = ("local_room_inference_proposal", "manual_placeholder_proposal", "manual_placeholder_entities")
_RUN_ROOMS_MEMO = {}
_RUN_ROOMS_MEMO_LIMIT = 16


def _run_rooms_key(path, stat):
    """A fingerprint of the run file's room list, worked out once per saved version of the file."""
    return _content_key(path, stat, lambda run: {field: run.get(field) for field in _GEOMETRY_RUN_FIELDS})


# Stamps every calculation writes on skill_workflow_run.json (skill_workflow_service.take_in_downstream). Nothing reads
# them; the geometry signature changed with them, so the first status after each calculation rebuilt the draft geometry
# only to fingerprint it (Turramurra, 19 Dec 2026: 4.8 s).
_SKILL_MANIFEST_STAMPS = ("updated_at", "downstream_taken_in_at")


def _skill_manifest_key(path, stat):
    return _content_key(path, stat, lambda manifest: {key: value for key, value in manifest.items()
                                                      if key not in _SKILL_MANIFEST_STAMPS})


def _content_key(path, stat, pick):
    """A fingerprint of `pick(record)` for a JSON file, worked out once per saved version of the file."""
    version = (stat.st_mtime_ns, stat.st_size, getattr(stat, "st_ino", 0))
    with _GEOMETRY_MEMO_LOCK:
        hit = _RUN_ROOMS_MEMO.get(str(path))
        if hit and hit[0] == version:
            return hit[1]
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
        value = ai_preliminary.fingerprint(pick(record) if isinstance(record, dict) else {"not_a_record": True})
    except (OSError, ValueError):
        value = ("unreadable",) + version
    with _GEOMETRY_MEMO_LOCK:
        _RUN_ROOMS_MEMO.pop(str(path), None)
        _RUN_ROOMS_MEMO[str(path)] = (version, value)
        while len(_RUN_ROOMS_MEMO) > _RUN_ROOMS_MEMO_LIMIT:
            _RUN_ROOMS_MEMO.pop(next(iter(_RUN_ROOMS_MEMO)))
    return value


def _geometry_input_signature(paths):
    """Size and modification time of every geometry input (for the run file, its room list); any write to an input
    changes it."""
    root = Path(paths["root"])
    run_path = Path(paths["run"])
    files = [root / name for name in _GEOMETRY_INPUT_FILES] + [Path(paths["vision"]), Path(paths["building"]), run_path]
    files += sorted(root.glob("skill_workflow_runs/*/proposals/room_boundaries_areas.json"))
    files += sorted((root / "ai_tasks" / "S1_printed_areas").rglob("*.json"))
    signature = []
    for path in files:
        try:
            stat = path.stat()
            if path == run_path or (path.parent == run_path.parent and path.name == "ai_preliminary_run.json"):
                signature.append((str(path), "rooms", _run_rooms_key(path, stat)))
            elif path == root / "skill_workflow_run.json":
                signature.append((str(path), "content", _skill_manifest_key(path, stat)))
            else:
                signature.append((str(path), stat.st_mtime_ns, stat.st_size, getattr(stat, "st_ino", 0)))
        except OSError:
            signature.append((str(path), None))
    return tuple(signature)


def _preliminary_geometry(paths):
    """Draft geometry for the current inputs, built once per set of inputs.

    One Calculate asks for it about ten times (source fingerprints, ceiling heights, freshness checks,
    each response); building it took several seconds each time on a 38-page set. The cached value is
    reused only while every input file is unchanged, and callers always get their own copy.
    """
    return _once("preliminary_geometry", paths, lambda: _shared_preliminary_geometry(paths), state=_geometry_input_signature)


_GEOMETRY_FINGERPRINT_MEMO = {}
# The draft geometry's fingerprint, saved in the job folder with the inputs and code it was worked out from: after a
# server restart the first freshness check rebuilt the whole draft geometry (about 8 s on the Turramurra house) only
# to fingerprint it (2026-11-20).
GEOMETRY_FINGERPRINT_CACHE = "preliminary_geometry_fingerprint.cache"


@lru_cache(maxsize=1)
def _source_code_fingerprint():
    """A fingerprint of the calculator's Python source (ai/ and backend/), once per process: a value saved by another
    version of the code is never reused."""
    import hashlib
    digest = hashlib.sha256()
    source_root = Path(__file__).resolve().parents[1]
    for folder in ("ai", "backend"):
        for path in sorted((source_root / folder).rglob("*.py")):
            digest.update(str(path.relative_to(source_root)).encode("utf-8") + b"\0" + path.read_bytes() + b"\0")
    return digest.hexdigest()


def _preliminary_geometry_fingerprint(paths):
    """ai_preliminary.fingerprint of the draft geometry, for the source fingerprints (no copy needed).

    Kept between requests while every geometry input is unchanged (the same signature as the geometry memo):
    copying and hashing the cached geometry again took over a second on each freshness check (2026-11-20)."""
    key = str(Path(paths["root"]).resolve())
    signature = _geometry_input_signature(paths)
    with _GEOMETRY_MEMO_LOCK:
        hit = _GEOMETRY_FINGERPRINT_MEMO.get(key)
        if hit and hit[0] == signature:
            return hit[1]
    saved_key = ai_preliminary.fingerprint({"inputs": [list(row) for row in signature], "code": _source_code_fingerprint()})
    saved_path = Path(paths["root"]) / GEOMETRY_FINGERPRINT_CACHE
    try:
        saved = json.loads(saved_path.read_text(encoding="utf-8"))
        value = saved["fingerprint"] if saved.get("key") == saved_key else None
    except (OSError, ValueError, TypeError, KeyError):
        value = None
    if value is None:
        value = _once("preliminary_geometry_fingerprint", paths,
                      lambda: ai_preliminary.fingerprint(_preliminary_geometry(paths)), state=lambda _paths: signature)
        try:   # kept across server restarts; not a .json file, so job-file signatures are unchanged by it
            staged = saved_path.with_suffix(".tmp")
            staged.write_text(json.dumps({"key": saved_key, "fingerprint": value}), encoding="utf-8")
            os.replace(staged, saved_path)
        except OSError:
            pass
    with _GEOMETRY_MEMO_LOCK:
        _GEOMETRY_FINGERPRINT_MEMO.pop(key, None)
        _GEOMETRY_FINGERPRINT_MEMO[key] = (signature, value)
        while len(_GEOMETRY_FINGERPRINT_MEMO) > _GEOMETRY_MEMO_LIMIT:
            _GEOMETRY_FINGERPRINT_MEMO.pop(next(iter(_GEOMETRY_FINGERPRINT_MEMO)))
    return value


def _shared_preliminary_geometry(paths):
    key = str(Path(paths["root"]).resolve())
    signature = _geometry_input_signature(paths)
    with _GEOMETRY_MEMO_LOCK:
        hit = _GEOMETRY_MEMO.get(key)
        if hit and hit[0] == signature:
            return deepcopy(hit[1])
    result = _build_preliminary_geometry(paths)
    with _GEOMETRY_MEMO_LOCK:
        _GEOMETRY_MEMO.pop(key, None)
        _GEOMETRY_MEMO[key] = (signature, deepcopy(result))
        while len(_GEOMETRY_MEMO) > _GEOMETRY_MEMO_LIMIT:
            _GEOMETRY_MEMO.pop(next(iter(_GEOMETRY_MEMO)))
    return result


def _build_preliminary_geometry(paths):
    """Rebuild current draft geometry in memory without mutating reviewed artifacts."""
    run = _read(paths["run"], {})
    proposal = room_proposal(run, paths["root"])
    from backend.calculation_extraction_service import _room_geometry_skill_proposals
    from backend import reviewer_room_geometry_service
    return build_geometry_resolution(
        _read(paths["root"] / "ai_input.json", {}),
        _read(paths["root"] / "drawing_coverage.json", {}),
        _read(paths["building"], {}),
        _read(paths["root"] / "spatial_ocr.json", {}),
        _read(paths["root"] / "vector_geometry.json", {}),
        dimension_matches=_read(paths["root"] / "dimension_wall_matches.json", {}),
        geometry_confirmation=_read(paths["root"] / "geometry_confirmation.json", {}),
        vision_response=_read(paths["vision"], {}),
        resolution_mode="preliminary_ai_estimate",
        room_proposals=((proposal or {}).get("rooms", []) if isinstance(proposal, dict) else []) +
            _room_geometry_skill_proposals(paths["root"]),
        reviewer_room_geometry=reviewer_room_geometry_service.current_artifact_input(paths["root"]),
    )


def _rebuild_geometry_evidence(web, project):
    """Persist the shared proof artifact after an AI/local-AI handoff."""
    paths = _paths(project)
    # Development/recovery handoffs can be prepared from a deliberately
    # minimal fixture. They have no architect packet to normalize, so retain
    # the local response instead of turning the optional rebuild into a
    # failure.
    if not (paths["root"] / "ai_input.json").exists():
        return {}
    from backend import calculation_extraction_service
    calculation_extraction_service.post(web, project, {"action": "build"})
    return _read(paths["root"] / "geometry_resolution.json", {})


def _resolution(paths):
    raw = _read(paths["value_resolution"], value_resolver.empty_value_resolution())
    if not raw.get("source_pack_version"):
        raw["source_pack_version"] = "au-cooling-v1"
    return value_resolver.validate_value_resolution(raw)


def _room_use_sources(paths):
    from backend.room_use_resolution_service import gather_use_evidence
    proposal = _proposal_for_resolution(paths, equipment=False)
    return {
        "building_evidence": ai_preliminary.fingerprint(_read(paths["building"], {})),
        "vision_response": ai_preliminary.fingerprint(_read(paths["vision"], {})),
        "ai_preliminary_proposal": ai_preliminary.fingerprint(proposal),
        "use_evidence": room_use_resolution.fingerprint({"policy": "room-use-factors-v1", "rooms": gather_use_evidence(paths["root"])}),
    }


QUICK_FIX_COOLING_REVIEWER = "Quick fixes (cooled)"


def _with_quick_fix_cooling(paths, artifact):
    """A room switched to "Cool it" on the quick-fix screen whose use left it uncooled (a restaurant kitchen, a room the
    drawings didn't settle) is cooled: its use is kept as a reviewer's choice, which those rules give way to. Without
    this the switch did nothing, as the room was left out before the room selection read it (Casa Nova, 2026-11-23).
    Switching it back removes that choice. A room another reviewer has chosen a use for is left as they set it."""
    from backend import quick_fix_service
    choices = quick_fix_service.cooled_choices(paths["root"])
    comfort = {"comfort_hvac", "comfort_hvac_with_process_exception"}
    for row in list(artifact.get("records") or []):
        room_id = row.get("room_id")
        if choices.get(room_id) is True and row.get("space_scope") not in comfort and not row.get("override"):
            artifact = room_use_resolution.apply_override(artifact, room_id, row["taxonomy_id"], QUICK_FIX_COOLING_REVIEWER,
                                                          "Marked cooled on the quick-fix screen.")
    return artifact


def _without_stale_quick_fix_cooling(paths, existing):
    """The saved room uses less any quick-fix "Cool it" choice since switched back, so resolving them applies the use's
    own rules again (clearing the choice afterwards would keep the cooled scope it gave)."""
    from backend import quick_fix_service
    choices = quick_fix_service.cooled_choices(paths["root"])
    existing = deepcopy(existing) if isinstance(existing, dict) else existing
    for row in (existing or {}).get("records") or []:
        if ((row.get("override") or {}).get("reviewer") == QUICK_FIX_COOLING_REVIEWER
                and choices.get(row.get("room_id")) is not True):
            row["override"] = None
    return existing


def _resolve_room_uses(paths, persist=False):
    from backend.room_use_resolution_service import _dwelling_context, gather_use_evidence
    existing = _read(paths["room_use"], room_use_resolution.empty_room_use_resolution())
    saved = existing
    existing = _without_stale_quick_fix_cooling(paths, existing)
    proposal = _proposal_for_resolution(paths, equipment=False)
    artifact = room_use_resolution.resolve(
        _read(paths["building"], {}), _read(paths["vision"], {}),
        proposal,
        _room_use_sources(paths), existing, use_evidence=gather_use_evidence(paths["root"]),
        dwelling_context=_dwelling_context(paths["root"]),
    )
    artifact = _with_quick_fix_cooling(paths, artifact)
    if persist:
        _write(paths["room_use"], artifact)
        productization.record_change_if_fingerprint_changed(
            paths["root"], action="room_use_resolution_automatically_resolved", target=paths["room_use"].name,
            previous_fingerprint=room_use_resolution.fingerprint(saved), new_fingerprint=artifact["fingerprint"],
            affected_ids=[row["room_id"] for row in artifact.get("records", [])],
        )
    return artifact


def _ceiling_sources(paths):
    proposal = _proposal_for_resolution(paths, equipment=False)
    return {
        "building_evidence": ai_preliminary.fingerprint(_read(paths["building"], {})),
        "vision_response": ai_preliminary.fingerprint(_read(paths["vision"], {})),
        "ai_preliminary_proposal": ai_preliminary.fingerprint(proposal),
        "preliminary_geometry_resolution": _preliminary_geometry_fingerprint(paths),
    }


def _resolved_room_areas(paths, room_use=None):
    """Reuse draft preparation and area selection, including its reviewed multi-part area result."""
    paths = {**_paths({"review_dir": str(paths["root"])}), **paths}
    room_use = room_use if room_use is not None else _read(paths["room_use"], {})
    # The saved room uses and their validated form are the same value, so both share one entry.
    return _once("resolved_room_areas", paths, lambda: _work_out_resolved_room_areas(paths, room_use), repr(room_use))


def _work_out_resolved_room_areas(paths, room_use):
    geometry = _preliminary_geometry(paths)
    proposal = _prepare_preliminary_proposal(paths, _proposal_for_resolution(paths), room_use, geometry)
    return ai_preliminary.resolved_room_areas(
        _read(paths["building"], {}), _read(paths["vision"], {}), proposal, room_use, geometry)


def _airflow_room_inputs(paths):
    """One occupant/area map for both airflow service entry points."""
    gains = _resolve_internal_gains(paths, persist=False)
    areas = _resolved_room_areas(paths)
    counts, airflow_areas = {}, {}
    for row in gains.get("records", []):
        rid = airflow_resolution.room_id(row["original_label"], row["level"])
        if row.get("occupancy_count") is not None:
            counts[rid] = deepcopy(row["fields"]["occupancy_count"])
        airflow_areas[rid] = deepcopy(areas.get(row["room_id"], {}))
    return counts, airflow_areas


def _internal_gains_sources(paths):
    return _once("internal_gains_sources", paths, lambda: _work_out_internal_gains_sources(paths))


def _work_out_internal_gains_sources(paths):
    from backend import seating_service
    seats = seating_service.gather(paths["root"], _read(paths["room_use"], {}))
    proposal = _proposal_for_resolution(paths)
    pack = ai_preliminary.load_pack()
    return {
        "building_evidence": ai_preliminary.fingerprint(_read(paths["building"], {})),
        "vision_response": ai_preliminary.fingerprint(_read(paths["vision"], {})),
        "ai_preliminary_proposal": ai_preliminary.fingerprint(proposal),
        "room_use_resolution": ai_preliminary.fingerprint(_read(paths["room_use"], {})),
        "preliminary_pack": internal_gains_resolution.fingerprint(pack),
        "seating": internal_gains_resolution.fingerprint(seats),
        "resolved_room_areas": internal_gains_resolution.fingerprint(_resolved_room_areas(paths)),
        # A house's occupants follow its bedrooms (and which one has the ensuite); a shop has no such key.
        **({"household": internal_gains_resolution.fingerprint(household)}
           if (household := _household_plan(paths, _read(paths["room_use"], {}), _resolved_room_areas(paths))) is not None else {}),
    }


def _airflow_sources(paths):
    # Freshness reads inputs only; resolving here could reject an incomplete legacy
    # artifact or repeat the whole equipment/occupancy resolution on every poll.
    internal = _read(paths["root"] / "internal_gains_resolution.json", {})
    occupancy_inputs = {"sources": _internal_gains_sources(paths), "overrides": {
        row.get("room_id"): row["override"] for row in internal.get("records", [])
        if isinstance(row, dict) and row.get("room_id") and row.get("override")}}
    proposal = _proposal_for_resolution(paths, equipment=False)
    site_weather_path = paths.get("site_design_weather") or paths.get("site_weather")
    pack = ai_preliminary.load_pack()
    return {
        "building_evidence": ai_preliminary.fingerprint(_read(paths["building"], {})),
        "vision_response": ai_preliminary.fingerprint(_read(paths["vision"], {})),
        "ai_preliminary_proposal": ai_preliminary.fingerprint(proposal),
        "room_use_resolution": ai_preliminary.fingerprint(_read(paths["room_use"], {})),
        "ceiling_volume_resolution": ai_preliminary.fingerprint(_read(paths["ceiling_volume"], {})),
        "site_design_weather_resolution": ai_preliminary.fingerprint(_read(site_weather_path, {}) if site_weather_path else {}),
        "value_resolution": ai_preliminary.fingerprint(_read(paths["value_resolution"], {})),
        "preliminary_pack": airflow_resolution.fingerprint(pack),
        "occupancy_resolution": internal_gains_resolution.fingerprint(occupancy_inputs),
    }


def _resolve_ceiling_volumes(paths, persist=False):
    from backend import job_service
    existing = _read(paths["ceiling_volume"], ceiling_volume_resolution.empty_ceiling_volume_resolution())
    proposal = _proposal_for_resolution(paths, equipment=False)
    # Heights typed in the job workspace enter as contractor overrides (they beat drawing and default heights).
    artifact = job_service.drop_typed_height_stubs(ceiling_volume_resolution.resolve(
        _read(paths["building"], {}), _read(paths["vision"], {}), proposal if isinstance(proposal, dict) else {"rooms": []},
        _preliminary_geometry(paths), ai_preliminary.load_pack(), _ceiling_sources(paths),
        job_service.with_typed_heights(existing, paths["root"]),
    ))
    if persist:
        _write(paths["ceiling_volume"], artifact)
        productization.record_change_if_fingerprint_changed(
            paths["root"], action="ceiling_volume_resolution_automatically_resolved", target=paths["ceiling_volume"].name,
            previous_fingerprint=ceiling_volume_resolution.fingerprint(existing), new_fingerprint=artifact["fingerprint"],
            affected_ids=[row["room_id"] for row in artifact.get("records", [])],
        )
    return artifact


def _resolve_internal_gains(paths, persist=False):
    if not persist:
        return _once("internal_gains_resolution", paths, lambda: _work_out_internal_gains(paths, persist=False),
                     state=lambda paths: _job_state(paths, include={"internal_gains_resolution.json"}))
    return _work_out_internal_gains(paths, persist=True)


def _household_plan(paths, room_use, room_areas):
    """A house's occupants by the bedroom rule (ai/house_household.py); None for a shop."""
    if not ((room_use or {}).get("dwelling_context") or {}).get("is_dwelling") is True:
        return None
    from ai import house_household
    records = [row for row in (room_use or {}).get("records", []) if isinstance(row, dict) and row.get("room_id")]
    rooms = [{"room_id": row["room_id"], "label": row.get("original_label", ""), "level": row.get("level_name", ""),
              "category": row.get("taxonomy_id", ""), "scope": row.get("space_scope", ""),
              "area_m2": ai_preliminary._number((room_areas or {}).get(row["room_id"], {}).get("value"))} for row in records]
    # An ensuite opens off the bedroom whose traced outline it touches (within a wall's thickness), on the same plan.
    ensuites = {row["room_id"] for row in records if row.get("taxonomy_id") == "house_wet"
                and re.search(r"\bens(?:uite)?\b", str(row.get("original_label", "")), re.I)}
    bedrooms = {row["room_id"] for row in records if row.get("taxonomy_id") == "house_bedroom"}
    with_ensuite = set()
    if ensuites and bedrooms:
        try:
            from backend import reviewer_room_geometry_service
            traces = reviewer_room_geometry_service.current_records(
                reviewer_room_geometry_service._paths({"review_dir": str(paths["root"])}))
        except (OSError, ValueError, TypeError, KeyError):
            traces = []
        outlines = _outlines_by_page(traces)
        scale = {str(row.get("room_id")): ai_preliminary._number((row.get("calibration") or {}).get("mm_per_px")) for row in traces}
        for page_rooms in outlines.values():
            for ensuite_id, ensuite in ((room_id, polygon) for room_id, polygon in page_rooms if room_id in ensuites):
                mm_per_px = scale.get(ensuite_id) or 0
                for bedroom_id, bedroom in ((room_id, polygon) for room_id, polygon in page_rooms if room_id in bedrooms):
                    if mm_per_px and ensuite.distance(bedroom) * mm_per_px <= 600:
                        with_ensuite.add(bedroom_id)
    return house_household.plan(rooms, with_ensuite)


def _work_out_internal_gains(paths, persist):
    from backend import seating_service
    existing = _read(paths.get("internal_gains", paths["root"] / "internal_gains_resolution.json"), internal_gains_resolution.empty_internal_gains_resolution())
    room_use = room_use_resolution.validate(_read(paths["room_use"], room_use_resolution.empty_room_use_resolution()))
    room_areas = _resolved_room_areas(paths, room_use)
    household = _household_plan(paths, room_use, room_areas)
    artifact = internal_gains_resolution.resolve(
        _read(paths["building"], {}), _read(paths["vision"], {}), _proposal_for_resolution(paths),
        room_use, ai_preliminary.load_pack(), _internal_gains_sources(paths), existing,
        seating_evidence=seating_service.gather(paths["root"], room_use),
        room_areas=room_areas, **({"household": household} if household is not None else {}),
    )
    if persist:
        _write(paths["internal_gains"], artifact)
        productization.record_change_if_fingerprint_changed(
            paths["root"], action="internal_gains_resolution_automatically_resolved",
            target=paths["internal_gains"].name,
            previous_fingerprint=internal_gains_resolution.fingerprint(existing),
            new_fingerprint=artifact["fingerprint"],
            affected_ids=[row.get("room_id") for row in artifact.get("records", [])],
        )
    return artifact


def _resolve_airflow(paths, persist=False):
    occupancy_counts, room_areas = _airflow_room_inputs(paths)
    existing = _read(paths["airflow"], airflow_resolution.empty_airflow_resolution())
    room_use = room_use_resolution.validate(_read(paths["room_use"], room_use_resolution.empty_room_use_resolution()))
    ceiling = ceiling_volume_resolution.validate(_read(paths["ceiling_volume"], ceiling_volume_resolution.empty_ceiling_volume_resolution()))
    artifact = airflow_resolution.resolve(
        _read(paths["building"], {}), _read(paths["vision"], {}), _proposal_for_resolution(paths, equipment=False), room_use,
        ceiling, ai_preliminary.load_pack(), _airflow_sources(paths), existing, occupancy_counts=occupancy_counts, room_areas=room_areas,
    )
    if persist:
        _write(paths["airflow"], artifact)
        productization.record_change_if_fingerprint_changed(
            paths["root"], action="airflow_resolution_automatically_resolved", target=paths["airflow"].name,
            previous_fingerprint=airflow_resolution.fingerprint(existing), new_fingerprint=artifact["fingerprint"],
            affected_ids=[row.get("airflow_id") for row in artifact.get("records", [])],
        )
    return artifact


LEVEL_HEIGHT_M = 3.5
_LEVEL_WORDS = {"ground": 0, "first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5}


def _floor_level_m(level_name):
    """(height of the floor above the ground in m, note) from the level's name: ground/unassigned 0; "Level 2", "L2",
    "Second floor" → 2 × 3.5 m (labelled). Used for how much of a wall a building opposite shades."""
    text = str(level_name or "").casefold()
    number = next((value for word, value in _LEVEL_WORDS.items() if re.search(rf"\b{word}\b", text)), None)
    if number is None:
        match = re.search(r"\b(?:level|lvl|l)\s*-?\s*(\d{1,2})\b", text)
        number = int(match.group(1)) if match else 0
    if number <= 0:
        return 0.0, ""
    return number * LEVEL_HEIGHT_M, f"The floor is taken as {number * LEVEL_HEIGHT_M:g} m above the ground ({level_name}, {LEVEL_HEIGHT_M:g} m per level)."


def _proposal_for_resolution(paths, equipment=True):
    """The room proposal the resolvers read: room-use findings, then each valued equipment item. Only internal gains
    read the equipment; room uses, ceiling heights and airflow take the proposal without it (equipment=False), so an
    equipment or workbook change doesn't make them, or Phase 1 through them, out of date."""
    if equipment:
        return _once("proposal_with_equipment", paths,
                     lambda: _with_accepted_equipment(paths, _proposal_for_resolution(paths, equipment=False)))
    from backend import need_answers_service
    return _once("proposal", paths, lambda: _with_printed_ceiling_heights(
        paths, need_answers_service.apply_hours(paths["root"], _proposal_with_skill_findings(paths))))


def _with_printed_ceiling_heights(paths, proposal):
    """Each room's ceiling height as printed on the drawings (autonomous_tasks_service P7: the ceiling plan's label,
    else an elevation's or section's), with the label quoted. The ceiling resolver takes it over the preliminary
    fallback; a typed height still wins."""
    from backend import autonomous_tasks_service
    printed = autonomous_tasks_service.drawing_ceiling_heights(paths["root"])
    if not printed:
        return proposal
    for room in proposal.get("rooms", []):
        found = printed.get(str(room.get("label", "")).strip().casefold()) if isinstance(room, dict) else None
        if not found:
            continue
        where = "ceiling plan" if found.get("kind") == "ceiling_plan" else "elevation or section"
        room.update({"ceiling_height_mm": found["height_mm"], "ceiling_scope": "room", "ceiling_confidence": .85,
                     "ceiling_rationale": f"Printed on the {where}, page {found.get('page')}: {', '.join(found.get('labels', []))}."})
        room["evidence"] = [*(room.get("evidence") or []),
                            {"page": found.get("page"), "excerpt": ", ".join(found.get("labels", []))}]
    return proposal


def _with_accepted_equipment(paths, proposal):
    """Every valued equipment item goes into its room, labelled with where its value came from
    (equipment_catalogue_service: data sheet, matched model, typical or generic value). Items with no value or no
    room are listed, not counted; the room's typical equipment allowance stays as a floor (ai.ai_preliminary)."""
    from backend import equipment_catalogue_service
    names = [row["label"] for row in proposal.get("rooms", []) if row.get("label")]
    resolution = equipment_catalogue_service.resolve({"review_dir": str(paths["root"])}, names)
    by_label = {row.get("label"): row for row in proposal.get("rooms", [])}
    for room in by_label.values():
        room["equipment_catalogue_managed"] = True
        # The catalogue resolution owns drawing equipment. Keep separately entered project equipment.
        room["equipment"] = [item for item in room.get("equipment", [])
                             if item.get("origin") == "contractor_override"]
    for item in resolution["records"]:
        room = by_label.get(item.get("room"))
        if room is None or item["status"] not in equipment_catalogue_service.COUNTED:
            continue
        room.setdefault("equipment", []).append({
            "name": item["name"], "quantity": item["quantity"], "equipment_id": item["id"],
            "rated_input_w": item["sensible_w"], "heat_to_space_factor": 1.0, "latent_w": item["latent_w"],
            **({"equipment_schedule": item["schedule"]} if item.get("schedule") else {}),
            **({"diversity_factor": item["diversity_factor"]} if item.get("diversity_factor") is not None else {}),
            "catalogue_hash": item["catalogue_hash"],
            "catalogue_id": item.get("catalogue_id") or item.get("typical_id"), "origin": item["origin"],
            **({"kind": item["kind"]} if item.get("kind") else {}),
            "source": f"{item['label']}: {item.get('source') or ''}".rstrip(": "),
            "evidence": [{"page": page, "excerpt": item["name"], "reference": item.get("source") or item["label"]}
                         for page in item["pages"]]})
    proposal["equipment_catalogue_coverage"] = resolution
    return proposal


def _skill_room_display_label(finding):
    """Turn a cited room-scope description into a display label when the plan has no text label."""
    label = str(finding.get("original_label") or finding.get("label") or "").strip()
    if label:
        return label
    scope = str(finding.get("scope") or "").strip()
    scope = re.split(r"[.;]", scope, maxsplit=1)[0]
    scope = re.sub(r"^(?:candidate|enclosed)\s+", "", scope, flags=re.IGNORECASE)
    scope = re.split(r"\s+(?:with|including|containing)\s+", scope, maxsplit=1, flags=re.IGNORECASE)[0]
    scope = re.sub(r"\b(?:compartment|space|room|area)\s*$", "", scope, flags=re.IGNORECASE)
    scope = re.sub(r"\baccess/lobby\b", "lobby", scope, flags=re.IGNORECASE)
    scope = re.sub(r"\s+", " ", scope).strip(" -,:;")
    if not scope:
        return ""
    words = scope.split()
    return " ".join("WC" if word.casefold() == "wc" else word.capitalize() for word in words)


def _proposal_with_skill_findings(paths):
    run = _read(paths["run"], {})
    proposal = room_proposal(run, paths["root"])

    # Runtime skills produce bounded proposals, not calculation artifacts.
    # Join their room-use findings into the existing preliminary proposal so
    # the established deterministic room-use/internal-gains resolvers actually
    # consume them. Previously the skill run could finish successfully while
    # the resolver still classified legacy labels on its own.
    manifest = _read(paths["root"] / "skill_workflow_run.json", {})
    run_id = manifest.get("run_id")
    skill_dir = paths["root"] / "skill_workflow_runs" / str(run_id) / "proposals" if run_id else None
    if not skill_dir:
        return proposal
    from backend import skill_workflow_service
    current_source_fingerprint = skill_workflow_service._source_fingerprint(
        skill_workflow_service._project_paths({"id": "", "review_dir": str(paths["root"])}),
        skill_workflow_service.load_catalog())
    manifest_source_fingerprint = manifest.get("source_fingerprint")
    if not manifest_source_fingerprint or manifest_source_fingerprint != current_source_fingerprint:
        return proposal
    decisions = _read(paths["root"] / "skill_review_decisions.json", {}).get("decisions", {})
    identity_proposal = _read(skill_dir / "room_identity_use.json", {})
    fields = identity_proposal.get("proposal_fields", {}) if isinstance(identity_proposal, dict) else {}
    identity_rows = fields.get("rooms", []) if isinstance(fields, dict) else []
    citations = {
        str(row.get("citation_id") or row.get("id")): row for row in identity_proposal.get("citations", [])
        if isinstance(row, dict) and (row.get("citation_id") or row.get("id"))
    } if isinstance(identity_proposal, dict) else {}
    citations_by_page = {}
    for citation in citations.values():
        page = citation.get("physical_pdf_page") or citation.get("physical_page") or citation.get("page")
        if isinstance(page, int):
            citations_by_page.setdefault(page, citation)
    inference_by_id = {}
    for inference in identity_proposal.get("inferences", []) if isinstance(identity_proposal, dict) else []:
        if not isinstance(inference, dict):
            continue
        match = re.search(r"rooms\[([^\]]+)\]", str(inference.get("field", "")))
        if match:
            inference_by_id.setdefault(match.group(1), []).append(inference)
    envelope_confidence = identity_proposal.get("confidence") if isinstance(identity_proposal, dict) else None
    try:
        envelope_confidence = float(envelope_confidence)
    except (TypeError, ValueError):
        envelope_confidence = 0.0
    taxonomy_ids = set(room_use_resolution.load_taxonomy()["categories"])
    from backend.calculation_extraction_service import _room_geometry_skill_proposals
    geometry_candidates = {
        str(row.get("room_id")): row for row in _room_geometry_skill_proposals(paths["root"])
        if isinstance(row, dict) and row.get("room_id")
    }
    # Only add an identity-only sanitary room to the preliminary model when
    # the same current geometry run produced one active, calibrated area for
    # that exact stable room ID.  This prevents furniture/function labels from
    # becoming duplicate rooms and keeps unclosed boundaries out.
    active_area_by_identity = {}
    possible_sanitary_geometry_ids = {
        str(row.get("room_id")): row for row in (identity_rows if isinstance(identity_rows, list) else [])
        if isinstance(row, dict) and not row.get("taxonomy_id")
        and any(term in str(row.get("scope") or "").casefold()
                for term in ("wc", "toilet", "bathroom", "sanitary", "lobby", "amenities"))
        and str(row.get("room_id") or "") in geometry_candidates
    }
    if possible_sanitary_geometry_ids:
        geometry = _preliminary_geometry(paths)
        for entity in geometry.get("entities", []) if isinstance(geometry, dict) else []:
            if not isinstance(entity, dict) or entity.get("kind") != "area" or entity.get("geometry_status") not in {"ai_estimated", "geometry_confirmed"}:
                continue
            value = entity.get("value") if isinstance(entity.get("value"), dict) else {}
            identity_id = str(value.get("room_identity_id") or "").strip()
            area = ai_preliminary._number(value.get("area_m2"))
            if identity_id and area and area > 0:
                active_area_by_identity.setdefault(identity_id, []).append((entity, value))
    accepted_rows = []
    for index, suggested in enumerate(identity_rows if isinstance(identity_rows, list) else []):
        if not isinstance(suggested, dict):
            continue
        decision = decisions.get(f"room_identity_use:rooms:{index}", {})
        current_decision = (decision.get("run_id") == run_id
                            and decision.get("source_fingerprint") == current_source_fingerprint)
        if current_decision and decision.get("status") == "rejected":
            continue
        finding = decision.get("value", suggested) if current_decision and decision.get("status") == "accepted" else suggested
        room_id = str(finding.get("room_id", ""))
        supporting = inference_by_id.get(room_id, [])
        inference_confidence = max((float(item.get("confidence", 0)) for item in supporting
                                    if isinstance(item.get("confidence"), (int, float))), default=0.0)
        confidence = finding.get("confidence", inference_confidence or envelope_confidence)
        try:
            confidence = float(confidence)
        except (TypeError, ValueError):
            confidence = 0.0
        evidence_pages = finding.get("evidence_page_ids", [])
        has_source = isinstance(evidence_pages, list) and any(
            isinstance(page, int) and page in citations_by_page for page in evidence_pages
        )
        category = finding.get("taxonomy_id")
        geometry_candidate = geometry_candidates.get(room_id)
        active_area = active_area_by_identity.get(room_id, [])
        scope_text = str(finding.get("scope") or "").casefold()
        sanitary_scope = any(term in scope_text for term in ("wc", "toilet", "bathroom", "sanitary", "lobby", "amenities"))
        can_draft_sanitary_room = (
            not category and sanitary_scope and confidence >= 0.65 and has_source
            and geometry_candidate is not None and len(active_area) == 1
        )
        if not (current_decision and decision.get("status") == "accepted"):
            if not can_draft_sanitary_room and (confidence < 0.8 or category not in taxonomy_ids or not has_source):
                continue
        if isinstance(finding, dict):
            finding = deepcopy(finding)
            if can_draft_sanitary_room:
                geometry_value = active_area[0][1]
                geometry_confidence = ai_preliminary._number(
                    geometry_candidate.get("confidence_score", geometry_candidate.get("confidence"))
                )
                area_confidence = ai_preliminary._number(geometry_value.get("confidence_score"))
                draft_confidence = min(confidence, geometry_confidence or confidence, area_confidence or confidence)
                finding["_draft_category"] = "ancillary_conditioned"
                finding["_draft_label"] = _skill_room_display_label(finding)
                finding["_draft_level"] = str(finding.get("level") or geometry_value.get("level_name") or "Unassigned level")
                finding["_draft_confidence"] = draft_confidence
            else:
                finding["_draft_confidence"] = confidence
            accepted_rows.append((index, finding))
    if not accepted_rows:
        return proposal
    rooms_by_id = {
        str(row.get("room_id")): row for row in proposal["rooms"]
        if isinstance(row, dict) and row.get("room_id")
    }
    rooms_by_label = {
        str(row.get("label", "")).strip().casefold(): row for row in proposal["rooms"]
        if isinstance(row, dict) and row.get("label")
    }
    # A finding for a merged same-name room ("Ensuite", saved before separate rooms of one name were told apart) is
    # each numbered room's ("Ensuite (1)", "(2)", ...): it must not bring the merged room back as an extra room.
    occurrences = {}
    for row in proposal["rooms"]:
        if isinstance(row, dict) and row.get("source") == "numbered_from_repeated_label" and row.get("repeated_label"):
            merged = room_use_resolution.room_identity(row["repeated_label"], row.get("level_name") or "Unassigned level")
            occurrences.setdefault(merged, []).append(row)
    expanded = []
    for index, finding in accepted_rows:
        merged = str(finding.get("room_id", "")) if isinstance(finding, dict) else ""
        if merged in occurrences and merged not in rooms_by_id:
            for row in occurrences[merged]:
                inference_by_id.setdefault(str(row["room_id"]), inference_by_id.get(merged, []))
                expanded.append((index, {**deepcopy(finding), "room_id": str(row["room_id"]), "original_label": row["label"]}))
        else:
            expanded.append((index, finding))
    accepted_rows = expanded
    unresolved_fields = identity_proposal.get("unresolved_fields", []) if isinstance(identity_proposal, dict) else []
    candidates = list(geometry_candidates.values())
    accepted_room_ids = set()
    for index, finding in accepted_rows:
        if not isinstance(finding, dict):
            continue
        room_id = str(finding.get("room_id", ""))
        accepted_room_ids.add(room_id)
        row = rooms_by_id.get(room_id) or rooms_by_label.get(str(finding.get("original_label", "")).strip().casefold())
        if not row:
            source_refs = []
            for cited in finding.get("citations", []) if isinstance(finding.get("citations"), list) else []:
                if not isinstance(cited, dict):
                    continue
                page = cited.get("physical_pdf_page") or cited.get("physical_page") or cited.get("page")
                if isinstance(page, int):
                    source_refs.append({"page": page, "drawing_number": cited.get("drawing_identity", ""),
                                        "title": cited.get("title", ""),
                                        "excerpt": cited.get("visual_evidence") or cited.get("excerpt") or ""})
            for citation_ref in finding.get("evidence_page_ids", []):
                citation = citations.get(str(citation_ref)) or citations_by_page.get(citation_ref)
                if not citation:
                    continue
                page = citation.get("physical_pdf_page") or citation.get("physical_page") or citation.get("page")
                if isinstance(page, int):
                    source_refs.append({"page": page, "drawing_number": citation.get("drawing_identity", ""),
                                        "title": citation.get("title", ""), "excerpt": citation.get("excerpt_or_crop", "")})
            if not source_refs:
                continue
            label = str(finding.get("_draft_label") or finding.get("original_label") or finding.get("label") or "").strip()
            if not label:
                continue
            row = {"kind": "room", "room_id": room_id, "label": label,
                   "level_name": finding.get("_draft_level") or finding.get("level") or "Unassigned level",
                   "page": source_refs[0]["page"], "source_pages": [item["page"] for item in source_refs],
                   "evidence": source_refs, "identity_source": "current_cited_room_identity_skill",
                   "geometry_identity_id": room_id, "direct_label_verified": False}
            proposal.setdefault("rooms", []).append(row)
            rooms_by_id[room_id] = row
            rooms_by_label[label.casefold()] = row
        row.setdefault("room_id", room_id)
        row.setdefault("level_name", finding.get("level") or "Unassigned level")
        category = finding.get("_draft_category") or finding.get("taxonomy_id")
        decision = decisions.get(f"room_identity_use:rooms:{index}", {})
        row["room_use_reviewed"] = bool(decision.get("run_id") == run_id
            and decision.get("source_fingerprint") == current_source_fingerprint and decision.get("status") == "accepted"
            and decision.get("reviewer") and not str(decision.get("reviewer")).startswith("AI")
            and decision.get("source") != "ai_high_confidence")
        supporting_inferences = inference_by_id.get(room_id, [])
        taxonomy_inference = next((item for item in supporting_inferences if item.get("field", "").endswith(".taxonomy_id")), None)
        inferred_value = taxonomy_inference.get("value") if isinstance(taxonomy_inference, dict) else None
        if category:
            row["room_use_category"] = category
            row["room_use_rationale"] = (
                "AI identifies this as an amenity from the cited WC/toilet/lobby plan evidence; inclusion in comfort-HVAC scope is a provisional Phase 1 assumption because the drawing does not establish conditioning."
                if finding.get("_draft_category") else
                str(taxonomy_inference.get("method", "Skill interpretation of cited room evidence.")) if taxonomy_inference else
                "Skill-selected controlled room-use category."
            )
            row["confidence"] = finding.get("_draft_confidence", row.get("confidence", 0.65))
            if finding.get("_draft_category"):
                row["geometry_identity_id"] = room_id
                row["direct_label_verified"] = False
                row["room_use_assumption"] = "Assumed comfort-conditioned for this draft; confirm only if the HVAC drawings show it is exhaust-only or otherwise unconditioned."
        evidence = row.get("evidence") if isinstance(row.get("evidence"), list) else []
        for citation_id in finding.get("evidence_page_ids", []):
            citation = citations.get(str(citation_id)) or citations_by_page.get(citation_id)
            if citation:
                ref = {"page": citation.get("physical_pdf_page"), "drawing_number": citation.get("drawing_identity", ""),
                       "title": citation.get("title", ""), "excerpt": citation.get("excerpt_or_crop", "")}
                if ref.get("page") and ref not in evidence:
                    evidence.append(ref)
        row["evidence"] = evidence
        # A source-system label explicitly reported absent from the plan is not
        # direct-label evidence and cannot overrule the AI's cited category.
        if any(isinstance(item, dict) and room_id in str(item.get("field", "")) and "original_label" in str(item.get("field", ""))
               for item in unresolved_fields):
            row["direct_label_verified"] = False
        matching_inference = next((item for item in supporting_inferences if isinstance(item.get("value"), dict)
                                   and item["value"].get("boundary_status") == "Functional zone; independent room separation unresolved"), None)
        candidate = next((item for item in candidates if isinstance(item, dict) and item.get("room_id") == room_id), None)
        if matching_inference or (candidate and "parent_connected_zone_boundary" in candidate.get("unresolved_fields", [])):
            # A bar/service subarea without its own boundary must not receive a
            # second room load on top of the connected customer zone.
            row["non_counting_functional_subarea"] = True
            row["calculation_scope_override"] = "unresolved_scope"
            row["room_use_rationale"] = (row.get("room_use_rationale", "") +
                " Independent area is not counted because the drawing shows a functional subarea without a separate closed boundary.").strip()
    # Capture an explicitly described counted seating schedule as occupancy
    # evidence. The citation is retained; no schedule/profile number is
    # manufactured when the skill did not report a count.
    for observation in identity_proposal.get("observations", []) if isinstance(identity_proposal, dict) else []:
        if not isinstance(observation, dict):
            continue
        seat_match = re.search(r"\b(\d{1,4})\s+seats?\b", str(observation.get("detail", "")), re.IGNORECASE)
        if not seat_match or "schedule" not in str(observation.get("detail", "")).casefold():
            continue
        citation = next((citations.get(key) for key in observation.get("citation_ids", []) if citations.get(key)), None)
        page = citation.get("physical_pdf_page") if citation else None
        if page:
            for row in proposal["rooms"]:
                if (isinstance(row, dict) and str(row.get("room_id", "")).endswith(":shop")
                        and str(row.get("room_id", "")) in accepted_room_ids):
                    row["seat_count"] = int(seat_match.group(1))
                    row["evidence"] = row.get("evidence", []) + [{"page": page, "drawing_number": citation.get("drawing_identity", ""),
                        "title": citation.get("title", ""), "excerpt": f"Seating schedule: {seat_match.group(1)} seats."}]
                    break
            break
    return proposal


def _current_high_confidence_skill_rows(paths, subskill_id, field_name, decisions, *, min_confidence=0.6):
    """Read current, sufficiently confident skill rows for the Phase 1 draft only.

    A current explicit rejection wins. Otherwise high-confidence rows may feed
    the draft; the existing geometry/material validators still decide whether
    the row can contribute to a room load.
    """
    manifest = _read(paths["root"] / "skill_workflow_run.json", {})
    run_id = manifest.get("run_id")
    if not run_id:
        return [], {}
    from backend import skill_workflow_service
    source_fp = skill_workflow_service._source_fingerprint(
        skill_workflow_service._project_paths({"id": "", "review_dir": str(paths["root"])}),
        skill_workflow_service.load_catalog(),
    )
    if manifest.get("source_fingerprint") != source_fp:
        return [], {}
    subskill_state = manifest.get("subskills", {}).get(subskill_id, {})
    if subskill_state.get("status") not in {"running", "provisional", "needs_review", "resolved", "completed"}:
        return [], {}
    path = paths["root"] / "skill_workflow_runs" / str(run_id) / "proposals" / f"{subskill_id}.json"
    raw = _read(path, {})
    confidence = raw.get("confidence")
    try:
        confidence = float(confidence)
    except (TypeError, ValueError):
        confidence = 0.0
    citations = {}
    for citation in raw.get("citations", []) if isinstance(raw.get("citations"), list) else []:
        if not isinstance(citation, dict):
            continue
        citation_id = str(citation.get("citation_id") or citation.get("id") or "")
        page = next((citation.get(key) for key in ("physical_pdf_page", "physical_page", "page", "source_page")
                     if isinstance(citation.get(key), int)), None)
        if citation_id and page:
            citations[citation_id] = {
                "page": page,
                "drawing_identity": str(citation.get("drawing_identity") or ""),
                "excerpt": str(citation.get("excerpt_or_crop") or citation.get("excerpt") or citation.get("title") or ""),
                "visual_evidence": str(citation.get("visual_evidence") or citation.get("crop_description") or ""),
            }
    inference_by_target = {}
    for inference in raw.get("inferences", []) if isinstance(raw.get("inferences"), list) else []:
        if not isinstance(inference, dict):
            continue
        target_field = str(inference.get("field") or "")
        if "." not in target_field:
            continue
        target_id, inferred_field = target_field.rsplit(".", 1)
        inference_by_target.setdefault(target_id, {})[inferred_field] = deepcopy(inference)
    fields = raw.get("proposal_fields", {})
    rows = fields.get(field_name, []) if isinstance(fields, dict) else []
    selected = []
    for index, suggested in enumerate(rows if isinstance(rows, list) else []):
        if not isinstance(suggested, dict):
            continue
        decision = decisions.get(f"{subskill_id}:{field_name}:{index}", {})
        current_decision = (decision.get("run_id") == run_id and decision.get("source_fingerprint") == source_fp)
        if current_decision and decision.get("status") == "rejected":
            continue
        row = decision.get("value", suggested) if current_decision and decision.get("status") == "accepted" else suggested
        row_confidence = row.get("confidence", confidence) if isinstance(row, dict) else confidence
        try:
            row_confidence = float(row_confidence)
        except (TypeError, ValueError):
            row_confidence = confidence
        # These findings feed a draft calculation, not an accepted ledger value.
        # Domain-specific callers may admit cited scale traces below the general
        # threshold; their original confidence remains attached to the result.
        if not (current_decision and decision.get("status") == "accepted") and row_confidence < min_confidence:
            continue
        if isinstance(row, dict):
            row = deepcopy(row)
            target_id = str(row.get("surface_id") or row.get("opening_id") or "")
            if target_id and target_id in inference_by_target:
                row["_numeric_inferences"] = inference_by_target[target_id]
            selected.append((index, row, row_confidence))
    return selected, citations


def _supported_uncertainty_range(row, field, citations, point_value=None):
    """Return a cited numeric interval from a skill inference, if it is complete.

    Intervals are deliberately optional. Confidence scores are not converted
    into guessed error bars; a range is shown only when the skill supplied
    finite bounds, a method, and citations that resolve to this source set.
    """
    inferences = row.get("_numeric_inferences", {}) if isinstance(row, dict) else {}
    inference = inferences.get(field) if isinstance(inferences, dict) else None
    interval = inference.get("uncertainty_range") if isinstance(inference, dict) else None
    if not isinstance(interval, dict):
        return None
    try:
        low, high = float(interval.get("low")), float(interval.get("high"))
        point = float(point_value if point_value is not None else inference.get("value"))
    except (TypeError, ValueError):
        return None
    if not all(math.isfinite(value) for value in (low, high, point)) or low < 0 or high < low:
        return None
    if not low - 1e-9 <= point <= high + 1e-9:
        return None
    method = str(interval.get("method") or "").strip()
    citation_ids = interval.get("citation_ids")
    if not method or not isinstance(citation_ids, list) or not citation_ids:
        return None
    supported_citations = [deepcopy(citations[str(item)]) for item in citation_ids if str(item) in citations]
    if len(supported_citations) != len({str(item) for item in citation_ids}) or not supported_citations:
        return None
    return {"low": low, "high": high, "method": method, "citations": supported_citations}


def _pixel_rectangle(inference):
    """Return a validated axis-aligned pixel rectangle and its scale from a cited inference."""
    if not isinstance(inference, dict) or not str(inference.get("method") or "").strip():
        return None
    operands = inference.get("unrounded_operands", {})
    points = operands.get("boundary_points_px") if isinstance(operands, dict) else None
    if not isinstance(points, list) or len(points) != 4:
        return None
    try:
        xs = [float(point[0]) for point in points]
        ys = [float(point[1]) for point in points]
        scale_x = float(operands["scale_x_m_per_px"])
        scale_y = float(operands["scale_y_m_per_px"])
    except (KeyError, TypeError, ValueError, IndexError):
        return None
    if not all(math.isfinite(value) for value in (*xs, *ys, scale_x, scale_y)) or min(scale_x, scale_y) <= 0:
        return None
    if len({round(value, 5) for value in xs}) != 2 or len({round(value, 5) for value in ys}) != 2:
        return None
    if abs(scale_x - scale_y) > max(scale_x, scale_y) * 0.01:
        return None
    left, right, top, bottom = min(xs), max(xs), min(ys), max(ys)
    if right <= left or bottom <= top:
        return None
    computed = (right - left) * scale_x * (bottom - top) * scale_y
    try:
        reported = float(inference.get("value"))
    except (TypeError, ValueError):
        return None
    if not math.isfinite(reported) or abs(computed - reported) > max(0.05, computed * 0.01):
        return None
    return {"left": left, "right": right, "top": top, "bottom": bottom,
            "scale_x": scale_x, "scale_y": scale_y, "area_m2": computed}


def _complete_opening_coverage(area_rows, opening_matches, opening_properties, *, area_citations, property_citations):
    """Derive a complete host opening total only from a contiguous, cited, full-height pixel trace."""
    properties_by_id = {str(row.get("opening_id")): (row, score)
                        for _, row, score in opening_properties if row.get("opening_id")}
    matches_by_host = {}
    for _, match, score in opening_matches:
        host_id = str(match.get("host_wall_id") or "")
        opening_id = str(match.get("opening_id") or "")
        if host_id and opening_id:
            matches_by_host.setdefault(host_id, []).append((match, score))

    derived = {}
    for _, area_row, area_score in area_rows:
        host_id = str(area_row.get("surface_id") or "")
        gross = ai_preliminary._number(area_row.get("gross_area_m2"))
        host_inference = (area_row.get("_numeric_inferences") or {}).get("gross_area_m2")
        host_rect = _pixel_rectangle(host_inference)
        host_inference_citations = host_inference.get("citation_ids", []) if isinstance(host_inference, dict) else []
        host_sources = [area_citations.get(str(item)) for item in host_inference_citations]
        host_sources = [item for item in host_sources if item]
        if not host_id or gross is None or gross <= 0 or not host_rect or not host_sources:
            continue
        host_page = host_sources[0]["page"]
        host_drawing = host_sources[0]["drawing_identity"]
        if not host_drawing or any(item["page"] != host_page or item["drawing_identity"] != host_drawing for item in host_sources):
            continue
        host_matches = matches_by_host.get(host_id, [])
        if not host_matches:
            continue
        openings = []
        all_citation_ids = list(area_row.get("citation_ids", []))
        confidence = float(area_score)
        for match, match_score in host_matches:
            opening_id = str(match.get("opening_id") or "")
            prop_and_score = properties_by_id.get(opening_id)
            if not prop_and_score:
                openings = []
                break
            prop, prop_score = prop_and_score
            opening_area = ai_preliminary._number(prop.get("opening_area_m2"))
            inference = (prop.get("_numeric_inferences") or {}).get("opening_area_m2")
            rect = _pixel_rectangle(inference)
            inference_citations = inference.get("citation_ids", []) if isinstance(inference, dict) else []
            sources = [property_citations.get(str(item)) for item in inference_citations]
            sources = [item for item in sources if item]
            source_id = str(prop.get("source_id") or "").casefold()
            if (opening_area is None or opening_area <= 0 or not rect or not sources
                    or not re.search(r"elevation[-_ ]?1", source_id)
                    or any(item["page"] != host_page or item["drawing_identity"] != host_drawing for item in sources)):
                openings = []
                break
            if (abs(rect["top"] - host_rect["top"]) > 2 or abs(rect["bottom"] - host_rect["bottom"]) > 2
                    or abs(rect["scale_x"] - host_rect["scale_x"]) > host_rect["scale_x"] * 0.01
                    or abs(rect["scale_y"] - host_rect["scale_y"]) > host_rect["scale_y"] * 0.01
                    or rect["left"] < host_rect["left"] - 2 or rect["right"] > host_rect["right"] + 2
                    or abs(rect["area_m2"] - opening_area) > max(0.05, opening_area * 0.01)):
                openings = []
                break
            openings.append((rect, opening_area))
            confidence = min(confidence, float(match_score), float(prop_score))
            all_citation_ids.extend(prop.get("citation_ids", []))
            all_citation_ids.extend(inference_citations)
        if len(openings) != len(host_matches):
            continue
        openings.sort(key=lambda pair: pair[0]["left"])
        for (previous, _), (current, _) in zip(openings, openings[1:]):
            gap = current["left"] - previous["right"]
            if gap < -2 or gap > 2:
                openings = []
                break
        if not openings:
            continue
        first, last = openings[0][0], openings[-1][0]
        host_width = host_rect["right"] - host_rect["left"]
        if (first["left"] - host_rect["left"] > host_width * 0.05
                or host_rect["right"] - last["right"] > host_width * 0.05):
            continue
        opening_area_total = sum(area for _, area in openings)
        pixel_union_area = ((last["right"] - first["left"]) * host_rect["scale_x"]
                            * (host_rect["bottom"] - host_rect["top"]) * host_rect["scale_y"])
        if abs(pixel_union_area - opening_area_total) > max(0.1, opening_area_total * 0.01):
            continue
        net_area = gross - opening_area_total
        if net_area <= 0:
            continue
        derived_row = deepcopy(area_row)
        derived_row.update({
            "opening_area_m2": round(opening_area_total, 2),
            "net_opaque_area_m2": round(net_area, 2),
            "opening_coverage": "complete",
            "confidence": confidence,
            "citation_ids": sorted({str(item) for item in all_citation_ids if item}),
            "formula": (f"{area_row.get('formula') or 'host gross area'}; subtract {len(openings)} matched, contiguous, full-height opening areas "
                        "whose cited pixel rectangles share the same elevation-1 coordinate frame"),
            "_coverage_method": "cited_contiguous_full_height_pixel_rectangles",
        })
        derived[host_id] = (derived_row, confidence)
    return derived


def _merge_phase1_skill_proposals(paths, proposal):
    """Join validated high-confidence envelope and opening skill findings into the draft."""
    review = _read(paths["root"] / "skill_review_decisions.json", {})
    decisions = review.get("decisions", {}) if isinstance(review, dict) else {}
    room_rows = [row for row in proposal.get("rooms", []) if isinstance(row, dict)]
    rooms_by_id = {str(row.get("room_id")): row for row in room_rows if row.get("room_id")}
    rooms_by_label = {str(row.get("label", "")).strip().casefold(): row for row in room_rows if row.get("label")}
    surfaces, surface_citations = _current_high_confidence_skill_rows(paths, "surface_inventory", "surfaces", decisions)
    areas, area_citations = _current_high_confidence_skill_rows(
        paths, "surface_area", "areas", decisions, min_confidence=0.5,
    )
    constructions, construction_citations = _current_high_confidence_skill_rows(paths, "construction_matching", "constructions", decisions)
    boundaries, boundary_citations = _current_high_confidence_skill_rows(paths, "boundary_resolution", "boundaries", decisions)
    matches, match_citations = _current_high_confidence_skill_rows(paths, "cross_sheet_opening_match", "matches", decisions)
    properties, property_citations = _current_high_confidence_skill_rows(
        paths, "glazing_properties", "properties", decisions, min_confidence=0.55,
    )
    complete_coverage = _complete_opening_coverage(
        areas, matches, properties, area_citations=area_citations, property_citations=property_citations,
    )
    areas_by_id = {str(row.get("surface_id")): (row, score) for _, row, score in areas if row.get("surface_id")}
    areas_by_id.update(complete_coverage)
    construction_by_id = {str(row.get("surface_id")): (row, score) for _, row, score in constructions if row.get("surface_id")}
    boundary_by_id = {str(row.get("surface_id")): (row, score) for _, row, score in boundaries if row.get("surface_id")}

    def evidence_for(row, citations, page_fallback=None):
        evidence = [deepcopy(item) for item in row.get("evidence", []) if isinstance(item, dict) and item.get("page")]
        row_citations = row.get("citations", [])
        if isinstance(row_citations, list):
            evidence.extend({"page": item.get("page"), "drawing_number": item.get("drawing_identity", ""),
                             "excerpt": item.get("excerpt") or item.get("excerpt_or_crop") or item.get("crop_description", "")}
                            for item in row_citations if isinstance(item, dict) and isinstance(item.get("page"), int))
        ids = row.get("citation_ids", [])
        if isinstance(ids, list):
            evidence.extend(deepcopy(citations[str(item)]) for item in ids if str(item) in citations)
        if not evidence:
            page = row.get("page") or page_fallback
            if isinstance(page, int):
                evidence.append({"page": page, "excerpt": str(row.get("excerpt") or row.get("label") or row.get("surface_id") or "AI skill finding")})
        unique = {(item.get("page"), item.get("excerpt", "")): item for item in evidence}
        return list(unique.values())

    existing_surface_keys = {str(row.get("surface_key") or row.get("candidate_id") or "") for row in proposal.get("surfaces", []) if isinstance(row, dict)}
    surface_lookup = {}
    for _, raw, inventory_score in surfaces:
        surface_id = str(raw.get("surface_id") or "").strip()
        if not surface_id or surface_id in existing_surface_keys:
            continue
        owners = raw.get("owner_ids", [])
        owners = owners if isinstance(owners, list) else [owners]
        owner = next((rooms_by_id.get(str(value)) for value in owners if str(value) in rooms_by_id), None)
        if owner is None:
            owner = next((rooms_by_label.get(str(value).strip().casefold()) for value in owners
                          if str(value).strip().casefold() in rooms_by_label), None)
        if owner is None or len(owners) != 1:
            continue
        area_record, area_score = areas_by_id.get(surface_id, ({}, inventory_score))
        construction, construction_score = construction_by_id.get(surface_id, ({}, inventory_score))
        boundary, boundary_score = boundary_by_id.get(surface_id, ({}, inventory_score))
        physical_type = str(raw.get("type") or raw.get("physical_type") or "").casefold()
        if physical_type in {"opaque_wall", "external_wall"}:
            physical_type = "wall"
        if physical_type not in {"wall", "roof", "floor", "ceiling", "partition"}:
            continue
        thermal_role = str(boundary.get("method") or raw.get("thermal_role") or "unresolved").casefold()
        if thermal_role in {"outdoor", "outside", "outdoors"}:
            thermal_role = "external"
        gross_area = ai_preliminary._number(area_record.get("gross_area_m2"))
        if gross_area is None:
            gross_area = ai_preliminary._number(raw.get("gross_area_m2", raw.get("area_m2")))
        if gross_area is None or gross_area <= 0:
            continue
        evidence = evidence_for(raw, surface_citations)
        evidence.extend(evidence_for(area_record, area_citations))
        evidence.extend(evidence_for(construction, construction_citations))
        evidence.extend(evidence_for(boundary, boundary_citations))
        if not evidence:
            continue
        owner_label = str(owner.get("label") or raw.get("owner_label") or "")
        owner_level = str(owner.get("level_name") or raw.get("level") or "Unassigned level")
        confidence = min(inventory_score, area_score, construction_score, boundary_score)
        opening_area = ai_preliminary._number(area_record.get("opening_area_m2"))
        net_area = ai_preliminary._number(area_record.get("net_opaque_area_m2"))
        opening_coverage = str(area_record.get("opening_coverage") or "unknown").casefold()
        if physical_type in {"floor", "ceiling", "roof"} and opening_coverage == "unknown":
            # Phase 1's opening subtraction applies to wall-hosted doors and
            # glazing. Horizontal penetrations are outside this surface-area
            # contract and must not make a measured floor/ceiling disappear.
            opening_coverage = "not_applicable"
        if physical_type == "wall" and (opening_area is None or net_area is None) and opening_coverage not in {"complete", "reviewer_entered", "not_applicable"}:
            # The opaque-wall solver currently falls back from a null net area
            # to gross area. Exclude uncertain mixed-opening walls until that
            # solver can represent a bounded opaque-area estimate safely.
            continue
        supported_ranges = []
        area_range_field = "net_opaque_area_m2" if net_area is not None else "gross_area_m2"
        area_range_point = net_area if net_area is not None else gross_area
        # Gross-area bounds can be reused for the opaque area only when no
        # opening subtraction is needed. Otherwise retain only a range the
        # drawing skill explicitly gave for net opaque area.
        if area_range_field == "gross_area_m2" and opening_area not in (None, 0):
            area_range_field = ""
        area_range = (_supported_uncertainty_range(area_record, area_range_field, area_citations, area_range_point)
                      if area_range_field else None)
        if area_range:
            supported_ranges.append({"field": "area_m2", **area_range})
        u_value = ai_preliminary._number(construction.get("u_value_w_m2k"))
        u_range = _supported_uncertainty_range(construction, "u_value_w_m2k", construction_citations, u_value)
        if u_range:
            supported_ranges.append({"field": "u_value_w_m2k", **u_range})
        row = {
            "surface_key": surface_id, "label": str(raw.get("label") or surface_id),
            "owner_room_id": owner.get("room_id", ""), "owner_room_label": owner_label,
            "owner_level_name": owner_level, "physical_type": physical_type,
            "thermal_role": thermal_role,
            "external_exposure": "external" if thermal_role == "external" else str(raw.get("external_exposure") or ""),
            "boundary_condition": str(boundary.get("adjacent_owner") or raw.get("adjacent_space") or "outside" if thermal_role == "external" else "unresolved"),
            "orientation": str(raw.get("orientation") or "").upper(),
            "gross_area_m2": gross_area, "net_opaque_area_m2": net_area,
            "opening_coverage": opening_coverage, "construction_id": str(construction.get("assembly_id") or ""),
            "u_value_w_m2k": u_value, "supported_uncertainty_ranges": supported_ranges,
            "confidence": confidence, "page": evidence[0]["page"], "evidence": evidence,
            "rationale": ("Cited AI surface inventory joined to draft area, construction and boundary findings; "
                          "contiguous full-height opening coverage was checked from the shared elevation pixel geometry."
                          if area_record.get("_coverage_method") == "cited_contiguous_full_height_pixel_rectangles"
                          else "Cited AI surface inventory joined to draft area, construction and boundary findings; provisional calculation input."),
            "assumptions": (["ai_skill_surface_proposal"] +
                            (["cited_contiguous_full_height_pixel_rectangles"]
                             if area_record.get("_coverage_method") == "cited_contiguous_full_height_pixel_rectangles" else [])),
            "conflicts": [],
        }
        proposal.setdefault("surfaces", []).append(row)
        existing_surface_keys.add(surface_id)
        surface_lookup[surface_id] = row

    exposures, exposure_citations = _current_high_confidence_skill_rows(paths, "exposure_orientation", "exposures", decisions)
    properties_by_id = {str(row.get("opening_id")): (row, score) for _, row, score in properties if row.get("opening_id")}
    exposures_by_id = {str(row.get("opening_id")): (row, score) for _, row, score in exposures if row.get("opening_id")}
    existing_opening_keys = {str(row.get("opening_key") or row.get("candidate_id") or "") for row in proposal.get("openings", []) if isinstance(row, dict)}
    for _, match, match_score in matches:
        opening_id = str(match.get("opening_id") or "").strip()
        if not opening_id or opening_id in existing_opening_keys:
            continue
        prop, prop_score = properties_by_id.get(opening_id, ({}, match_score))
        exposure, exposure_score = exposures_by_id.get(opening_id, ({}, match_score))
        host_id = str(match.get("host_wall_id") or "")
        host = surface_lookup.get(host_id) or next((row for row in proposal.get("surfaces", [])
            if isinstance(row, dict) and str(row.get("surface_key") or row.get("candidate_id") or "") == host_id), None)
        owner = rooms_by_id.get(str(match.get("room_id") or ""))
        if owner is None and host:
            owner = rooms_by_label.get(str(host.get("owner_room_label") or "").strip().casefold())
        if owner is None or host is None:
            continue
        opening_area = ai_preliminary._number(prop.get("opening_area_m2"))
        if opening_area is None or opening_area <= 0:
            continue
        exposure_value = str(exposure.get("exposure") or "").casefold()
        if exposure_value not in {"external", "outdoor", "outside", "outdoors", "internal"}:
            host_exposure = str(host.get("external_exposure") or "").casefold()
            host_role = str(host.get("thermal_role") or "").casefold()
            if host_exposure == "external" or host_role in {"external", "outdoor", "outside", "outdoors"}:
                exposure_value = "external"
                # An opening inherits the host boundary only when there is no
                # explicit, current opening-level classification. Carry the
                # host's confidence and source evidence with that inference.
                exposure_score = min(match_score, float(host.get("confidence") or match_score))
            else:
                exposure_value = "unresolved"
        confidence = min(match_score, prop_score, exposure_score)
        # Draft proposals with cited scale-derived areas may score below 0.8.
        # Keep them provisional and visible so the model can produce its
        # automated Phase 1 estimate without treating the result as accepted.
        if confidence < 0.55:
            continue
        azimuth = ai_preliminary._number(exposure.get("azimuth_deg"))
        orientation = ("N", "E", "S", "W")[int(((azimuth or 0) % 360 + 45) // 90) % 4] if azimuth is not None else ""
        evidence = evidence_for(match, match_citations)
        evidence.extend(evidence_for(prop, property_citations))
        evidence.extend(evidence_for(exposure, exposure_citations))
        if exposure_value == "external" and not exposure.get("exposure"):
            evidence.extend(deepcopy(item) for item in host.get("evidence", []) if isinstance(item, dict))
        if not evidence:
            continue
        supported_ranges = []
        area_range = _supported_uncertainty_range(prop, "opening_area_m2", property_citations, opening_area)
        if area_range:
            supported_ranges.append({"field": "area_m2", **area_range})
        u_value = ai_preliminary._number(prop.get("u_value_w_m2k"))
        u_range = _supported_uncertainty_range(prop, "u_value_w_m2k", property_citations, u_value)
        if u_range:
            supported_ranges.append({"field": "u_value_w_m2k", **u_range})
        shgc = ai_preliminary._number(prop.get("solar_property")) if prop.get("solar_property_type") == "shgc" else None
        shgc_range = _supported_uncertainty_range(prop, "solar_property", property_citations, shgc) if shgc is not None else None
        if shgc_range:
            supported_ranges.append({"field": "shgc", **shgc_range})
        opening = {
            "opening_key": opening_id, "label": str(prop.get("label") or opening_id),
            "owner_room_id": owner.get("room_id", ""), "owner_room_label": owner.get("label", ""),
            "owner_level_name": owner.get("level_name", "Unassigned level"),
            "host_surface_key": host_id, "opening_area_m2": opening_area,
            "opening_value_origin": "ai_estimate",
            "explicit_glass_area_m2": ai_preliminary._number(prop.get("glass_area_m2")),
            "external_exposure": exposure_value,
            "orientation": orientation, "shading_category": "unshaded", "glazing_choice": prop.get("glazing_choice"),
            "u_value_w_m2k": u_value, "shgc": shgc,
            "glazing_source": str(prop.get("source_id") or "Cited PDF glazing property"),
            "confidence": confidence, "page": evidence[0]["page"], "evidence": evidence,
            "supported_uncertainty_ranges": supported_ranges,
            "assumptions": ["ai_skill_opening_proposal", "unshaded"],
        }
        proposal.setdefault("openings", []).append(opening)
        existing_opening_keys.add(opening_id)
    return proposal


def _save_resolution(paths, resolution, action, affected_ids=None):
    before = _read(paths["value_resolution"], value_resolver.empty_value_resolution())
    _write(paths["value_resolution"], resolution)
    productization.record_change_if_fingerprint_changed(
        paths["root"], action=action, target=paths["value_resolution"].name,
        previous_fingerprint=value_resolver.fingerprint(before), new_fingerprint=value_resolver.fingerprint(resolution),
        affected_ids=affected_ids or [],
    )


def _resolve_from_packs(paths, project):
    building, vision = _read(paths["building"], {}), _read(paths["vision"], {})
    run = _read(paths["run"], {})
    proposal = room_proposal(run, paths["root"])
    # Older projects stored the placeholder as a room list.  Retain that
    # compatibility rather than assuming every existing project has the new
    # proposal envelope.
    if isinstance(proposal, list):
        proposal = {"rooms": proposal}
    if not isinstance(proposal, dict):
        proposal = {"rooms": []}
    room_use = _resolve_room_uses(paths, persist=True)
    ceiling_artifact = _resolve_ceiling_volumes(paths, persist=True)
    internal_gains_artifact = _resolve_internal_gains(paths, persist=True)
    airflow_artifact = _resolve_airflow(paths, persist=True)
    geometry = _preliminary_geometry(paths)
    rows = ai_preliminary._apply_room_use_resolution(
        ai_preliminary._space_rows(building, vision, proposal.get("rooms", []), geometry), room_use
    )
    effective_proposal = ai_preliminary._proposal_with_room_use(proposal, rows)
    artifact, _values = value_resolver.build_value_resolution(
        ai_preliminary.load_pack(), building, effective_proposal,
        validate_cache(_read(paths["research_cache"], empty_research_cache())), _resolution(paths),
        source_fingerprints=_sources(paths), site_location=_read(paths["site_location"], {}),
        site_design_weather=_read(paths["site_design_weather"], {}),
        ceiling_volume_resolution=ceiling_artifact,
        internal_gains_resolution=internal_gains_artifact,
        airflow_resolution=airflow_artifact,
    )
    _save_resolution(paths, artifact, "value_resolution_resolved")
    return artifact


def _ledger_has_included_external_surface(geometry, room_id, room_label, level_name, physical_type):
    ledger = (geometry or {}).get("thermal_surface_ledger", {})
    for surface in ledger.get("surfaces", []) if isinstance(ledger, dict) else []:
        if not isinstance(surface, dict):
            continue
        physical = str(surface.get("physical_type", surface.get("kind", ""))).casefold()
        boundary = str(surface.get("boundary_condition", "")).casefold()
        role = str(surface.get("thermal_role", "")).casefold()
        external = (physical in {"wall", "roof", "ceiling", "opaque_wall"}
                    and (surface.get("external_exposure") == "external" or boundary == "outside"
                         or role in {"external", "outside", "outdoors"}))
        if not external or surface.get("thermal_eligible") is False or surface.get("status") in {"blocked", "excluded", "stale"}:
            continue
        surface_type = "wall" if physical in {"wall", "opaque_wall"} else physical
        requested_type = "wall" if physical_type in {"wall", "opaque_wall"} else physical_type
        if surface_type != requested_type:
            continue
        owner_id = str(surface.get("owner_room_id", ""))
        owner_matches = owner_id == str(room_id)
        label_matches = (str(surface.get("owner_room_label", "")).casefold() == str(room_label).casefold()
                         and (not surface.get("level_name") or str(surface.get("level_name")).casefold() == str(level_name).casefold()))
        if owner_matches or label_matches:
            return True
    return False


def _prepare_preliminary_proposal(paths, raw_proposal, room_use, geometry):
    """Join controlled room-use decisions and skill geometry proposals before validation.

    The local room detector intentionally returns identity/evidence first.  The
    room-use resolver owns profile/scope selection, while the geometry skill
    owns boundary proposals.  Previously the preliminary assembler validated
    the raw identity-only rows before either resolver's data could be joined,
    so it failed on missing profile/area even when those records existed in
    their authoritative artifacts.
    """
    from backend.calculation_extraction_service import _room_geometry_skill_proposals
    from backend import reviewer_room_geometry_service
    from backend import need_answers_service

    if isinstance(raw_proposal, list):
        proposal = {"rooms": deepcopy(raw_proposal)}
    elif isinstance(raw_proposal, dict):
        proposal = deepcopy(raw_proposal)
    else:
        proposal = {"rooms": []}
    proposal.setdefault("rooms", [])
    proposal.setdefault("openings", [])
    # Envelope assessments are always rebuilt from the current reviewer trace
    # registry; never accept provider-supplied trace provenance or exclusions.
    proposal.pop("envelope_assessments", None)
    proposal["surfaces"] = [row for row in proposal.get("surfaces", []) if isinstance(row, dict)]
    use_by_id = {
        row.get("room_id"): row for row in (room_use or {}).get("records", [])
        if isinstance(row, dict) and row.get("room_id")
    }
    geometry_by_id = {}
    for row in _room_geometry_skill_proposals(paths["root"]):
        if isinstance(row, dict) and row.get("room_id"):
            geometry_by_id[row["room_id"]] = row
    trace_review_issue = None
    try:
        trace_registry_path = paths["root"] / "reviewer_room_geometry.json"
        trace_registry = {}
        if trace_registry_path.exists():
            # The shared reader tolerates malformed JSON by returning an empty
            # default. Validate strictly here so that corruption is visible to
            # the reviewer instead of looking like simply absent evidence.
            trace_registry = json.loads(trace_registry_path.read_text(encoding="utf-8"))
        # A numeric plan-up bearing explicitly printed with a certificate is a
        # declaration for this calculation. A reviewer declaration still wins.
        from ai import certificate_constructions
        for certificate in certificate_constructions.read_job(paths["root"]):
            if "north" not in certificate:
                continue
            page_north = trace_registry.setdefault("page_north", {})
            plan_pages = {str(row.get("page")) for row in trace_registry.get("records", [])
                          if isinstance(row, dict) and isinstance(row.get("page"), int)}
            for page in plan_pages:
                page_north.setdefault(page, {"page": int(page), "declaration_source": "certificate"})
            for page, declaration in page_north.items():
                if isinstance(declaration, dict) and declaration.get("declaration_source", "reviewer") == "reviewer":
                    continue
                if isinstance(declaration, dict):
                    declaration.update(plan_up_azimuth_deg=certificate["north"]["plan_up_azimuth_deg"],
                                       source=f"{certificate['certificate']} certificate p{certificate['page']}: {certificate['north']['excerpt']}",
                                       declaration_source="certificate")
        traced_areas = reviewer_room_geometry_service.current_traced_areas(paths["root"])
    except (OSError, ValueError, TypeError, KeyError):
        traced_areas = {}
        trace_registry = {}
        trace_review_issue = {
            "component": "room area",
            "reason": "Reviewer trace artifact could not be read; trace-derived areas were ignored.",
            "remediation": "Repair reviewer_room_geometry.json, then resolve room areas from current calibrated traces.",
        }
    # What stands outside each outside wall (P3_surroundings, 2026-10-26); full sun where nothing was read.
    from backend import autonomous_tasks_service
    try:
        surroundings = autonomous_tasks_service.surroundings_by_edge(paths["root"])
        surroundings_read = any((Path(paths["root"]) / "ai_tasks" / "P3_surroundings").glob("*/current.json"))
    except (OSError, ValueError, TypeError):
        surroundings, surroundings_read = {}, False
    surroundings_note_said = False
    try:
        ceiling_values = ceiling_volume_resolution.values_by_room(
            _read(paths["root"] / "ceiling_volume_resolution.json", {})
        )
    except (OSError, TypeError, ValueError):
        ceiling_values = {}
    envelope_assessments = []
    # Phase 1 must give every traced room its surfaces every time (user spec 2026-10-16): what the AI could not settle
    # is filled with a labelled fallback, never dropped. Read once for all rooms.
    phase1_ai_input = _read(paths["root"] / "ai_input.json", {})
    phase1_site = _read(paths["root"] / "site_location_ai_determination.json", {})
    floor_basis = _floor_basis(phase1_ai_input)
    default_height_mm = float(ai_preliminary.load_pack()["preliminary_defaults"]["ceiling_height_mm"])
    partition = ai_preliminary.load_pack()["preliminary_envelope"]["opaque_constructions"]["partition"]
    try:
        trace_records = reviewer_room_geometry_service.current_records(
            reviewer_room_geometry_service._paths({"review_dir": str(paths["root"])}))
    except (OSError, ValueError, TypeError, KeyError):
        trace_records = []
    outlines_by_page = _outlines_by_page(trace_records)
    # In a house: walls to spaces that aren't cooled, unclassified outside walls, and what lies under each floor
    # (user decisions 2026-10-30; ai/house_envelope.py). None for a shop, which keeps every rule below as it was.
    house = _house_context(paths, room_use, trace_records)
    for room in proposal["rooms"]:
        if not isinstance(room, dict):
            continue
        # These provenance fields are reserved for this service's fresh
        # reviewer-registry match. Never accept them from a provider proposal.
        for field in ("area_origin", "area_verification_status", "reviewer_trace_id",
                      "geometry_proof_id", "reviewer_traced_area"):
            room.pop(field, None)
        room_id = room.get("room_id")
        use = use_by_id.get(room_id)
        if not use:
            identity = room_use_resolution.room_identity(room.get("label", ""), room.get("level_name", ""))
            use = use_by_id.get(identity)
        if use:
            room["preliminary_profile_id"] = use.get("preliminary_profile_id") or "generic_conditioned_room"
            room["space_scope"] = use.get("space_scope", "unresolved_scope")
            room["room_use_category"] = use.get("taxonomy_id", "")
            room["room_use_status"] = use.get("status", "needs_review")
            room["evidence"] = ai_preliminary._combined_evidence(room, use)
        else:
            # Keep an explicit low-confidence controlled profile so excluded
            # or unresolved rooms can remain visible without being mistaken
            # for an evidence-backed room-use decision.
            room.setdefault("preliminary_profile_id", "generic_conditioned_room")
        room_use_id = str((use or {}).get("room_id") or room_id or
                          room_use_resolution.room_identity(room.get("label", ""), room.get("level_name", "")))
        traced_area = traced_areas.get(room_use_id)
        if (traced_area and not traced_area.get("conflict")
                and isinstance(traced_area.get("area_m2"), (int, float))
                and traced_area["area_m2"] >= room_outline.minimum_room_area(room.get("label"))):
            room["reviewer_traced_area"] = deepcopy(traced_area)
            existing_area = ai_preliminary._number(room.get("area_m2"))
            existing_origin = str(room.get("area_origin", ""))
            trace_area_is_printed = traced_area.get("area_source") in {"printed_on_drawing", "printed (read from image)"}
            trace_area_is_edited = traced_area.get("area_source") == "edited"
            if (trace_area_is_printed or trace_area_is_edited or existing_area is None or existing_area <= 0
                    or existing_origin in {"", "ai_geometry", "ai_assumption"}):
                page = traced_area.get("page")
                trace_id = str(traced_area.get("trace_id", ""))
                proof_id = str(traced_area.get("proof_id", ""))
                room["area_m2"] = traced_area["area_m2"]
                ai_determined = (traced_area.get("declaration_source") in {"ai_determined", "ai_fallback"}
                                 and not trace_area_is_printed and not trace_area_is_edited)
                room["area_origin"] = ("edited" if trace_area_is_edited else
                                       str(traced_area.get("area_source") or "printed (read from image)")
                                       if traced_area.get("area_only") else
                                       "pdf_evidence" if trace_area_is_printed else
                                       "ai_determined" if ai_determined else "reviewer_traced")
                room["area_verification_status"] = "provisional"
                room["reviewer_trace_id"] = trace_id if not traced_area.get("area_only") else ""
                room["geometry_proof_id"] = proof_id if not traced_area.get("area_only") else ""
                room["reviewer_traced_area"] = deepcopy(traced_area)
                trace_citation = {"page": page,
                                  "reference": ("Room area entered by a person" if trace_area_is_edited else
                                                f"Room area ({traced_area.get('area_source') or 'printed (read from image)'})"
                                                if traced_area.get("area_only") else f"Room trace {trace_id}"),
                                  "excerpt": (f"Room area typed in by {traced_area.get('edited_by') or 'an operator'}: {traced_area.get('area_m2')} m²."
                                              if trace_area_is_edited else
                                              f"Room area, {traced_area.get('area_source') or 'printed (read from image)'}: "
                                              f"{traced_area.get('printed_text') or room.get('label', '')}."
                                              if traced_area.get("area_only") else
                                              f"AI-determined room outline; {traced_area.get('ai_quality_label') or 'below accuracy bar'}; "
                                              f"calibration status {traced_area.get('calibration_status')}." if ai_determined else
                                              f"Reviewer-traced room boundary; calibration status {traced_area.get('calibration_status')}."),
                                  **({} if traced_area.get("area_only") else {"reviewer_trace_id": trace_id, "geometry_proof_id": proof_id})}
                room["evidence"] = ai_preliminary._combined_evidence(room, {"evidence": [trace_citation]})
            if str(room.get("space_scope", "")).startswith("comfort_hvac"):
                trace_parts = [] if traced_area.get("area_only") else (traced_area.get("supporting_traces") or [traced_area])
                assessment = {"owner_room_label": room.get("label", ""),
                              "owner_level_name": room.get("level_name", ""),
                              "trace_id": traced_area.get("trace_id", ""),
                              "page": traced_area.get("page"), "reviewer": traced_area.get("envelope_reviewer", ""),
                              "not_assessed": [], "excluded": []}
                ceiling_identity = ceiling_volume_resolution.room_identity(
                    room.get("label", ""), room.get("level_name", "")
                )
                ceiling = ceiling_values.get(room_use_id) or ceiling_values.get(ceiling_identity, {})
                height_mm = ai_preliminary._number(ceiling.get("ceiling_height_mm"))
                height_note = ""
                if height_mm is None:
                    height_mm = default_height_mm
                    height_note = (f"No ceiling height was found for {room.get('label', 'this room')}; its walls use the "
                                   f"{height_mm / 1000:g} m preliminary default height.")
                skip_roof = _ledger_has_included_external_surface(
                    geometry, room_use_id, room.get("label", ""), room.get("level_name", ""), "roof",
                )
                skip_walls = _ledger_has_included_external_surface(
                    geometry, room_use_id, room.get("label", ""), room.get("level_name", ""), "wall",
                )
                fully_internal_parts = []
                if traced_area.get("area_only"):
                    # An area with no outline (printed area, printed dimensions, an AI estimate, the tenancy
                    # remainder): the floor and the ceiling or roof follow from the area; only the walls need an outline.
                    assessment["not_assessed"].append(
                        {"component_id": "area_only_walls", "component": "Walls — not assessed",
                         "reason": "The room's area was found without an outline, so its walls could not be measured.",
                         "page": traced_area.get("page")})
                    area_only_area = ai_preliminary._number(traced_area.get("area_m2"))
                    if area_only_area:
                        part = {"trace_id": f"area-only-{room_use_id}", "page": traced_area.get("page")}
                        citation = {"page": traced_area.get("page"), "reference": f"Room area ({traced_area.get('area_source', '')})",
                                    "excerpt": str(traced_area.get("printed_text") or room.get("label", ""))}
                        area_note = (f"{room.get('label', 'This room')}'s area ({area_only_area:g} m²) is "
                                     f"{traced_area.get('area_source', 'from the drawings')}: no outline was available.")
                        house_level_roof = _house_level_roof(house, room, area_only=True) if house is not None else None
                        if house_level_roof and not skip_roof:
                            # A house: what is over the room follows from its level (no tenancy roof question).
                            tops = _house_roof_surfaces(room, part, area_only_area, house_level_roof, citation, "")
                            for surface in tops:
                                roof_notes = surface.pop("phase1_assumptions", None) or [
                                    {"component": "roof", "reason": surface.pop("phase1_assumption", "")}]
                                surface.pop("phase1_assumption", None)
                                surface["phase1_assumptions"] = [{"component": "room area", "reason": area_note}, *roof_notes]
                            proposal["surfaces"].extend(tops)
                        roof, roof_note = ((None, "") if house_level_roof else
                                           _roof_assumption(paths, phase1_ai_input, phase1_site, room))
                        top = {"surface_key": f"reviewer-trace:{part['trace_id']}:" + ("roof" if roof == "exposed" else "ceiling"),
                               "label": f"{room.get('label', 'Room')} " + ("roof" if roof == "exposed" else "ceiling (floor above)"),
                               "owner_room_label": room.get("label", ""), "owner_level_name": room.get("level_name", ""),
                               "physical_type": "roof" if roof == "exposed" else "ceiling",
                               "thermal_role": "external" if roof == "exposed" else "conditioned_adjacent",
                               "external_exposure": "external" if roof == "exposed" else "",
                               "boundary_condition": "outside" if roof == "exposed" else "floor_above",
                               "orientation": "horizontal" if roof == "exposed" else "", "gross_area_m2": area_only_area,
                               "boundary_source": "" if roof == "exposed" else "A floor or other conditioned space above, at the room's temperature: no heat flows.",
                               "opening_coverage": "not_applicable", "confidence": 0.5, "page": part["page"],
                               "evidence": [citation], "verification_status": "provisional",
                               "rationale": "Roof or ceiling over the room's area (no outline).",
                               "phase1_assumptions": [{"component": "room area", "reason": area_note},
                                                      *([{"component": "roof", "reason": roof_note}] if roof_note else [])]}
                        if not house_level_roof:
                            proposal["surfaces"].append(top)
                        if house is not None and house["floors"]:
                            proposal["surfaces"].extend(_house_floor_surfaces(room, part, area_only_area,
                                _house_area_only_floor(house, room), citation, ""))
                        else:
                            proposal["surfaces"].append(_floor_surface(room, part, area_only_area, floor_basis, citation, ""))
                scale_note = next((str((part.get("calibration") or {}).get("label") or
                                       "Scaled from the sheet's printed scale; no printed dimension could be read to check it.")
                                   for part in trace_parts
                                   if (part.get("calibration") or {}).get("status") in {"declared_scale_only", "scale_bar",
                                                                                         "standard_objects", "assumed_scale"}), "")
                for part in trace_parts:
                    floor_level_m, floor_note = _floor_level_m(room.get("level_name", ""))
                    part_component_suffix = f"_{part.get('trace_id')}" if len(trace_parts) > 1 else ""
                    declaration_reviewer = str(part.get("envelope_reviewer", ""))
                    citation = {"page": part.get("page"), "reference": f"Room trace {part.get('trace_id', '')}",
                                "excerpt": "Reviewer-declared room boundary for preliminary envelope assessment.",
                                "reviewer_trace_id": part.get("trace_id", ""), "reviewer": declaration_reviewer}
                    room["evidence"] = ai_preliminary._combined_evidence(room, {"evidence": [citation]})
                    edges = part.get("edges", [])
                    edge_evidence = {int(row["index"]): row for row in part.get("boundary_evidence", [])
                                     if isinstance(row, dict) and type(row.get("index")) is int}
                    roof = part.get("roof", "unknown")
                    roof_note = ""
                    house_level_roof = (_house_level_roof(house, room) if house is not None and roof == "unknown"
                                        and part.get("roof_source") != "reviewer" else None)
                    if roof == "unknown" and not house_level_roof:
                        roof, roof_note = _roof_assumption(paths, phase1_ai_input, phase1_site, room)
                    area = ai_preliminary._number(part.get("area_m2"))
                    calibration = part.get("calibration", {})
                    mm_per_px = ai_preliminary._number(calibration.get("mm_per_px"))
                    points = part.get("points_image_px", [])
                    north = (trace_registry.get("page_north", {}) or {}).get(str(part.get("page")), {})
                    plan_up_bearing = north.get("plan_up_azimuth_deg")
                    north_basis = north.get("north_basis") if isinstance(north.get("north_basis"), dict) else {}
                    # Said once per room part, on its first outside wall: how the arrow was read (2026-10-26).
                    north_note = north_basis.get("reason", "") if north_basis.get("label") in {"unlabelled", "magnetic", "grid"} else ""
                    part_unknown_edges = []
                    house_roof = ((house or {}).get("roofs", {}).get(part.get("trace_id"))
                                  if part.get("roof_source") != "reviewer" else None) or house_level_roof
                    if house_roof and house_roof.get("unmatched"):
                        house_roof = _house_level_roof(house, room, why=house_roof["unmatched"])
                    if house_roof and area and not skip_roof:
                        # A house: what is over the room, from the level plans (no AI roof question in a house).
                        proposal["surfaces"].extend(_house_roof_surfaces(room, part, area, house_roof, citation, declaration_reviewer))
                        roof = "exposed" if any(row["below"] in {"open", "outdoor"} for row in house_roof["parts"]) else "not_exposed"
                    elif roof == "exposed":
                        if area and not skip_roof:
                            proposal["surfaces"].append({
                                "surface_key": f"reviewer-trace:{part['trace_id']}:roof",
                                "label": f"{room.get('label', 'Room')} traced footprint roof",
                                "owner_room_label": room.get("label", ""), "owner_level_name": room.get("level_name", ""),
                                "physical_type": "roof", "thermal_role": "external", "external_exposure": "external",
                                "orientation": "horizontal", "gross_area_m2": area,
                                "opening_coverage": "not_applicable", "confidence": 0.65,
                                "page": part.get("page"), "evidence": [citation],
                                "reviewer_trace_id": part.get("trace_id", ""), "reviewer": declaration_reviewer,
                                "verification_status": "provisional",
                                "rationale": "Reviewer-declared exposed roof over the calibrated room trace; assumes a flat roof over the traced footprint.",
                                "assumptions": ["flat_roof_over_traced_footprint"],
                                **({"phase1_assumption": roof_note} if roof_note else {}),
                            })
                    elif roof == "not_exposed" and area:
                        # A floor or other conditioned space above: itemised at the room's temperature (0 kW).
                        proposal["surfaces"].append({
                            "surface_key": f"reviewer-trace:{part['trace_id']}:ceiling",
                            "label": f"{room.get('label', 'Room')} ceiling (floor above)",
                            "owner_room_label": room.get("label", ""), "owner_level_name": room.get("level_name", ""),
                            "physical_type": "ceiling", "thermal_role": "conditioned_adjacent", "external_exposure": "",
                            "boundary_condition": "floor_above", "orientation": "", "gross_area_m2": area,
                            "boundary_source": "A floor or other conditioned space above, at the room's temperature: no heat flows.",
                            "opening_coverage": "not_applicable", "confidence": 0.65, "page": part.get("page"),
                            "evidence": [citation], "reviewer_trace_id": part.get("trace_id", ""), "reviewer": declaration_reviewer,
                            "verification_status": "provisional", "rationale": "Ceiling under a floor or other space above.",
                            **({"phase1_assumption": roof_note} if roof_note else {}),
                        })
                    if area:
                        house_floor = (house or {}).get("floors", {}).get(part.get("trace_id"))
                        floors = (_house_floor_surfaces(room, part, area, house_floor, citation, declaration_reviewer)
                                  if house_floor else [_floor_surface(room, part, area, floor_basis, citation, declaration_reviewer)])
                        if scale_note:
                            floors[0]["phase1_assumptions"] = [{"component": "room area",
                                                                "reason": f"{room.get('label', 'This room')}: {scale_note}"}]
                            scale_note = ""
                        proposal["surfaces"].extend(floors)
                    # Walls the AI couldn't classify: one along another traced room faces that room; the rest are
                    # taken as a neighbouring tenancy (the usual case for a shop), both at the same temperature.
                    unknown = [edge.get("index") for edge in edges if edge.get("boundary", "unknown") == "unknown"]
                    along_rooms = _edges_along_other_rooms(part, unknown, outlines_by_page, mm_per_px)
                    unknown_note = ""
                    if unknown:
                        numbers = ", ".join(str(index + 1) for index in unknown)
                        unknown_note = (f"What {'wall' if len(unknown) == 1 else 'walls'} {numbers} of "
                                        f"{room.get('label', 'this room')} {'faces' if len(unknown) == 1 else 'face'} wasn't found "
                                        "on the drawings: a wall along another traced room is counted as a wall to that room, "
                                        "the others as walls to a neighbouring tenancy, all at the room's temperature.")
                    part_boundaries = []
                    house_neighbours = (_edge_neighbours(part, [edge.get("index") for edge in edges], outlines_by_page, mm_per_px)
                                        if house is not None else {})
                    edge_sources = {str(key): value for key, value in (part.get("edge_sources") or {}).items()}
                    for edge in edges:
                        index, boundary = edge.get("index"), edge.get("boundary", "unknown")
                        wall_note = ""
                        if house is not None:
                            from ai import house_envelope
                            neighbour = house["rooms"].get(str(house_neighbours.get(index)), {"label": "", "category": "", "scope": ""}) \
                                if index in house_neighbours else None
                            source = edge_sources.get(str(index)) or (part.get("declaration_source") if boundary != "unknown" else "")
                            if boundary == "unknown":
                                part_unknown_edges.append(index)
                            boundary, wall_note = house_envelope.wall_boundary(boundary, source, neighbour)
                        if boundary == "unknown":
                            part_unknown_edges.append(index)
                            boundary = "internal" if index in along_rooms else "adjacent_tenancy"
                            wall_note, unknown_note = unknown_note, ""      # said once per room
                        inside = surroundings.get((str(part.get("trace_id")), index)) or {}
                        if boundary == "external" and inside.get("inside"):
                            # The site plan shows more of the same building outside this "outside" wall (Butcher
                            # Buffet, 2026-10-26: the shopping centre west of the shop): it is a wall to the mall,
                            # at the room's temperature, and any glass on it faces the mall (no sun or conduction).
                            boundary = "mall"
                            wall_note = " ".join(filter(None, [wall_note, (
                                f"The site plan shows more of the same building outside the wall numbered "
                                f"{inside.get('wall_number') or index + 1} on the outside-walls check ({inside.get('evidence', '')}): "
                                "counted as a wall to the mall at the room's temperature, not an outside wall.")]))
                        part_boundaries.append(boundary)
                        if boundary in {"adjacent_tenancy", "internal", "mall"}:
                            boundary_label = str(edge_evidence.get(index, {}).get("label") or declaration_reviewer)
                            if mm_per_px and isinstance(points, list) and index < len(points) - 1:
                                length_m = math.dist(points[index], points[index + 1]) * mm_per_px / 1000.0
                                faces = {"mall": "the mall", "adjacent_tenancy": "a neighbouring tenancy",
                                         "internal": "another room"}[boundary]
                                proposal["surfaces"].append({
                                    "surface_key": f"reviewer-trace:{part['trace_id']}:adjacent-wall:{index}",
                                    "label": f"{room.get('label', 'Room')} wall {index + 1} to {faces}",
                                    "owner_room_label": room.get("label", ""), "owner_level_name": room.get("level_name", ""),
                                    "physical_type": "wall", "thermal_role": "conditioned_adjacent", "external_exposure": "",
                                    "boundary_condition": boundary, "orientation": "",
                                    "gross_area_m2": length_m * height_mm / 1000.0, "opening_coverage": "not_applicable",
                                    # A wall between two rooms is a partition, not a demising or outside wall.
                                    **({"construction_id": partition["construction_id"],
                                        "u_value_w_m2k": partition["u_value_w_m2k"]} if boundary == "internal" else {}),
                                    "boundary_source": f"Faces {faces}, air-conditioned to the same temperature: no heat flows "
                                                       "(Phase 1 rule, 2026-10-15).",
                                    "confidence": 0.65, "page": part.get("page"), "evidence": [citation],
                                    "reviewer_trace_id": part.get("trace_id", ""), "edge_index": index,
                                    "reviewer": boundary_label,
                                    "verification_status": "provisional", "rationale": f"Wall to {faces}.",
                                    **({"phase1_assumption": " ".join(filter(None, [wall_note, height_note]))}
                                       if wall_note or height_note else {}),
                                })
                                height_note = ""      # said once per room
                            if boundary == "mall" and any(row.get("edge_index") == index for row in part.get("openings", [])):
                                assessment["excluded"].append({
                                    "component_id": f"mall_shopfront_glazing_{index}{part_component_suffix}",
                                    "component": "glazing and façade solar",
                                    "reason": "Shopfront glazing faces an enclosed mall — no sun or conduction in this method",
                                    "page": part.get("page"), "reviewer": boundary_label,
                                    "boundary_source": edge_evidence.get(index, {}).get("source", "")})
                            continue
                        if boundary not in {"external", "unconditioned"}:
                            continue
                        wall_id = "external_wall_edge" if boundary == "external" else "unconditioned_wall_edge"
                        wall_name = "External wall" if boundary == "external" else "Wall to an unconditioned space"
                        if not mm_per_px or not isinstance(points, list) or index >= len(points) - 1:
                            assessment["not_assessed"].append({"component_id": f"{wall_id}_{index}{part_component_suffix}",
                                "component": f"{wall_name} area — not assessed",
                                "reason": "Calibrated trace edge length is unavailable; wall area cannot be derived.", "page": part.get("page")})
                            continue
                        length_m = math.dist(points[index], points[index + 1]) * mm_per_px / 1000.0
                        wall_area = length_m * height_mm / 1000.0
                        if wall_area <= 0 or not math.isfinite(wall_area):
                            assessment["not_assessed"].append({"component_id": f"{wall_id}_{index}{part_component_suffix}",
                                "component": f"{wall_name} area — not assessed",
                                "reason": "Calibrated trace edge produced no positive wall area.", "page": part.get("page")})
                            continue
                        if skip_walls:
                            continue
                        if boundary == "unconditioned":
                            # Conducted against the operators' answered temperature of the space beyond; without an
                            # answer, the method's cited buffer-space rule (outdoor temperature minus 3 K) is used and
                            # listed as an assumption, so the wall is counted rather than left out.
                            temperature, answer = need_answers_service.unconditioned_temperature(paths["root"], room.get("label", ""))
                            if temperature is None:
                                proposal["surfaces"].append({
                                    "surface_key": f"reviewer-trace:{part['trace_id']}:unconditioned-wall:{index}",
                                    "label": f"{room.get('label', 'Room')} wall {index + 1} to an unconditioned space",
                                    "owner_room_label": room.get("label", ""), "owner_level_name": room.get("level_name", ""),
                                    "physical_type": "wall", "thermal_role": "fixed_adjacent", "external_exposure": "",
                                    "boundary_condition": "unconditioned_space", "orientation": "", "gross_area_m2": wall_area,
                                    "opening_coverage": "not_applicable", "confidence": 0.5, "page": part.get("page"),
                                    "evidence": [citation], "reviewer_trace_id": part.get("trace_id", ""),
                                    "edge_index": index, "reviewer": declaration_reviewer, "verification_status": "provisional",
                                    "rationale": "Wall to an unconditioned space; no temperature given, so the standard buffer-space estimate is used.",
                                    **({"phase1_assumption": " ".join(filter(None, [wall_note, height_note]))}
                                       if wall_note or height_note else {}),
                                })
                                height_note = ""
                                continue
                            proposal["surfaces"].append({
                                "surface_key": f"reviewer-trace:{part['trace_id']}:unconditioned-wall:{index}",
                                "label": f"{room.get('label', 'Room')} wall {index + 1} to an unconditioned space",
                                "owner_room_label": room.get("label", ""), "owner_level_name": room.get("level_name", ""),
                                "physical_type": "wall", "thermal_role": "fixed_adjacent", "external_exposure": "",
                                "boundary_condition": "unconditioned_space", "boundary_temperature_c": temperature,
                                "boundary_source": (f"Answered by the operators ({answer.get('source') or 'source not given'})"
                                                    + (f": {answer['space']}" if answer.get("space") else "")),
                                "orientation": "", "gross_area_m2": wall_area, "opening_coverage": "not_applicable", "confidence": 0.65,
                                "page": part.get("page"), "evidence": [citation],
                                "reviewer_trace_id": part.get("trace_id", ""), "edge_index": index,
                                "reviewer": declaration_reviewer, "verification_status": "provisional",
                                "rationale": f"Reviewer-declared wall to an unconditioned space at {temperature:g} °C (operators' answer); conduction only, no sun.",
                                "assumptions": ["answered_unconditioned_space_temperature"],
                                **({"phase1_assumption": wall_note} if wall_note else {}),
                            })
                            continue
                        surface_key = f"reviewer-trace:{part['trace_id']}:wall:{index}"
                        orientation, azimuth = "", None
                        if plan_up_bearing is not None:
                            orientation, azimuth = reviewer_room_geometry.oriented_edge_cardinal(points, index, plan_up_bearing)
                        # The building opposite this wall, read from the site or context sheet (2026-10-26).
                        opposite = surroundings.get((str(part.get("trace_id")), index)) if orientation else None
                        wall_obstruction = ({"inside": True, "evidence": opposite.get("evidence", ""),
                                             "wall_number": opposite.get("wall_number")}
                                            if opposite and opposite.get("inside") else
                                            {"distance_m": opposite["distance_m"], "height_m": opposite["height_m"],
                                             "base_m": floor_level_m, "coverage": 1.0 if opposite.get("full_length", True) else 0.5,
                                             "wall_height_m": height_mm / 1000.0, "height_basis": opposite.get("height_basis", ""),
                                             "wall_number": opposite.get("wall_number"), "evidence": opposite.get("evidence", "")}
                                            if opposite else None)
                        surroundings_note = ""
                        if orientation and not surroundings_read and not surroundings_note_said:
                            surroundings_note = ("What stands outside the building wasn't read from the drawings (no site or "
                                                 "context sheet, or not checked yet), so its outside walls and glass get "
                                                 "full sun (errs on the side of more load).")
                            surroundings_note_said = True
                        elif wall_obstruction and wall_obstruction.get("inside"):
                            surroundings_note = ("The site plan shows more of the same building outside this wall "
                                                 f"({wall_obstruction['evidence']}), so no sun is counted on it or its glass; "
                                                 "check whether it is really an outside wall.")
                        elif wall_obstruction:
                            surroundings_note = (f"A building {wall_obstruction['height_m']:g} m tall ({wall_obstruction['height_basis']}) "
                                                 f"stands {wall_obstruction['distance_m']:g} m from this wall"
                                                 + ("" if opposite.get("full_length", True) else ", along part of it (half the wall counted as shaded)")
                                                 + ": it blocks the direct sun when the sun is lower than its top."
                                                 + (f" {floor_note}" if floor_note else ""))
                        wall_openings = [row for row in part.get("openings", []) if row.get("edge_index") == index]
                        # A verandah or canopy running along the wall (read with its glazing) shades the wall as well.
                        wall_shade = next((dict(row["shade"], wall_height_m=height_mm / 1000.0) for row in wall_openings
                                           if isinstance(row.get("shade"), dict) and row["shade"].get("full_width")), None)
                        proposal["surfaces"].append({
                            "surface_key": surface_key,
                            "label": f"{room.get('label', 'Room')} traced external wall edge {index + 1}",
                            "owner_room_label": room.get("label", ""), "owner_level_name": room.get("level_name", ""),
                            "physical_type": "wall", "thermal_role": "external", "external_exposure": "external",
                            "orientation": orientation, "gross_area_m2": wall_area,
                            **({"azimuth_deg": round(float(azimuth), 1)} if orientation and azimuth is not None else {}),
                            **({"shade": wall_shade} if wall_shade else {}),
                            "opening_coverage": "reviewer_entered" if wall_openings else "not_applicable", "confidence": 0.65,
                            "page": part.get("page"), "evidence": [citation],
                            "reviewer_trace_id": part.get("trace_id", ""), "edge_index": index,
                            "reviewer": declaration_reviewer,
                            "verification_status": "provisional",
                            "rationale": ("Reviewer-declared external boundary edge; outward orientation derived from the calibrated polygon winding and page north."
                                          if orientation else "Reviewer-declared external boundary edge; no north reference is available, so its sun is averaged over the four directions it could face."),
                            "assumptions": ([] if orientation else ["unknown_orientation_sun_averaged_four_directions"]),
                            **({"obstruction": wall_obstruction} if wall_obstruction else {}),
                            **({"phase1_assumptions": [row for row in (
                                {"component": "wall", "reason": wall_note} if wall_note else None,
                                {"component": "north", "reason": north_note} if orientation and north_note else None,
                                {"component": "surroundings", "reason": surroundings_note} if surroundings_note else None) if row]}
                               if (orientation and north_note) or surroundings_note or wall_note else {}),
                        })
                        if orientation:
                            north_note = ""
                        for opening in wall_openings:
                            height = opening["head_height_m"] - opening["sill_height_m"]
                            # A house window read from the window schedule and its tag on the plan (no AI) says so.
                            from_text = opening.get("declaration_source") == "drawing_text"
                            proposal.setdefault("openings", []).append({
                                "opening_key": opening["opening_id"],
                                "label": (f"{room.get('label', 'Room')} window {opening.get('mark', '')}".rstrip() if from_text
                                          else f"{room.get('label', 'Room')} shopfront opening"),
                                "owner_room_label": room.get("label", ""), "owner_level_name": room.get("level_name", ""),
                                "host_surface_key": surface_key, "reviewer_trace_id": part.get("trace_id", ""),
                                "edge_index": index, "width_m": opening["width_m"], "height_m": height,
                                "offset_m": opening.get("offset_m", max(0.0, (length_m - opening["width_m"]) / 2)),
                                "position_basis": opening.get("position_basis", "assumed_centred"),
                                "quantity": 1, "opening_area_m2": opening["width_m"] * height,
                                "opening_value_origin": ("read_from_schedule" if from_text else
                                                         "ai_estimate" if opening.get("declaration_source") in {"ai_determined", "ai_fallback"} else "edited_by_user"),
                                "external_exposure": "external", "orientation": orientation,
                                **({"azimuth_deg": round(float(azimuth), 1)} if orientation and azimuth is not None else {}),
                                **({"shade": dict(opening["shade"])} if isinstance(opening.get("shade"), dict) else {}),
                                **({"internal_shade": dict(opening["internal_shade"])}
                                   if isinstance(opening.get("internal_shade"), dict) else {}),
                                **({"frame_group": opening["frame_group"]} if opening.get("frame_group") else {}),
                                **({"obstruction": ({**wall_obstruction} if wall_obstruction.get("inside") else
                                                    {**wall_obstruction, "base_m": floor_level_m + opening["sill_height_m"]})}
                                   if wall_obstruction else {}),
                                "shading_category": opening["shading_category"], "glazing_choice": opening["glazing_choice"],
                                "preliminary_profile_id": opening["glazing_choice"], "page": opening["elevation_page"],
                                "evidence": [{"page": opening["elevation_page"],
                                    "reference": "Window schedule and window tag on the plan (drawing text)" if from_text
                                                 else "Reviewer-cited shopfront elevation",
                                    "excerpt": (" ".join(opening.get("evidence", [])) if from_text else "")
                                               or f"Opening width {opening['width_m']} m; sill {opening['sill_height_m']} m; head {opening['head_height_m']} m.",
                                    "reviewer": declaration_reviewer, "reviewer_trace_id": part.get("trace_id", "")}],
                                "confidence": 0.65, "verification_status": "provisional",
                                "rationale": ("Window size from the window schedule, placed on this wall by its tag on the plan; "
                                              "glazing U-value and SHGC are preliminary assumption-pack values." if from_text else
                                              "Reviewer-entered opening geometry; glazing U-value and SHGC are preliminary assumption-pack values."),
                                "assumptions": (["preliminary_glazing_profile", "window_schedule_and_plan_tag", *opening.get("assumptions", [])]
                                                if from_text else ["preliminary_glazing_profile", "reviewer_cited_elevation_geometry"]),
                            })
                    if part_unknown_edges:
                        pass  # each such wall is itemised as an assumed neighbouring tenancy, with its own note
                    fully_internal_parts.append(bool(edges) and roof == "not_exposed"
                        and all(boundary in {"internal", "adjacent_tenancy", "mall", "unknown"} for boundary in part_boundaries))
                fully_internal = bool(fully_internal_parts) and all(fully_internal_parts)
                if fully_internal:
                    # Every wall and the ceiling face conditioned space: the room keeps its itemised 0 kW surfaces; the
                    # flag only adds the plain explanation to the result.
                    assessment["envelope_not_applicable"] = True
                if assessment["not_assessed"] or assessment["excluded"] or fully_internal:
                    envelope_assessments.append(assessment)
        geometry_row = geometry_by_id.get(room_id)
        if geometry_row:
            room["geometry"] = deepcopy(geometry_row.get("geometry", {}))
            room["page"] = geometry_row.get("page") or room.get("page")
            room["evidence"] = ai_preliminary._combined_evidence(room, geometry_row)
            room["geometry_candidate_status"] = "proposed"
            geometry_area = ai_preliminary._number(room["geometry"].get("area_m2"))
            calibration = room["geometry"].get("calibration", {})
            if (geometry_area and geometry_area > 0
                    and calibration.get("source") == "printed_floor_finish_area_sum"):
                # Keep a cited, arithmetic-checked area-only tenant candidate
                # eligible for the preliminary load draft. Its empty boundary
                # still prevents this value from fabricating wall or window
                # areas; those remain explicit envelope unknowns.
                room["area_m2"] = geometry_area
                room["area_origin"] = "ai_geometry"
                room["area_verification_status"] = "provisional"
    if envelope_assessments:
        proposal["envelope_assessments"] = envelope_assessments
    proposal = _merge_phase1_skill_proposals(paths, proposal)
    # A room explicitly outside the comfort-HVAC scope cannot contribute any
    # reviewer-traced or provider-proposed envelope surface to this subtotal.
    excluded_rooms = [row for row in proposal["rooms"] if isinstance(row, dict)
                      and row.get("space_scope") and not str(row.get("space_scope")).startswith("comfort_hvac")]
    excluded_owners = {(str(row.get("label", "")).casefold(), str(row.get("level_name", "")).casefold())
                       for row in excluded_rooms}
    excluded_owner_ids = {str(row.get("room_id", "")) for row in excluded_rooms if row.get("room_id")}
    if excluded_owners or excluded_owner_ids:
        proposal["surfaces"] = [surface for surface in proposal.get("surfaces", [])
            if str(surface.get("owner_room_id", "")) not in excluded_owner_ids
            and (str(surface.get("owner_room_label", "")).casefold(), str(surface.get("owner_level_name", "")).casefold())
            not in excluded_owners]
    # Make sure all stable identities have evidence pages even when their
    # detector supplied only source_pages. The normal validator still checks
    # that a physical page is present.
    for room in proposal["rooms"]:
        if not isinstance(room, dict):
            continue
        if not room.get("page"):
            pages = room.get("source_pages", [])
            if isinstance(pages, list) and pages:
                room["page"] = pages[0]
        if not room.get("evidence") and room.get("page"):
            room["evidence"] = [{"page": room["page"], "excerpt": room.get("label", "Room candidate")}]
    # Room identity is useful evidence, but the strict placeholder proposal
    # contract is calculation-facing. Keep identity-only rows in the domain
    # resolvers and geometry review queue; do not pass them to the load model
    # until an explicit area or structured boundary exists.
    calculation_rooms, area_issues = [], []
    for room in proposal["rooms"]:
        if not isinstance(room, dict):
            continue
        has_area = ai_preliminary._number(room.get("area_m2")) is not None and ai_preliminary._number(room.get("area_m2")) > 0
        has_geometry = ai_preliminary._has_geometry_area_candidate(room)
        if has_area or has_geometry:
            calculation_rooms.append(room)
            continue
        area_issues.append({
            "component": "room area", "room_id": str(room.get("room_id", "")),
            "label": str(room.get("label", "")), "level": str(room.get("level_name", "")),
            "scope": str(room.get("space_scope", "unresolved_scope")),
            "reason": "Room identity was detected, but no validated area or structured boundary is available; it is excluded from this draft subtotal.",
            "evidence": deepcopy(room.get("evidence", [])),
            "remediation": "Trace and calibrate the room, then accept its area in the calculator draft.",
        })
    proposal["rooms"] = calculation_rooms
    # A scheduled house window can contribute draft glass load when its room
    # is known but no wall outline was proved. This host has no opaque area.
    house_windows = _read(paths["root"] / "house_windows.json", {})
    for window in house_windows.get("assigned_without_wall", []):
        owner = next((room for room in calculation_rooms if room.get("label", "").casefold() == str(window.get("room", "")).casefold()
                      and room.get("level_name", "").casefold() == str(window.get("level_name", "")).casefold()
                      and str(room.get("space_scope", "")).startswith("comfort_hvac")), None)
        height = (window.get("head_height_m") or 0) - (window.get("sill_height_m") or 0)
        if owner is None or height <= 0 or not isinstance(window.get("width_m"), (int, float)):
            continue
        area = window["width_m"] * height
        host = f"house-untraced:{window['page']}:{window['mark']}:{owner['room_id']}"
        citation = {"page": window["page"], "excerpt": window.get("evidence", ""),
                    "reference": "Window schedule and nearest printed room label"}
        proposal.setdefault("surfaces", []).append({"surface_key": host, "label": f"{owner['label']} window-only host",
            "owner_room_label": owner["label"], "owner_level_name": owner["level_name"],
            "physical_type": "wall", "thermal_role": "external", "external_exposure": "external",
            "gross_area_m2": area, "opening_coverage": "complete", "glazing_only_host": True,
            "page": window["page"], "evidence": [citation], "confidence": 0.35,
            "verification_status": "provisional", "rationale": "Room assigned by plan-label proximity; wall and azimuth unresolved."})
        proposal.setdefault("openings", []).append({"opening_key": host + ":glass", "label": f"{owner['label']} window {window['mark']}",
            "owner_room_label": owner["label"], "owner_level_name": owner["level_name"],
            "host_surface_key": host, "width_m": window["width_m"], "height_m": height,
            "opening_area_m2": area, "quantity": 1, "external_exposure": "external", "orientation": "",
            "shading_category": "unshaded", "glazing_choice": "residential", "preliminary_profile_id": "residential",
            "page": window["schedule_page"], "evidence": [citation], "confidence": 0.35,
            "verification_status": "provisional", "assumptions": window.get("assumptions", [])})
    proposal.setdefault("issues", []).extend(area_issues)
    if trace_review_issue:
        proposal["issues"].append(trace_review_issue)
    from backend import need_answers_service, quick_fix_service
    proposal = need_answers_service.apply_glazing(paths["root"], proposal)  # answered glass performance, where given
    proposal = need_answers_service.apply_constructions(paths["root"], proposal)  # answered wall and roof U-values
    proposal = quick_fix_service.apply_windows(paths["root"], proposal)  # blinds and awnings from the quick-fix screen
    return quick_fix_service.apply_sizes(paths["root"], proposal)  # wall lengths and window sizes typed on the Rooms step


def _queue_missing_research(paths, project, approved):
    """Create bounded lookup manifests; this never fetches external content."""
    current = _resolution(paths)
    if approved:
        current["research_consent"] = True
        _save_resolution(paths, value_resolver.validate_value_resolution(current), "value_resolution_research_consent")
    if not current["research_consent"]:
        raise ValueError("Approve external source research before queueing missing-value lookups.")
    artifact = _resolve_from_packs(paths, project)
    current = _resolution(paths)
    research_fallbacks = {
        "scenario.weather_profile", "room.outside_air_lps_per_person", "room.outside_air_lps_per_m2",
        "room.wall_u_value_w_m2k", "room.roof_u_value_w_m2k", "room.glazing_u_value_w_m2k",
        "room.glazing_shgc", "room.equipment_w_m2",
    }
    candidates = [record for record in artifact.get("records", [])
                  if record.get("status") == "excluded" or
                  (record.get("origin") == "preliminary_fallback" and record.get("target") in research_fallbacks)]
    for record in candidates[:40]:
        if record.get("target") not in value_resolver.ALLOWED_TARGETS:
            continue
        current = value_resolver.queue_research_job(
            current, record["target"], record["target_id"], record.get("context", {}), record.get("rationale", "")
        )
    _save_resolution(paths, current, "value_resolution_research_queued")
    return current


def _settings(paths):
    return ai_preliminary.validate_settings(_read(paths["settings"], ai_preliminary.empty_settings()))


def _save_settings(paths, incoming):
    current = _settings(paths)
    for key in ai_preliminary.empty_settings():
        if isinstance(incoming, dict) and key in incoming:
            current[key] = incoming[key]
    current["updated_at"] = ai_preliminary.now()
    current = ai_preliminary.validate_settings(current)
    _write(paths["settings"], current)
    return current


_SOURCES_MEMO = {}
_SOURCES_MEMO_LOCK = threading.Lock()
_SOURCES_MEMO_LIMIT = 8


# Files only a person writes (assembly never does; checked on two saved jobs, 9 Dec 2026) and the input fingerprint each
# feeds. Glass answers, typed areas and room joins are saved without the job lock, so one can land mid-rebuild.
PERSON_ANSWER_FILES = {"quick_fixes.json": "quick_fixes", "glazing_answers.json": "glazing_answers",
                       "construction_answers.json": "construction_answers", "unconditioned_answers.json": "unconditioned_answers",
                       "exhaust_answers.json": "exhaust_answers", "hours_answers.json": "hours_answers",
                       "room_joins.json": "room_joins", "room_area_overrides.json": "preliminary_geometry_resolution",
                       "room_height_overrides.json": "room_height_overrides"}
ANSWERED_DURING_REBUILD = "answer saved while the model was being rebuilt"


def _person_answers_signature(paths):
    """{file: contents hash or None} for the files only a person writes."""
    root = Path(paths["root"])
    signature = {}
    for name in PERSON_ANSWER_FILES:
        try:
            signature[name] = hashlib.sha256((root / name).read_bytes()).hexdigest()
        except OSError:
            signature[name] = None
    return signature


def _sources_unless_answered_meanwhile(paths, started):
    """The input fingerprints to record for a rebuild that began with `started` (_person_answers_signature). An answer
    saved since then may not be in the model, so its fingerprint is replaced by a marker no real fingerprint equals: the
    model then reads out of date, and the next update rebuilds it with the answer, instead of reading current without it.
    An answer saved after this call is caught anyway: the fingerprint recorded here is the older one."""
    sources = _sources(paths)
    now = _person_answers_signature(paths)
    for name, key in PERSON_ANSWER_FILES.items():
        if now.get(name) != started.get(name):
            sources[key] = ANSWERED_DURING_REBUILD
    return sources


def _current_sources(paths):
    """Source fingerprints for the freshness check, worked out once per set of saved job files.

    Every input `_sources` reads is a JSON file inside the job folder, so the fingerprints can only change
    when one of those files does. Working them out took about 3 seconds on a 38-page set, and the job
    status, job plan and calculation all ask for them.
    """
    key = str(Path(paths["root"]).resolve())
    from backend import job_files
    signature = job_files.signature(paths["root"])
    with _SOURCES_MEMO_LOCK:
        hit = _SOURCES_MEMO.get(key)
        if hit and hit[0] == signature:
            return dict(hit[1])
    result = _sources(paths)
    with _SOURCES_MEMO_LOCK:
        _SOURCES_MEMO.pop(key, None)
        _SOURCES_MEMO[key] = (signature, dict(result))
        while len(_SOURCES_MEMO) > _SOURCES_MEMO_LIMIT:
            _SOURCES_MEMO.pop(next(iter(_SOURCES_MEMO)))
    return result


def _stale_reasons(paths, input_set):
    if not input_set:
        return []
    current = _current_sources(paths)
    previous = input_set.get("dependency_fingerprints", {})
    # An answer saved during the rebuild is marked; an input whose file was then deleted has no current key, but is
    # still out of date.
    gone = [name for name, value in previous.items()
            if name not in current and (value == ANSWERED_DURING_REBUILD or name in OPTIONAL_SOURCES)]
    return [name for name, value in current.items() if previous.get(name) != value] + gone


def _workspace_value_resolution(resolution):
    resolution = resolution if isinstance(resolution, dict) else {}
    records = resolution.get("records", []) if isinstance(resolution.get("records"), list) else []
    important = [row for row in records if isinstance(row, dict)
                 and (row.get("status") == "excluded" or row.get("origin") == "preliminary_fallback")]
    jobs = resolution.get("research_jobs", []) if isinstance(resolution.get("research_jobs"), list) else []
    fields = ("target_id", "target", "status", "origin", "rationale")
    return {
        "research_consent": bool(resolution.get("research_consent")),
        "coverage_summary": resolution.get("coverage_summary", {}),
        "record_count": len(records),
        "research_job_count": len(jobs),
        "records": [{key: row.get(key) for key in fields} for row in important[:8]],
    }


def _workspace_report(report):
    report = report if isinstance(report, dict) else {}
    names = {}
    for scenario in report.get("scenario_results", []) if isinstance(report.get("scenario_results"), list) else []:
        for room in scenario.get("rooms", []) if isinstance(scenario, dict) and isinstance(scenario.get("rooms"), list) else []:
            if isinstance(room, dict) and room.get("room_id") and room.get("name"):
                names[str(room["room_id"])] = str(room["name"])
    rows = {}
    for key in ("known_exclusions", "unresolved_room_inputs"):
        rows[key] = []
        items = report.get(key, []) if isinstance(report.get(key), list) else []
        for item in items:
            if not isinstance(item, dict):
                continue
            room_id = str(item.get("room_id", ""))
            if room_id and item.get("room_name"):
                names.setdefault(room_id, str(item["room_name"]))
            rows[key].append({field: item.get(field) for field in ("room_id", "room_name", "component_type", "component", "component_id", "reason")
                              if item.get(field) is not None})
    review_queue = report.get("review_queue", []) if isinstance(report.get("review_queue"), list) else []
    queue_fields = ("room_id", "field", "confidence_band", "rationale")
    confirmed = report.get("confirmed_rooms", []) if isinstance(report.get("confirmed_rooms"), list) else []
    confirmed_fields = ("label", "level", "area_m2", "area_origin", "area_quality_label", "source_pages")
    confirmation = report.get("room_scope_confirmation", {})
    assumption_coverage = report.get("assumption_coverage")
    assumption_coverage = assumption_coverage if isinstance(assumption_coverage, dict) else {}
    result = {
        "status": report.get("status", "not_calculated"),
        "report_type": report.get("report_type", ""),
        "phase1_input_fingerprint": report.get("phase1_input_fingerprint"),
        "calculation_phase": report.get("calculation_phase"),
        "blocked_reasons": [str(item) for item in (report.get("blocked_reasons", []) or [])[:5]],
        "label": report.get("label", ""),
        "included_scope_peak": report.get("included_scope_peak", {}),
        "assumption_coverage": {"low_confidence_count": assumption_coverage.get("low_confidence_count")},
        "review_queue": [{key: row.get(key) for key in queue_fields} for row in review_queue[:8] if isinstance(row, dict)],
        "unresolved_room_inputs": rows.get("unresolved_room_inputs", []),
        "known_exclusions": rows.get("known_exclusions", []),
        "excluded_spaces": [{key: item.get(key) for key in ("room_name", "level", "scope", "reason") if item.get(key) is not None}
                            for item in (report.get("excluded_spaces", []) or [])[:30] if isinstance(item, dict)],
        "room_names": [{"room_id": room_id, "name": name} for room_id, name in sorted(names.items())],
        "room_peaks": _room_peaks(report),
        "preliminary_surface_summary": report.get("preliminary_surface_summary", {}),
        "phase1_automation_note": str(report.get("phase1_automation_note", "")),
        "phase1_surface_audit": [item for item in (report.get("phase1_surface_audit", []) or [])[:200]
                                 if isinstance(item, dict)],
        "phase1_assumptions": [{**item, "room_name": names.get(str(item.get("room_id", "")), "")}
                                for item in (report.get("phase1_assumptions", []) or [])[:200] if isinstance(item, dict)],
        "design_conditions_basis": report.get("design_conditions_basis", {}),
        "seasonal": report.get("seasonal") if isinstance(report.get("seasonal"), dict) else {},
        "design_day_profile": _design_day_profile(report),
        "refrigeration_process_exclusions": [{key: item.get(key) for key in ("room_name", "reason") if item.get(key) is not None}
                                              for item in report.get("refrigeration_process_exclusions", [])
                                              if isinstance(item, dict)],
        "confirmed_rooms": [{key: row.get(key) for key in confirmed_fields} for row in confirmed if isinstance(row, dict)],
        "equipment_coverage": report.get("equipment_coverage", {}),
        "glazing_coverage": report.get("glazing_coverage", {}),
        "phase1_coverage": report.get("phase1_coverage") if isinstance(report.get("phase1_coverage"), dict) else {},
        "supervisor_exceptions": report.get("supervisor_exceptions", []),
        "supervisor_assumptions": report.get("supervisor_assumptions", []),
        "supervisor_spend": report.get("supervisor_spend", {}),
        "room_scope_confirmation": {key: confirmation.get(key) for key in ("reviewer", "confirmed_at")
                                     if isinstance(confirmation, dict) and confirmation.get(key)},
    }
    # The browser results view uses the compact report. Carry the occupancy
    # explanation only for dwelling calculations that recorded a group.
    scenarios = report.get("scenario_results", []) if isinstance(report.get("scenario_results"), list) else []
    governing = (report.get("included_scope_peak") or {}).get("scenario_id")
    scenario = next((row for row in scenarios if isinstance(row, dict) and row.get("scenario_id") == governing), None)
    if scenario and scenario.get("occupancy_groups"):
        peak = report.get("included_scope_peak") or {}
        peak_hour = peak.get("display_hour", peak.get("hour"))
        hour_row = next((row for row in scenario.get("included_scope_hours", [])
                         if isinstance(row, dict) and row.get("hour") == peak_hour), None)
        adjustments = hour_row.get("occupancy_adjustments", []) if isinstance(hour_row, dict) else []
        if adjustments:
            adjustment = adjustments[0]
            group = next((row for row in scenario["occupancy_groups"]
                          if isinstance(row, dict) and row.get("group_id") == adjustment.get("group_id")), None)
            if group:
                result["included_scope_peak"]["household_counted_once"] = {
                    "people_in_rooms": adjustment.get("people_in_rooms"),
                    "people_counted": adjustment.get("people_counted"),
                    "removed_sensible_kw": adjustment.get("removed_sensible_kw", 0),
                    "removed_latent_kw": adjustment.get("removed_latent_kw", 0),
                    "basis": group.get("basis", ""),
                }
    return result


def _room_peaks(report):
    """Per-room design peak (kW) for the compact view: the contractor result lists cooling by room, from the design
    day that sizes the system (with monthly design days, the governing month)."""
    peaks = []
    scenarios = report.get("scenario_results", []) if isinstance(report.get("scenario_results"), list) else []
    governing = (report.get("included_scope_peak") or {}).get("scenario_id")
    scenarios = sorted(scenarios, key=lambda row: not (isinstance(row, dict) and row.get("scenario_id") == governing))
    for scenario in scenarios:
        for room in scenario.get("rooms", []) if isinstance(scenario, dict) and isinstance(scenario.get("rooms"), list) else []:
            peak = room.get("peak") if isinstance(room, dict) else None
            if isinstance(peak, dict) and room.get("room_id") and isinstance(peak.get("design_total_kw"), (int, float)):
                item = {"room_id": str(room["room_id"]), "name": str(room.get("name", "")),
                        "design_total_kw": peak["design_total_kw"],
                        "hour": peak.get("display_hour", peak.get("hour"))}
                if (report.get("room_identities") or {}).get(str(room["room_id"])):
                    item["source_room_id"] = report["room_identities"][str(room["room_id"])]
                if room.get("area_m2") is not None:
                    item["area_m2"] = room["area_m2"]
                if isinstance(peak.get("components"), dict):
                    item["components"] = peak["components"]
                profile = _hour_profile(room.get("hours"))
                if profile:
                    item["hourly"] = profile
                own = _own_peak(scenarios, str(room["room_id"]))
                if own:
                    item["own_peak"] = own
                peaks.append(item)
        break  # only the design day's rooms
    joins = report.get("room_joins") or []
    by_source = {row.get("source_room_id"): row for row in peaks}
    for join in joins:
        for member_id in join.get("member_ids", []):
            if member_id in by_source:
                by_source[member_id]["join_id"] = join["id"]
        joined = _joined_peak(scenarios, report.get("room_identities") or {}, join)
        if joined:
            peaks.append(joined)
    return peaks


def _joined_peak(scenarios, identities, join):
    """Peak of simultaneous member hours across all design days, with their component totals."""
    members = set(join.get("member_ids") or [])
    best = None
    for scenario in scenarios:
        rooms = [room for room in scenario.get("rooms", []) if identities.get(str(room.get("room_id"))) in members]
        if not rooms or any(len(room.get("hours") or []) != 24 for room in rooms):
            continue
        hours = []
        for index in range(24):
            parts = [room["hours"][index] for room in rooms]
            if any(not isinstance(part.get("design_total_kw"), (int, float)) for part in parts):
                hours = []
                break
            components = {}
            for part in parts:
                for name, component in (part.get("components") or {}).items():
                    if not isinstance(component, dict):
                        continue
                    total = components.setdefault(name, {"sensible_kw": 0.0, "latent_kw": 0.0, "total_kw": 0.0})
                    for key in total:
                        total[key] += float(component.get(key) or 0)
            hours.append({"hour": parts[0].get("hour", index),
                          "design_total_kw": sum(part["design_total_kw"] for part in parts),
                          "sensible_kw": sum(float(part.get("subtotal_sensible_kw") or 0) for part in parts),
                          "latent_kw": sum(float(part.get("subtotal_latent_kw") or 0) for part in parts),
                          "components": components})
        if not hours:
            continue
        index = max(range(24), key=lambda hour: hours[hour]["design_total_kw"])
        peak = hours[index]
        if best is None or peak["design_total_kw"] > best["design_total_kw"]:
            month = scenario.get("representative_month") or scenario.get("title") or ""
            best = {"source_room_id": join["id"], "name": join["name"], "member_ids": list(join["member_ids"]),
                    "calculated_member_ids": [identities.get(str(room.get("room_id"))) for room in rooms],
                    "design_total_kw": peak["design_total_kw"], "hour": peak["hour"], "display_hour": peak["hour"],
                    "month": month, "sensible_kw": peak["sensible_kw"], "latent_kw": peak["latent_kw"],
                    "components": peak["components"], "hourly": _hour_profile(hours),
                    "own_peak": {"kw": peak["design_total_kw"], "hour": peak["hour"], "month": month,
                                 "scenario_id": scenario.get("scenario_id", "")}}
    return best


def _hour_profile(hours):
    """A room's or the house's 24 hours on the design day, as saved: each hour's design total and its load groups
    (the contractor report's groups). Empty unless all 24 hours carry a numeric design total."""
    from backend.contractor_report import GROUP_OF, GROUPS
    if not isinstance(hours, list) or len(hours) != 24:
        return {}
    totals, groups = [], []
    for row in hours:
        total = row.get("design_total_kw") if isinstance(row, dict) else None
        if not isinstance(total, (int, float)) or isinstance(total, bool) or not math.isfinite(total):
            return {}
        totals.append(round(float(total), 4))
        grouped = {key: 0.0 for key, *_rest in GROUPS}
        for name, part in (row.get("components") or {}).items():
            value = part.get("total_kw") if isinstance(part, dict) else part
            if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
                grouped[GROUP_OF.get(name, "equipment")] += float(value)
        groups.append({key: round(value, 4) for key, value in grouped.items() if abs(value) > 1e-9})
    return {"total_kw": totals, "groups": groups}


def _own_peak(scenarios, room_id):
    """The room's own largest design total over every calculated design day (it can fall on another month or hour
    than the house's)."""
    best = None
    for scenario in scenarios:
        for room in scenario.get("rooms", []) if isinstance(scenario, dict) and isinstance(scenario.get("rooms"), list) else []:
            peak = room.get("peak") if isinstance(room, dict) and str(room.get("room_id")) == room_id else None
            value = peak.get("design_total_kw") if isinstance(peak, dict) else None
            if isinstance(value, (int, float)) and not isinstance(value, bool) and (best is None or value > best["kw"]):
                best = {"kw": value, "hour": peak.get("display_hour", peak.get("hour")),
                        "month": scenario.get("representative_month") or scenario.get("title") or "",
                        "scenario_id": scenario.get("scenario_id", "")}
    # Without the design day's month or identity the "when" isn't known: nothing to show beyond the room's peak.
    return best if best and (best["month"] or best["scenario_id"]) else None


def _design_day_profile(report):
    """The whole house's design day (the governing scenario), hour by hour, by load group, from the saved report."""
    peak = report.get("included_scope_peak") or {}
    scenarios = report.get("scenario_results", []) if isinstance(report.get("scenario_results"), list) else []
    scenario = next((row for row in scenarios if isinstance(row, dict) and row.get("scenario_id") == peak.get("scenario_id")), None)
    if not scenario:
        return {}
    profile = _hour_profile(scenario.get("included_scope_hours"))
    if not profile:
        return {}
    # The month's saved hourly totals include the fan heat added after the room sum (as the contractor report's
    # design day does): the difference is shown as fan heat, so the columns reach the reported totals.
    seasonal = next((row for row in ((report.get("seasonal") or {}).get("months") or [])
                     if isinstance(row, dict) and row.get("scenario_id") == scenario.get("scenario_id")), {})
    totals = seasonal.get("hourly_kw") if isinstance(seasonal.get("hourly_kw"), list) else []
    if len(totals) == 24 and all(isinstance(value, (int, float)) and not isinstance(value, bool) for value in totals):
        for index, total in enumerate(totals):
            residual = float(total) - sum(profile["groups"][index].values())
            if abs(residual) > 1e-9:
                groups = profile["groups"][index]
                groups["fan"] = round(groups.get("fan", 0.0) + residual, 4)
            profile["total_kw"][index] = round(float(total), 4)
    from backend.contractor_report import GROUPS
    return {**profile, "scenario_id": scenario.get("scenario_id", ""),
            "month": scenario.get("representative_month") or scenario.get("title") or "",
            "peak_hour": peak.get("display_hour", peak.get("hour")),
            "peak_kw": peak.get("final_design_total_kw", peak.get("design_total_kw")),
            "group_labels": [{"key": key, "label": label, "color": color} for key, label, _names, color in GROUPS]}


def _response(web, project, response_view="full", check_freshness=None):
    if response_view not in {"full", "workspace"}:
        raise ValueError("Response view must be full or workspace.")
    if check_freshness is None:
        # The workspace needs room candidates before the expensive geometry
        # freshness rebuild. The browser follows with a compact status check.
        check_freshness = response_view != "workspace"
    paths = _paths(project)
    settings = _settings(paths)
    if response_view == "workspace":
        # The workspace view needs a few small parts of the large saved files (input set ~30 MB, reports ~46 MB on a
        # house set): those parts are worked out once per saved version of each file (_file_derived).
        compact = _file_derived(paths["current_set"], {}, "workspace_input", _workspace_input)
        input_set = compact["input_set"]
        report = _file_derived(paths["report"], {}, "workspace_report", _workspace_report_parts)
        base_report = _file_derived(paths["base_report"], {}, "workspace_report", _workspace_report_parts)
    else:
        compact = None
        input_set = _read(paths["current_set"], {})
        report = _read(paths["report"], {})
        base_report = _read(paths["base_report"], {})
    stale_reasons = _stale_reasons(paths, input_set) if check_freshness else []
    from backend import equipment_catalogue_service
    equipment_rooms = [r.get("label") for r in _proposal_for_resolution(paths, equipment=False).get("rooms", []) if r.get("label")]
    equipment_coverage = equipment_catalogue_service.resolve(project, equipment_rooms)
    equipment_stale = bool(report and report.get("equipment_source_hash") != equipment_coverage["source_hash"])
    phase1_stale = [reason for reason in stale_reasons if reason not in {
        "internal_gains_resolution", "airflow_resolution", "ahu_resolution", "plant_resolution"}]
    base_report_stale = bool(base_report and (phase1_stale or (
        base_report.get("phase1_input_fingerprint") != (
            # Worked out once per saved input set (rebuilding the empty-room set to hash it took about 1 s a call).
            _file_derived(paths["current_set"], {}, "phase1_input_fingerprint", _phase1_input_fingerprint)
            if compact is not None else _phase1_input_fingerprint(input_set))
        if base_report.get("phase1_input_fingerprint") else
        base_report.get("preliminary_input_set_fingerprint") != input_set.get("input_fingerprint"))))
    checks = _read(paths["root"] / "phase1_supervisor_job.json", {})
    if base_report and checks.get("status") == "done" and checks.get("result_fingerprint"):
        base_report_stale = base_report_stale or base_report.get("supervisor_fingerprint") != checks["result_fingerprint"]
    run = _read(paths["run"], {})
    value_resolution = _resolution(paths)
    link_names = ({"codex_handoff", "codex_response"} if response_view == "workspace" else
                  {"settings", "run", "model", "current_set", "report", "base_report", "codex_handoff", "codex_response", "value_resolution", "room_use", "room_scope", "ceiling_volume", "internal_gains", "airflow", "ahu_resolution", "plant_resolution", "safety_factor_resolution"})
    artifact_links = {name: web.safe_link(path) for name, path in paths.items()
                      if name in link_names and path.exists()}
    if response_view == "workspace":
        workspace_run = {key: run.get(key) for key in ("status", "message", "manual_placeholder_proposal",
                          "manual_placeholder_entities", "codex_handoff_status") if run.get(key) is not None}
        return {
            "id": project["id"], "settings": settings, "run": workspace_run,
            "hourly_ai_preliminary_load_report": report.get("workspace") or _workspace_report({}),
            "phase1_base_room_load_report": base_report.get("workspace") or _workspace_report({}),
            "phase1_base_room_load_report_stale": base_report_stale,
            "phase2_room_inputs": compact["phase2_room_inputs"],
            "equipment_coverage": equipment_coverage,
            "hourly_ai_preliminary_load_report_stale": bool(stale_reasons or equipment_stale),
            "status": ("stale" if stale_reasons else ("current" if input_set else "not_calculated"))
                      if check_freshness else "freshness_pending",
            "freshness_pending": not check_freshness,
            "stale_reasons": stale_reasons,
            "provider_configured": bool(os.environ.get("OPENAI_API_KEY")),
            "value_resolution": _workspace_value_resolution(value_resolution),
            "room_scope": _room_scope_state(paths, input_set),
            "artifact_links": artifact_links,
        }
    return {
        "id": project["id"], "settings": settings, "run": run,
        "model": _read(paths["model"], {}), "input_set": input_set,
        "hourly_ai_preliminary_load_report": report,
        "phase1_base_room_load_report": base_report,
        "equipment_coverage": equipment_coverage,
        "hourly_ai_preliminary_load_report_stale": bool(stale_reasons or equipment_stale),
        "phase1_base_room_load_report_stale": base_report_stale,
        "status": "stale" if stale_reasons else ("current" if input_set else "not_calculated"),
        "stale_reasons": stale_reasons,
        "provider_configured": bool(os.environ.get("OPENAI_API_KEY")),
        "value_resolution": value_resolution,
        "room_use_resolution": room_use_resolution.validate(_read(paths["room_use"], room_use_resolution.empty_room_use_resolution())),
        "ceiling_volume_resolution": ceiling_volume_resolution.validate(_read(paths["ceiling_volume"], ceiling_volume_resolution.empty_ceiling_volume_resolution())),
        "internal_gains_resolution": internal_gains_resolution.validate(_read(paths["internal_gains"], internal_gains_resolution.empty_internal_gains_resolution())),
        "airflow_resolution": airflow_resolution.validate(_read(paths["airflow"], airflow_resolution.empty_airflow_resolution())),
        "ahu_resolution": ahu_resolution.validate(_read(paths["ahu_resolution"], ahu_resolution.empty_ahu_resolution())),
        "plant_resolution": plant_resolution.validate(_read(paths["plant_resolution"], plant_resolution.empty_plant_resolution())),
        "safety_factor_resolution": safety_factor_resolution.validate(_read(paths["safety_factor_resolution"], safety_factor_resolution.empty_safety_factor_resolution())),
        "room_scope": _room_scope_state(paths, input_set),
        "artifact_links": artifact_links,
    }


_FILE_DERIVED = OrderedDict()
_FILE_DERIVED_LOCK = threading.Lock()
_FILE_DERIVED_LIMIT = 24


def _file_derived(path, default, name, derive):
    """derive(contents of the JSON file at path), worked out once per saved version of the file (its size,
    modification time and inode; saves are atomic replaces); callers get their own copy."""
    path = Path(path)
    try:
        stat = path.stat()
        key = (str(path.resolve()), name, stat.st_mtime_ns, stat.st_size, getattr(stat, "st_ino", 0))
    except OSError:
        return derive(deepcopy(default))
    with _FILE_DERIVED_LOCK:
        if key in _FILE_DERIVED:
            _FILE_DERIVED.move_to_end(key)
            return _unpacked(_FILE_DERIVED[key])
    value = derive(_read(path, default))
    with _FILE_DERIVED_LOCK:
        _FILE_DERIVED[key] = _packed(value)
        while len(_FILE_DERIVED) > _FILE_DERIVED_LIMIT:
            _FILE_DERIVED.popitem(last=False)
    return value


def _workspace_report_parts(report):
    """What the workspace view reads from a saved load report: the compact report and the fields its staleness
    checks compare. An empty dict when there is no report, as before."""
    if not isinstance(report, dict) or not report:
        return {}
    parts = {key: report.get(key) for key in ("equipment_source_hash", "phase1_input_fingerprint",
                                              "preliminary_input_set_fingerprint", "supervisor_fingerprint")
             if key in report}
    parts["workspace"] = _workspace_report(report)
    return parts


def _workspace_input(input_set):
    """What the workspace view reads from the saved input set: its fingerprints, the operating-load room inputs, and the parts room_scope_confirmation.candidates reads (rooms, zones, floors, area
    and scope ledger rows, excluded spaces)."""
    if not isinstance(input_set, dict) or not input_set:
        return {"input_set": {}, "phase2_room_inputs": _phase2_room_inputs(input_set)}
    material = input_set.get("material") if isinstance(input_set.get("material"), dict) else {}
    model = material.get("hourly_load_model") if isinstance(material.get("hourly_load_model"), dict) else {}
    room_keys = ("room_id", "name", "zone_id", "area_m2")
    scoped = {
        "input_fingerprint": input_set.get("input_fingerprint"),
        "dependency_fingerprints": input_set.get("dependency_fingerprints", {}),
        "material": {"hourly_load_model": {
            "rooms": [{key: room.get(key) for key in room_keys if key in room}
                      for room in model.get("rooms", []) if isinstance(room, dict)],
            "zones": model.get("zones", []), "floors": model.get("floors", [])}},
        "materialized_fields": [row for row in input_set.get("materialized_fields", [])
                                if isinstance(row, dict) and row.get("field") in {"area_m2", "space_scope"}],
        "excluded_spaces": input_set.get("excluded_spaces", []),
    }
    return {"input_set": scoped, "phase2_room_inputs": _phase2_room_inputs(input_set)}


def _phase2_room_inputs(input_set):
    """Compact saved operating-load inputs for room cards; this does not resolve or calculate anything."""
    if not isinstance(input_set, dict):
        return []
    gains = input_set.get("internal_gains_resolution", {})
    airflow = input_set.get("airflow_resolution", {})
    by_room = {}
    for row in gains.get("records", []) if isinstance(gains, dict) else []:
        if not isinstance(row, dict) or not row.get("room_id"):
            continue
        fields = row.get("fields", {}) if isinstance(row.get("fields"), dict) else {}
        def value(name, unit):
            item = fields.get(name, {})
            return {"value": item.get("value"), "unit": item.get("unit") or unit,
                    "origin": item.get("origin", "unresolved"), "source": item.get("source", ""),
                    "rationale": item.get("rationale", "")} if isinstance(item, dict) else {"value": item, "unit": unit, "origin": "unresolved", "source": ""}
        by_room[row["room_id"]] = {
            "room_id": row["room_id"], "name": row.get("original_label", ""),
            "people": {"count": value("occupancy_count", "people"),
                       "sensible_w_per_person": value("people_sensible_w_per_person", "W/person"),
                       "latent_w_per_person": value("people_latent_w_per_person", "W/person")},
            "lights": {"load": value("lighting_load_w", "W")},
            "equipment": row.get("equipment", []) if isinstance(row.get("equipment"), list) else [],
        }
    for row in airflow.get("records", []) if isinstance(airflow, dict) else []:
        if not isinstance(row, dict) or not row.get("room_id"):
            continue
        target = by_room.setdefault(row["room_id"], {"room_id": row["room_id"], "name": "", "people": {}, "lights": {}, "equipment": []})
        target.setdefault("air", []).append({key: row.get(key) for key in ("air_path_type", "label", "value", "unit", "origin", "source", "status", "rationale") if row.get(key) is not None})
    return list(by_room.values())


_REQUEST_MEMO = contextvars.ContextVar("ai_preliminary_request_memo", default=None)
_STATUS_POLL = contextvars.ContextVar("ai_preliminary_status_poll", default=False)


@contextmanager
def status_poll():
    token = _STATUS_POLL.set(True)
    try:
        yield
    finally:
        _STATUS_POLL.reset(token)


@contextmanager
def one_request():
    """Within this block (one web request that writes nothing), get() builds each view of the model once; later
    calls get their own copy. /api/job-plan built the same model twice, once for the job status and once for the
    plan, at about 2-8 s each on the Turramurra house (2026-11-20)."""
    if _REQUEST_MEMO.get() is not None:
        yield
        return
    token = _REQUEST_MEMO.set({})
    try:
        yield
    finally:
        _REQUEST_MEMO.reset(token)


@lru_cache(maxsize=1)
def _view_code_stamp():
    """Source file stamps for the server-side view, computed once per process."""
    source_root = Path(__file__).resolve().parents[1]
    files = (path for folder in ("backend", "ai", "config")
             for path in (source_root / folder).rglob("*.py"))
    return hashlib.sha256(json.dumps([
        (str(path.relative_to(source_root)), path.stat().st_size, path.stat().st_mtime_ns)
        for path in sorted(files)
    ]).encode("utf-8")).hexdigest()


# Traced from _response(..., "workspace", True): its id output, _paths,
# and equipment_catalogue_service.resolve are the project readers. Add a field
# here whenever that view or a helper it calls starts reading it.
_VIEW_PROJECT_FIELDS = ("id", "review_dir")


def _view_inputs_key(web, project) -> str:
    """Stamp inputs outside the job folder that can change a workspace view."""
    source_root = Path(__file__).resolve().parents[1]
    files = sorted((source_root / "config").glob("*.json"))
    files += sorted((source_root / "data").glob("*.xlsx"))
    files += [design_weather.table_path(), design_weather.monthly_table_path(),
              construction_u_values.table_path()]

    def stamp(path):
        path = Path(path)
        try:
            stat = path.stat()
            return (str(path), stat.st_size, stat.st_mtime_ns)
        except OSError:
            return (str(path), None)

    current_project = web.project_by_id(project["id"]) if hasattr(web, "project_by_id") else project
    payload = (_view_code_stamp(), [stamp(path) for path in files],
               json.dumps({field: current_project.get(field) for field in _VIEW_PROJECT_FIELDS},
                          sort_keys=True, default=str))
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()


# Saved beside the result but never read by the workspace view (checked by tracing every file a workspace view of the
# sample house opens, 17 Dec 2026): the setpoint comparison and the range are worked out while or after a finished
# calculation saves its view, and the summary and the Jobs list save their own caches on every poll. Writing one of them
# mustn't discard that view: a range case written during the save left the old figures served as current (fix wave C).
_NOT_READ_BY_THE_VIEW = frozenset({"skill_workflow_control.json", "setpoint_comparison.json", "assumption_range.json",
                                   "job_summary_verdict.json", "job_list_load.json"})


def _view_signature(root):
    """Files that can change the checked workspace view."""
    from backend import job_files
    return tuple(row for row in job_files.signature(root)
                 if Path(row[0]).name == "phase1_supervisor_job.json"
                 or (not Path(row[0]).name.endswith("_job.json")
                     and Path(row[0]).name not in _NOT_READ_BY_THE_VIEW))


def view_behind_report(root) -> bool:
    """The saved view is older than the newest calculation report (or there is none while a report exists): the figures
    it holds are not the current ones. Keyed on the files themselves, never on which processes are alive."""
    root = Path(root)
    reports = []
    for name in ("hourly_ai_preliminary_load_report.json", "phase1_base_room_load_report.json"):
        try:
            reports.append((root / name).stat().st_mtime_ns)
        except OSError:
            continue
    if not reports:
        return False
    try:
        return (root / VIEW_CACHE_NAME).stat().st_mtime_ns < max(reports)
    except OSError:
        return True


def _calculation_saving_view(root) -> bool:
    """The calculation's own process (its worker, not this one) is still alive and will save the view: it is still
    running, or it is done and its worker is saving the view (job_runner saves it only in a worker, after "done"). A
    failed or interrupted calculation saves nothing, whatever process its record names is alive (Codex, fix wave C
    re-review: thread mode records the server's pid; another server process may be alive)."""
    from backend import job_runner
    job = job_runner.read_json(Path(root) / "calculation_job.json")
    status = job.get("status")
    if status in {"queued", "running"}:
        pids = (job.get("pid"), job.get("worker_pid"))
    elif status == "done":
        pids = (job.get("worker_pid"),)
    else:
        return False
    return any(pid and pid != os.getpid() and job_runner._process_alive(pid) for pid in pids)


_LOG = logging.getLogger(__name__)
_VIEW_REBUILDS = {}
_VIEW_REBUILDS_GUARD = threading.Lock()


def _saved_view_if_current(web, project, root):
    """The saved view when it is valid, its signature matches the files and it isn't behind the report; else None."""
    try:
        saved = json.loads((Path(root) / VIEW_CACHE_NAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if (isinstance(saved, dict) and saved.get("version") == 1 and saved.get("rules") == MODEL_RULES_VERSION
            and saved.get("inputs") == _view_inputs_key(web, project) and isinstance(saved.get("view"), dict)
            and saved.get("signature") == [list(row) for row in _view_signature(root)] and not view_behind_report(root)):
        return saved["view"]
    return None


def _rebuilt_view(web, project, root, saved_view=None):
    """Build the view and save it (a view behind the report, with no calculation left to save it). One rebuild per job
    folder at a time: a poll arriving meanwhile is told the figures are still being saved, and a request that waited
    for the lock returns the view the other one saved if it is current (fix wave C re-review: N requests, N rebuilds)."""
    with _VIEW_REBUILDS_GUARD:
        lock = _VIEW_REBUILDS.setdefault(str(root), threading.Lock())
    if not lock.acquire(blocking=saved_view is None):
        return {**saved_view, "view_updating": True}
    try:
        current = _saved_view_if_current(web, project, root)
        if current is not None:
            return current
        try:
            view, saved = _build_and_save(web, project)
        except Exception as error:
            _LOG.warning("Saved view of %s is behind the report and rebuilding it failed: %r", root, error)
            raise
        if not saved:
            # The page keeps saying "Saving the new figures…" until a later rebuild is saved: leave a trace of why.
            _LOG.warning("Saved view of %s is behind the report; the rebuilt view was not saved (a job file changed "
                         "while it was built)", root)
        return view
    finally:
        lock.release()


def _checked_workspace_view(web, project, response_view, check_freshness, while_running="build"):
    if response_view == "workspace" and check_freshness is True:
        root = _paths(project)["root"]
        try:
            saved = json.loads((root / VIEW_CACHE_NAME).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            saved = None
        valid = (isinstance(saved, dict) and saved.get("version") == 1
                 and saved.get("rules") == MODEL_RULES_VERSION
                 and saved.get("inputs") == _view_inputs_key(web, project)
                 and isinstance(saved.get("view"), dict))
        # Older than the report: never served as the current figures. While the calculation's own process lives it is
        # saving the new view (a status poll is told so); otherwise nobody will, and the view is built and saved here.
        behind = view_behind_report(root)
        saving = behind and _calculation_saving_view(root)
        from backend import job_runner
        if valid and job_runner.folder_busy(root):
            if while_running == "saved" and (not behind or saving):
                return {**saved["view"], "view_updating": True}
            if behind and not saving:
                return _rebuilt_view(web, project, root, saved["view"] if while_running == "saved" else None)
            return _response(web, project, response_view, check_freshness)
        if valid and saved.get("signature") == [list(row) for row in _view_signature(root)] and not behind:
            return saved["view"]
        if behind and not saving:
            return _rebuilt_view(web, project, root, saved["view"] if valid and while_running == "saved" else None)
    return _response(web, project, response_view, check_freshness)


def _build_and_save(web, project):
    """(view, saved): the checked workspace view, saved only if its input files stayed unchanged while it was built."""
    root = _paths(project)["root"]
    signature = _view_signature(root)
    inputs = _view_inputs_key(web, project)
    view = _response(web, project, "workspace", True)
    if _view_signature(root) != signature or _view_inputs_key(web, project) != inputs:
        return view, False
    staged = None
    try:
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=root,
                                         prefix=f"{VIEW_CACHE_NAME}.", suffix=".stage",
                                         delete=False) as handle:
            staged = Path(handle.name)
            json.dump({"version": 1, "rules": MODEL_RULES_VERSION,
                       "signature": [list(row) for row in signature], "inputs": inputs,
                       "view": view}, handle)
        os.replace(staged, root / VIEW_CACHE_NAME)
    finally:
        if staged is not None:
            staged.unlink(missing_ok=True)
    return view, True


def save_workspace_view(web, project) -> bool:
    """Save a checked workspace view only if its input files stayed unchanged while it was built."""
    return _build_and_save(web, project)[1]


def get(web, project, response_view="full", check_freshness=None, while_running="build"):
    if while_running == "build" and _STATUS_POLL.get():
        while_running = "saved"
    memo = _REQUEST_MEMO.get()
    if memo is None:
        return _checked_workspace_view(web, project, response_view, check_freshness, while_running)
    key = (str(project.get("review_dir") or project.get("id")), response_view, check_freshness, while_running)
    if key not in memo:
        memo[key] = _packed(_checked_workspace_view(web, project, response_view, check_freshness, while_running))
    return _unpacked(memo[key])


class RoomScopeNotConfirmed(ValueError):
    """The draft load needs a current reviewer-confirmed room list."""


def _room_use_artifact(paths):
    return _read(paths["room_use"], room_use_resolution.empty_room_use_resolution())


def _room_scope_state(paths, input_set):
    if not input_set:
        return {"status": "not_available", "candidates": [], "candidate_fingerprint": "", "confirmation": None, "uses": {}}
    current = room_scope_confirmation.state(input_set, _read(paths["room_scope"], None), _room_use_artifact(paths))
    try:
        categories = room_use_resolution.load_taxonomy()["categories"]
        current["uses"] = {key: row["label"] for key, row in categories.items()}
    except ValueError:
        current["uses"] = {}
    return current


def _confirm_room_scope(paths, data):
    input_set = _read(paths["current_set"], {})
    if not input_set:
        raise ValueError("Resolve model inputs before confirming the room list.")
    stale = _stale_reasons(paths, input_set)
    if stale:
        raise ValueError("The draft model is out of date (" + ", ".join(stale) + " changed). Resolve model inputs again, then confirm the room list.")
    confirmation = room_scope_confirmation.confirm(input_set, _room_use_artifact(paths), data, ai_preliminary.now())
    _write(paths["room_scope"], confirmation)
    return confirmation


def _prepare_codex_handoff(web, project):
    """Write a local, source-linked request for the Codex development workflow."""
    paths = _paths(project)
    building = _read(paths["building"], {})
    if not building:
        raise ValueError("Analyse the PDF before preparing a local Codex handoff.")
    handoff = ai_preliminary.build_local_codex_handoff(
        project,
        building,
        _read(paths["vision"], {}),
        _read(paths["fusion"], {}),
        _sources(paths),
    )
    _write(paths["codex_handoff"], handoff)
    _write(paths["codex_response"], ai_preliminary.empty_local_codex_response(handoff))
    prior = _read(paths["run"], {})
    _write(paths["run"], {**prior, "schema_version": 1, "codex_handoff_fingerprint": handoff["handoff_fingerprint"],
                           "codex_handoff_prepared_at": ai_preliminary.now(), "codex_handoff_status": "awaiting_local_response"})
    return handoff


def _apply_codex_response(web, project):
    """Apply a Codex-written response only if it still matches the source handoff."""
    paths = _paths(project)
    handoff = _read(paths["codex_handoff"], {})
    response = _read(paths["codex_response"], {})
    if not handoff or not response:
        raise ValueError("Prepare a local Codex handoff before applying a response.")
    if handoff.get("source_fingerprints") != _sources(paths):
        raise ValueError("The local Codex handoff is stale because its source evidence changed. Prepare it again.")
    if response.get("handoff_fingerprint") != handoff.get("handoff_fingerprint"):
        raise ValueError("The local Codex response belongs to a different handoff. Prepare a new handoff and response template.")
    proposal = ai_preliminary.validate_placeholder_proposal(response.get("proposal"))
    prior = _read(paths["run"], {})
    _write(paths["run"], {**prior, "schema_version": 1, "status": "local_codex_response_ready", "source": "local_codex_placeholder",
                           "updated_at": ai_preliminary.now(), "manual_placeholder_entities": proposal["rooms"],
                           "manual_placeholder_proposal": proposal,
                           "local_room_inference_proposal": None,
                           "manual_placeholder_fingerprint": ai_preliminary.fingerprint(proposal),
                           "codex_handoff_status": "response_applied",
                           "previous_input_fingerprint": prior.get("input_fingerprint", "")})
    _rebuild_geometry_evidence(web, project)
    _resolve_room_uses(paths, persist=True)
    _resolve_ceiling_volumes(paths, persist=True)
    return proposal


def _phase1_input_fingerprint(input_set):
    """Envelope-only dependencies; changing equipment cannot stale an empty-room result."""
    return _compute_phase1_input_fingerprint(input_set)


def _compute_phase1_input_fingerprint(input_set):
    projected = ai_preliminary._base_room_load_input_set(input_set)
    material = projected["material"]
    return ai_preliminary.content_fingerprint({
        "rooms": material["hourly_load_model"].get("rooms", []),
        "weather": material.get("design_day_scenarios", {}),
        "floor_basis": projected.get("phase1_floor_basis", {}),
        "assumptions": projected.get("phase1_assumptions", []),
        "policy": material.get("preliminary_policy", {}),
        "safety": projected.get("safety_factor_resolution", {}),
    })


def _assemble(web, project, source="manual_placeholder"):
    with _one_computation():
        return _assemble_inputs(web, project, source)


def _with_certificate_glazing(paths, proposal, room_use):
    """A house's windows take the glass its NatHERS or BASIX certificate gives their room (P8 drawing task,
    ai.certificate_glazing); a window with its own U-value and SHGC keeps them. Without a certificate the draft uses
    the NatHERS default windows (ai.ai_preliminary)."""
    if (room_use or {}).get("dwelling_context", {}).get("is_dwelling") is not True:
        return proposal
    from ai import certificate_glazing, house_household
    from backend import autonomous_tasks_service
    certificates = autonomous_tasks_service.drawing_glazing_certificates(paths["root"])
    if not certificates:
        return proposal
    for opening in proposal.get("openings", []):
        if not isinstance(opening, dict) or (ai_preliminary._number(opening.get("u_value_w_m2k")) and ai_preliminary._number(opening.get("shgc"))):
            continue
        room = {"label": opening.get("owner_room_label", ""), "level": opening.get("owner_level_name", "")}
        glass = certificate_glazing.room_glass(certificates, room["label"], house_household.dwelling_of(room))
        if glass:
            opening.update(u_value_w_m2k=glass["u_value"], shgc=glass["shgc"], glazing_source=glass["source"],
                           glazing_basis="certificate",
                           assumptions=[*opening.get("assumptions", []), f"certificate_glazing_{glass['basis']}"])
    return proposal


def _with_certificate_constructions(paths, proposal, room_use):
    """Use labelled certificate insulation where an operator has not answered."""
    if (room_use or {}).get("dwelling_context", {}).get("is_dwelling") is not True:
        return proposal
    from ai import certificate_constructions
    certificates = certificate_constructions.read_job(paths["root"])
    for surface in proposal.get("surfaces", []):
        if not isinstance(surface, dict) or surface.get("physical_type") not in {"wall", "roof"}:
            continue
        if str(surface.get("construction_source") or "").startswith("Answered by the operators"):
            continue
        for certificate in certificates:
            kind = surface["physical_type"]
            entry = certificate.get(kind if kind == "wall" else "ceiling")
            if not entry:
                entry = certificate.get("roof") if kind == "roof" else None
            if not entry:
                continue
            description = entry["construction"]
            ceiling_r = 0
            if kind == "roof" and "ceiling" in certificate and entry is certificate["ceiling"]:
                description = certificate.get("roof_material") or description
                ceiling_r = entry["insulation_r"]
                roof_r = (certificate.get("roof") or {}).get("insulation_r", 0)
                insulation_r = roof_r
            else:
                insulation_r = entry["insulation_r"]
            source = (f"{certificate['certificate']} certificate p{certificate['page']}: {entry['excerpt']}; "
                      f"{'Roof material ' if kind == 'roof' else ''}{description}")
            if kind == "roof" and ceiling_r and certificate.get("roof"):
                source += f"; {certificate['roof']['excerpt']}"
            try:
                u_value = certificate_constructions.u_value(kind, description, insulation_r, ceiling_r)
            except ValueError:
                continue
            surface.update(u_value_w_m2k=u_value,
                           construction_id=f"certificate-{kind}", construction_source=source,
                           construction_description=description)
            break
    return proposal


def _assemble_inputs(web, project, source):
    paths = _paths(project)
    answers_at_start = _person_answers_signature(paths)
    building, vision = _read(paths["building"], {}), _read(paths["vision"], {})
    if not building:
        raise ValueError("Analyse the PDF before assembling an AI preliminary model.")
    # A job saved before separate same-named rooms were told apart ("Ensuite" in three parts) is migrated first, and
    # its geometry evidence rebuilt for the new room identities, so the model gets one room per separate room.
    from backend import reviewer_room_geometry_service
    if reviewer_room_geometry_service.split_repeated_room_traces(paths["root"]):
        _rebuild_geometry_evidence(web, project)
    # Use the same current skill findings that feed room-use resolution.
    # Previously assembly kept the base detector's shorter room list, so
    # newly inferred enclosed spaces could be classified but never get into
    # the room-by-room Phase 1 proposal.
    proposal = _proposal_for_resolution(paths)
    room_use = _resolve_room_uses(paths, persist=True)
    geometry = _preliminary_geometry(paths)
    ceiling_artifact = _resolve_ceiling_volumes(paths, persist=True)
    internal_gains_artifact = _resolve_internal_gains(paths, persist=True)
    airflow_artifact = _resolve_airflow(paths, persist=True)
    ahu_artifact = ahu_resolution.validate(_read(paths["ahu_resolution"], ahu_resolution.empty_ahu_resolution()))
    plant_artifact = plant_resolution.validate(_read(paths["plant_resolution"], plant_resolution.empty_plant_resolution()))
    safety_path = paths["safety_factor_resolution"]
    if safety_path.exists():
        before = _read(safety_path, safety_factor_resolution.empty_safety_factor_resolution())
        safety_artifact, refreshed = safety_factor_resolution.refresh_fallback(before)
        if refreshed:
            _write(safety_path, safety_artifact)
            productization.record_change_if_fingerprint_changed(paths["root"], action="safety_factor_fallback_updated", target=safety_path.name, previous_fingerprint=safety_factor_resolution.fingerprint(before), new_fingerprint=safety_artifact["fingerprint"], affected_ids=["cooling", "heating"])
    else:
        safety_artifact = safety_factor_resolution.resolve({}, pack_fingerprint=ai_preliminary.fingerprint(ai_preliminary.load_pack()))
        _write(safety_path, safety_artifact)
        productization.record_change_if_fingerprint_changed(paths["root"], action="safety_factor_resolution_automatically_resolved", target=safety_path.name, previous_fingerprint="", new_fingerprint=safety_artifact["fingerprint"], affected_ids=["cooling", "heating"])
    resolution = _resolve_from_packs(paths, project)
    # _resolve_from_packs rebuilds these artifacts. Use their persisted latest
    # versions when materializing the input set so the dependency fingerprints
    # recorded in that set match the current project state exactly.
    room_use = _read(paths["room_use"], room_use)
    ceiling_artifact = _read(paths["ceiling_volume"], ceiling_artifact)
    internal_gains_artifact = _read(paths["internal_gains"], internal_gains_artifact)
    airflow_artifact = _read(paths["airflow"], airflow_artifact)
    geometry = _preliminary_geometry(paths)
    proposal = _prepare_preliminary_proposal(paths, proposal, room_use, geometry)
    proposal = _with_certificate_glazing(paths, proposal, room_use)
    proposal = _with_certificate_constructions(paths, proposal, room_use)
    from backend import need_answers_service
    input_set = ai_preliminary.assemble(
        building, vision, source_fingerprints=_sources_unless_answered_meanwhile(paths, answers_at_start),
        preliminary_proposal=proposal,
        value_resolution=resolution, research_cache=validate_cache(_read(paths["research_cache"], empty_research_cache())),
        site_location=_read(paths["site_location"], {}),
        site_design_weather=_read(paths["site_design_weather"], {}),
        weather_location=weather_pick_service.effective(paths["root"])[0],
        weather_note=weather_pick_service.effective(paths["root"])[1],
        room_use_resolution=room_use,
        geometry_resolution=geometry,
        ceiling_volume_resolution=ceiling_artifact,
        internal_gains_resolution=internal_gains_artifact,
        airflow_resolution=airflow_artifact,
        ahu_resolution=ahu_artifact,
        plant_resolution=plant_artifact,
        process_exhaust=need_answers_service.process_exhaust(paths["root"]),
        # The operators' imported design-temperature table (kept outside the repo): a confirmed site's design days.
        design_weather_table=design_weather.load_table(), monthly_climate_table=design_weather.load_monthly_table(),
        # The consolidated real-PDF workflow must not turn a missing measured
        # room area into an 80/100 m2 profile assumption.  Older direct
        # preview callers retain their explicit legacy fallback behavior.
        allow_area_fallbacks=False,
    )
    input_set["safety_factor_resolution"] = safety_artifact
    input_set["run_source"] = source
    input_set["phase1_floor_basis"] = _floor_basis(_read(paths["root"] / "ai_input.json", {}))
    input_set["phase1_input_fingerprint"] = _phase1_input_fingerprint(input_set)
    _write(paths["sets"] / f"{input_set['input_fingerprint']}.json", input_set)
    _write(paths["current_set"], input_set)
    model = {
        "schema_version": 1, "status": "draft", "label": input_set["label"],
        "input_fingerprint": input_set["input_fingerprint"], "topology": input_set["material"]["hourly_load_model"],
        "materialized_fields": input_set["materialized_fields"], "exclusions": input_set["exclusions"],
        "review_queue": input_set["review_queue"], "pack": input_set["pack"],
        "surface_summary": input_set.get("surface_summary", {}), "excluded_spaces": input_set.get("excluded_spaces", []),
        "value_resolution": input_set.get("value_resolution", {}),
        "geometry_resolution": input_set.get("geometry_resolution", {}),
        "ceiling_volume_resolution": input_set.get("ceiling_volume_resolution", {}),
        "internal_gains_resolution": input_set.get("internal_gains_resolution", {}),
        "airflow_resolution": input_set.get("airflow_resolution", {}),
        "ahu_resolution": input_set.get("ahu_resolution", {}),
        "plant_resolution": input_set.get("plant_resolution", {}),
        "safety_factor_resolution": input_set.get("safety_factor_resolution", {}),
        "dependency_fingerprints": input_set["dependency_fingerprints"],
    }
    _write(paths["model"], model)
    _write(paths["run"], {"schema_version": 1, "status": "assembled", "source": source, "finished_at": ai_preliminary.now(),
                           "input_fingerprint": input_set["input_fingerprint"], "provider_payload_stored": False,
                           # _write merges this status update into the existing run
                           # record. Keep the original AI/manual proposal fields
                           # intact so recalculating dependencies does not make
                           # the just-assembled input set immediately stale.
                           "assembled_proposal_fingerprint": ai_preliminary.fingerprint(input_set.get("proposal", {})),
                           "assumptions": input_set["materialized_fields"], "unresolved_components": input_set["exclusions"]})
    return input_set


def _room_hours_store_path(paths, scope):
    # A zip, not .json: the job folder's JSON files are its saved state (job_files.signature). Compressed, a 16-room
    # house's 221 room-days take about 19 MB instead of 255 MB (Turramurra, 19 Dec 2026).
    return paths["root"] / f"room_hours_{scope}.zip"


class _SavedRoomHours:
    """The last calculation's room results, read from the job's zip only for the rooms asked for."""

    def __init__(self, path):
        import zipfile
        try:
            self._zip = zipfile.ZipFile(path) if path.exists() else None
        except (OSError, zipfile.BadZipFile):
            self._zip = None

    def get(self, key):
        if self._zip is None:
            return None
        try:
            return self._zip.read(f"{key}.json").decode("utf-8")
        except (KeyError, OSError, ValueError, UnicodeDecodeError):
            return None

    def close(self):
        if self._zip is not None:
            self._zip.close()


def _room_hours_store(paths, scope):
    """Each room's hours from the last calculation, reused for rooms whose inputs haven't changed (ai/hourly_loads
    RoomStore). An unreadable file only means every room is worked out again."""
    from ai.hourly_loads import RoomStore
    saved = _SavedRoomHours(_room_hours_store_path(paths, scope))
    store = RoomStore(saved)
    store.file = saved
    return store


def _save_room_hours_store(paths, scope, store):
    import zipfile
    path = _room_hours_store_path(paths, scope)
    staged = path.with_name(path.name + ".tmp")
    try:
        with zipfile.ZipFile(staged, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=1) as archive:
            for key, text in store.saved().items():
                archive.writestr(f"{key}.json", text)
        store.file.close()
        staged.replace(path)
    except OSError:
        store.file.close()
        staged.unlink(missing_ok=True)


def _calculate(web, project, scope="full", persist=True):
    with _one_computation():
        return _calculate_load(web, project, scope, persist)


def _attach_house_window_coverage(paths, report):
    """Keep unmatched drawing windows visible in every new house draft report."""
    room_use = _read(paths["room_use"], {})
    if (room_use.get("dwelling_context") or {}).get("is_dwelling") is not True:
        return
    window_state = _read(paths["root"] / "house_windows.json", {})
    scheduled = int(window_state.get("windows_in_schedule") or 0)
    placed = len(window_state.get("placed") or [])
    assigned = len(window_state.get("assigned_without_wall") or [])
    unplaced = len(window_state.get("unplaced") or [])
    status = window_state.get("coverage_status") or "unresolved"
    # Windows found in rooms that aren't cooled (an ensuite, the laundry) are left out of the load on purpose.
    # Counted by mark: one window read on several sheets is one window (a reused mark undercounts, the safe side).
    from ai.house_windows import normalized_mark
    # A mark also placed on a cooled room's wall (another sheet) is already counted there (Codex review, 13 Dec 2026).
    on_walls = {normalized_mark(row.get("mark", "")) for row in window_state.get("placed") or [] if isinstance(row, dict)}
    not_cooled = len({normalized_mark(row.get("mark", "")) for row in window_state.get("in_rooms_not_cooled") or []
                      if isinstance(row, dict)} - on_walls - {""})
    report["glazing_coverage"] = {"status": status, "scheduled": scheduled,
                                  "placed": placed, "assigned_without_wall": assigned, "unplaced": unplaced,
                                  **({"in_rooms_not_cooled": not_cooled} if not_cooled else {})}
    if status != "placed":
        message = (f"Glazing coverage is incomplete: {scheduled} scheduled windows, {placed} placed on walls, "
                   f"{assigned} assigned to rooms without wall outlines, {unplaced} placement issues. "
                   "The reported load is an included-scope subtotal.")
        report.setdefault("warnings", []).append(message)
        report.setdefault("known_exclusions", []).append({"component_type": "glazing and solar",
            "component": "unmatched scheduled windows", "reason": message})


def _calculate_load(web, project, scope, persist):
    paths = _paths(project)
    input_set = _read(paths["current_set"], {})
    if not input_set:
        raise ValueError("Assemble an AI preliminary model before calculating.")
    stale = _stale_reasons(paths, input_set)
    if scope != "phase1_base_room":
        proposal = _proposal_for_resolution(paths)
        coverage = proposal["equipment_catalogue_coverage"]
        saved_coverage = input_set.get("proposal", {}).get("equipment_catalogue_coverage", {})
        if saved_coverage.get("source_hash") != coverage["source_hash"]:
            stale.append("equipment catalogue or applicability evidence")
    if stale:
        raise ValueError("AI preliminary inputs are stale because " + ", ".join(stale) + " changed. Assemble again before calculating.")
    required = {
        "project inputs": paths["root"] / "design_requirements.json",
        "schedule library": paths["root"] / "schedule_library.json",
        "design-day weather": paths["root"] / "design_day_scenarios.json",
        "hourly load model": paths["root"] / "hourly_load_model.json",
    }
    missing = [label for label, path in required.items() if not path.exists()]
    if missing:
        details = _read(paths["root"] / "model_input_resolution.json", {}).get("artifact_errors", {})
        artifact_keys = {"project inputs": "design_requirements", "schedule library": "schedule_library",
                         "design-day weather": "design_day_scenarios", "hourly load model": "hourly_load_model"}
        explained = [f"{label}: {details[artifact_keys[label]]}" for label in missing
                     if details.get(artifact_keys[label])]
        message = "Cannot calculate the preliminary load yet. Missing required artifacts: " + ", ".join(missing)
        if explained:
            message += ". Validation details: " + "; ".join(explained)
        raise ValueError(message + ".")
    candidates = []
    if scope == "phase1_base_room":
        candidates = room_scope_confirmation.candidates(input_set, _room_use_artifact(paths))
        has_calculable_room = any(row["status"] == "calculated" and row.get("area_m2") is not None
                                  for row in candidates)
        if has_calculable_room:
            rows = [{"key": row["key"], "include": row["status"] == "calculated" and row.get("area_m2") is not None,
                     "reason": "AI did not resolve a supported room use or area; excluded from this subtotal."
                     if row["status"] != "calculated" or row.get("area_m2") is None else ""}
                    for row in candidates]
            try:
                _confirm_room_scope(paths, {"reviewer": "AI Phase 1 scope resolver", "rows": rows,
                                            "candidate_fingerprint": room_scope_confirmation.candidate_fingerprint(candidates),
                                            "note": "Automatically included resolved rooms with areas; unresolved candidates remain listed as exceptions."})
            except ValueError as error:
                raise RoomScopeNotConfirmed(str(error)) from error
        if has_calculable_room:
            try:
                confirmed_set, confirmed_rooms, confirmation_summary = room_scope_confirmation.apply(
                    input_set, _read(paths["room_scope"], None), _room_use_artifact(paths))
            except ValueError as error:
                raise RoomScopeNotConfirmed(str(error)) from error
        else:
            confirmed_set, confirmed_rooms = input_set, []
            confirmation_summary = {"reviewer": "AI Phase 1 scope resolver", "confirmed_at": ai_preliminary.now(),
                                    "note": "No rooms had both a resolved use and area; see the room exceptions."}
    else:
        try:
            confirmed_set, confirmed_rooms, confirmation_summary = room_scope_confirmation.apply(
                input_set, _read(paths["room_scope"], None), _room_use_artifact(paths))
        except ValueError as error:
            raise RoomScopeNotConfirmed(str(error)) from error
    policy_artifact = _read(paths["safety_factor_resolution"], safety_factor_resolution.empty_safety_factor_resolution())
    policy = safety_factor_resolution.policy_for(policy_artifact, "cooling", preliminary=True)
    store = _room_hours_store(paths, scope)
    try:
        report = ai_preliminary.calculate(confirmed_set, safety_factor_policy=policy, scope=scope, room_store=store)
        _save_room_hours_store(paths, scope, store)
    finally:
        store.file.close()
    _attach_house_window_coverage(paths, report)
    if scope != "phase1_base_room":
        report["equipment_source_hash"] = coverage["source_hash"]
        report["equipment_catalogue_hash"] = coverage["catalogue_hash"]
        report["equipment_coverage"] = coverage
        report["equipment_coverage_incomplete"] = not coverage["coverage_complete"]
        summary = coverage["summary"]
        estimated = summary["typical"] + summary["generic"]
        if estimated:
            report["label"] = (str(report.get("label", "Draft room load"))
                               + f" — {summary['typical']} typical and {summary['generic']} generic equipment values")
        report.setdefault("unresolved_room_inputs", []).extend(
            {"room_name": row.get("room"), "component_type": "equipment", "component": row["name"],
             "component_id": row["id"], "reason": row["note"]}
            for row in coverage["records"] if row["status"] in {"no_value", "no_room"})
    report["confirmed_rooms"] = confirmed_rooms
    report["room_scope_confirmation"] = confirmation_summary
    # Each model room's room-list identity: report rooms are named by label, which another level can share.
    report["room_identities"] = {str(room["room_id"]): str(room["source_room_id"])
                                 for room in ((confirmed_set.get("material") or {}).get("hourly_load_model") or {}).get("rooms", [])
                                 if isinstance(room, dict) and room.get("room_id") and room.get("source_room_id")}
    from backend import room_join_service
    report["room_joins"] = [{key: row[key] for key in ("id", "name", "level", "member_ids", "primary_id")}
                            for row in room_join_service.read(paths["root"])]
    if scope == "phase1_base_room":
        report["phase1_input_fingerprint"] = _phase1_input_fingerprint(input_set)
        _phase1_coverage(report, candidates, confirmed_set)
    # Provenance is attached at render time; it does not change any hourly
    # load value or reviewed artifact.
    try:
        from ai import model_input_resolution as shared_resolution
        register_path = paths["root"] / "model_input_resolution.json"
        register = _read(register_path, _read(paths["value_resolution"], {"records": []}))
        report["provenance"] = shared_resolution.build_report_provenance(report, register)
    except (OSError, TypeError, ValueError):
        report["provenance"] = {"schema_version": 1, "register_fingerprint": "", "by_component_id": {}, "governing_components": []}
    if scope == "phase1_base_room":
        from backend.job_runner import read_json
        saved_checks = read_json(paths["root"] / "phase1_supervisor_job.json")
        checks = [{key: row.get(key) for key in ("message", "room", "pages", "attempts", "blocking")}
                  for row in saved_checks.get("exceptions", [])]
        # Only a check with no value behind it holds Phase 1 back (no cooled room has a result at all); the others are
        # labelled assumptions of the result: a fallback was used or a drawing check wasn't answered (2026-11-03).
        report["supervisor_exceptions"] = [row for row in checks if row.get("blocking")]
        report["supervisor_assumptions"] = [row for row in checks if not row.get("blocking")]
        report["supervisor_spend"] = saved_checks.get("spend", {})
        report["supervisor_fingerprint"] = saved_checks.get("result_fingerprint", "")
        if checks:
            report.setdefault("warnings", []).extend(row["message"] for row in checks)
        if report["supervisor_exceptions"]:
            report.setdefault("phase1_coverage", {})["complete"] = False
    if persist and scope != "phase1_base_room":
        from backend.thermal_audit_service import build_elements
        _write(paths["thermal_audit_elements"], build_elements(report))
    _slim_report(report)
    report["room_peaks"] = _room_peaks(report)
    if persist:
        _write(paths["base_report"] if scope == "phase1_base_room" else paths["report"], report)
    return report


# The load reports run to hundreds of megabytes on a large house (set 16, 2026-11-07: 423 MB), so they are written
# without indenting.
COMPACT_FILES = {"hourly_ai_preliminary_load_report.json", "phase1_base_room_load_report.json", "thermal_audit_elements.json"}
# Each hour of each month repeated every wall's and window's whole description; only the kW figures change by the hour.
SLIMMED_COMPONENTS = ("envelope", "solar", "glazing_conduction", "glazing_solar")
SLIMMED_FIELDS = ("inputs", "input_rows", "formula")


def _slim_report(report):
    """Keep the wall and window workings on the design day and the peak's own month; the other months keep every kW
    figure. Fresh air, leakage, people, lights and equipment keep their workings everywhere (the air-handling step and
    the "still assumed" list read them). Set 16's report fell from 244 to about 40 MB of data."""
    scenarios = [row for row in report.get("scenario_results") or [] if isinstance(row, dict)]
    keep = {(report.get("included_scope_peak") or {}).get("scenario_id")} | ({scenarios[0].get("scenario_id")} if scenarios else set())
    for scenario in scenarios:
        if scenario.get("scenario_id") in keep:
            continue
        for level in ("rooms", "zones", "floors"):
            for entity in scenario.get(level) or []:
                for hour in (entity.get("hours") or []) if isinstance(entity, dict) else []:
                    components = hour.get("components") if isinstance(hour, dict) else None
                    if not isinstance(components, dict):
                        continue
                    # A trimmed copy: the room's peak can hold the very same component, and it keeps its workings.
                    hour["components"] = {name: ({key: value for key, value in component.items() if key not in SLIMMED_FIELDS}
                                                 if name in SLIMMED_COMPONENTS and isinstance(component, dict) else component)
                                          for name, component in components.items()}
        scenario["workings"] = "Wall and window workings are kept on the design day and the peak month only; every kW figure is kept."
    report["workings_kept_for"] = sorted(item for item in keep if item)
    return report


def _outlines_by_page(records):
    """{page: [(room_id, polygon)]} of the current room outlines, to tell which walls run along another room."""
    from shapely.geometry import Polygon
    result = {}
    for row in records or []:
        points = row.get("points_image_px") if isinstance(row, dict) else None
        if isinstance(points, list) and len(points) >= 4:
            polygon = Polygon(points)
            if polygon.is_valid and polygon.area > 0:
                result.setdefault(row.get("page"), []).append((str(row.get("room_id") or ""), polygon))
    return result


def _edges_along_other_rooms(part, indices, outlines_by_page, mm_per_px, reach_mm=600):
    """The wall indices whose middle lies inside another room's outline or within reach_mm of it (a shared partition
    is drawn as two outlines a wall's thickness apart)."""
    from shapely.geometry import Point
    points = part.get("points_image_px") or []
    others = [polygon for room_id, polygon in outlines_by_page.get(part.get("page"), [])
              if room_id != str(part.get("room_id") or "")]
    if not others or not mm_per_px or not indices:
        return set()
    reach = reach_mm / mm_per_px
    result = set()
    for index in indices:
        if type(index) is not int or index >= len(points) - 1:
            continue
        middle = Point((points[index][0] + points[index + 1][0]) / 2, (points[index][1] + points[index + 1][1]) / 2)
        if any(polygon.contains(middle) or polygon.exterior.distance(middle) <= reach for polygon in others):
            result.add(index)
    return result


def _edge_neighbours(part, indices, outlines_by_page, mm_per_px, reach_mm=600):
    """{wall index: room_id} of the nearest other traced room each wall runs along (as _edges_along_other_rooms)."""
    from shapely.geometry import Point
    points = part.get("points_image_px") or []
    others = [(room_id, polygon) for room_id, polygon in outlines_by_page.get(part.get("page"), [])
              if room_id != str(part.get("room_id") or "")]
    if not others or not mm_per_px:
        return {}
    reach = reach_mm / mm_per_px
    result = {}
    for index in indices:
        if type(index) is not int or index >= len(points) - 1:
            continue
        middle = Point((points[index][0] + points[index + 1][0]) / 2, (points[index][1] + points[index + 1][1]) / 2)
        nearest = min(((0.0 if polygon.contains(middle) else polygon.exterior.distance(middle), room_id)
                       for room_id, polygon in others), default=None)
        if nearest and nearest[0] <= reach:
            result[index] = nearest[1]
    return result


def _house_context(paths, room_use, trace_records):
    """In a dwelling: the room uses by room_id and what lies under each upper-floor trace; None for a shop."""
    if not ((room_use or {}).get("dwelling_context") or {}).get("is_dwelling") is True:
        return None
    rooms = {str(row.get("room_id")): {"label": row.get("original_label") or row.get("label", ""),
                                        "category": row.get("taxonomy_id", ""), "scope": row.get("space_scope", "")}
             for row in (room_use or {}).get("records", []) if isinstance(row, dict) and row.get("room_id")}
    from ai import house_envelope
    ranks = [rank for rank in (house_envelope.level_rank(row.get("level_name")) for row in trace_records) if rank is not None]
    levels = _house_floor_bases(paths, trace_records, rooms)
    # Every level the drawings name a room on (traced or not), highest first: what is over a room follows from it.
    level_names = {}
    for row in [*trace_records, *((room_use or {}).get("records") or [])]:
        if not isinstance(row, dict):
            continue
        rank = house_envelope.level_rank(row.get("level_name"))
        if rank is not None:
            level_names.setdefault(rank, str(row.get("level_name")))
    return {"rooms": rooms, "floors": levels.get("floors", {}), "roofs": levels.get("roofs", {}),
            "levels": level_names, "roof_plan_pages": _roof_plan_pages(paths),
            **({"lowest_rank": min(ranks)} if ranks else {})}


def _roof_plan_pages(paths):
    """Pages the page reading calls a roof plan: cited for the top level's roof."""
    pages = []
    for number, page in (_read(paths["root"] / "page_inventory.json", {}).get("pages") or {}).items():
        if (isinstance(page, dict) and str(number).isdigit()
                and re.search(r"\broof\s+plan\b", f"{page.get('title', '')} {page.get('level', '')}", re.I)):
            pages.append(int(number))
    return sorted(pages)


# The component of the labelled assumption a house room gets when what is over it couldn't be worked out from the plans
# (phase1_supervisor_service turns it into a gap to check).
HOUSE_ROOF_NOT_LINED_UP = "roof — not lined up with the plan above"


def _house_level_roof(house, room, area_only=False, why=""):
    """What is over a house room when its plan couldn't be stacked under the level above (or it has no outline), from
    the level order alone; None when the room's level isn't named. In the shape _house_roof_surfaces takes.

    User rule (2026-11-18, Turramurra): in a house the top storey is under the roof, a lower storey under the
    air-conditioned storey above it, and a basement under the ground floor; a house is never asked what is "above the
    tenancy". A part of a lower room with the roof directly over it (a single-storey wing) is found only by matching
    the plans (_house_floor_bases), so until then it is named in the labelled assumption."""
    from ai import house_envelope
    levels = (house or {}).get("levels") or {}
    rank = house_envelope.level_rank(room.get("level_name"))
    if rank is None or not levels:
        return None
    level = room.get("level_name") or "This level"
    roof_pages = (house or {}).get("roof_plan_pages") or []
    roof_ref = f" (roof plan, p. {', '.join(map(str, roof_pages))})" if roof_pages else ""
    higher = sorted(value for value in levels if value > rank)
    if not higher:
        reason = (f"{level} is the house's top level: the roof is over it{roof_ref}." if len(levels) > 1 else
                  f"{level} is the house's only level: the roof is over it{roof_ref}.")
        return {"parts": [{"below": "open", "fraction": 1.0, "rooms": []}], "method": "", "reason": reason,
                "level_rule": "top_level"}
    above = levels[higher[0]]
    why = why or (f"{room.get('label') or 'This room'} was found by its area only (no outline), so it can't be laid over the "
           f"{above} plan" if area_only else
           f"this plan couldn't be lined up with the {above} plan (no stair or lift traced on both, and too few dimension "
           "figures or grid letters printed at the same places on both sheets)")
    roof_plan = f" (roof plan p. {', '.join(map(str, roof_pages))})" if roof_pages else ""
    reason = (f"Under the {above} (the house's next level up) — {why}. Whether part of it is single-storey with the "
              f"roof directly over it{roof_plan} isn't known, so it is taken as under the {above}'s air-conditioned "
              f"rooms, at the same temperature, so no heat flows (labelled assumption: a lower storey sits under the "
              f"storey above).")
    return {"parts": [{"below": "cooled", "fraction": 1.0, "rooms": [f"the {above}"], "reason": reason}],
            "method": "", "level_above": above, "level_rule": "under_level_above"}


def _house_floor_bases(paths, records, rooms):
    """{"floors": {trace_id: {"kind": "ground" | "split" | "assumed_cooled", "reason", "parts"}},
        "roofs": {trace_id: {"parts", "method", "level_above", "reason"}}}.

    The lowest traced level sits on the ground. Each level's plan is lined up with the level below by the stairs or
    lift traced on both, else by the dimension text and grid letters the two sheets print at the same places
    (house_envelope.plan_text_registration). An upper room's floor is then split by the rooms under it, and a lower
    room's top by what of the level above is over it: its rooms, a balcony or void, its untraced floor (stair, hall),
    or nothing of it at all, where the roof is directly over the room (user decision 2026-11-18: the roof plan's
    single-storey parts get a roof). A room whose plan can't be lined up gets no entry and keeps the labelled
    level-order assumption (_house_level_roof).
    """
    from ai import house_envelope
    traced = []
    for row in records:
        rank = house_envelope.level_rank(row.get("level_name"))
        mm_per_px = ai_preliminary._number((row.get("calibration") or {}).get("mm_per_px"))
        points = row.get("points_image_px") or []
        if rank is None or not mm_per_px or len(points) < 4:
            continue
        use = rooms.get(str(row.get("room_id")), {})
        traced.append({"trace_id": row.get("trace_id"), "page": row.get("page"), "rank": rank, "mm_per_px": mm_per_px,
                       "level": row.get("level_name", ""), "label": use.get("label") or row.get("room_label", ""),
                       "category": use.get("category", ""), "scope": use.get("scope", ""),
                       "points_px": [[float(x), float(y)] for x, y in points],
                       "points_mm": [[x * mm_per_px, y * mm_per_px] for x, y in points]})
    ranks = sorted({row["rank"] for row in traced})
    if len(ranks) < 2:
        return {}
    registrations = {}

    def level_rows(rank):
        """A level's traced rooms on its main plan sheet (the page holding most of them)."""
        rows = [row for row in traced if row["rank"] == rank]
        pages = [row["page"] for row in rows]
        main = max(set(pages), key=pages.count) if pages else None
        return [row for row in rows if row["page"] == main]

    def registration(upper_rank, lower_rank):
        """{"move": f(upper row) -> its points in the lower plan's mm frame, "evidence"} or None."""
        key = (upper_rank, lower_rank)
        if key not in registrations:
            upper, lower = level_rows(upper_rank), level_rows(lower_rank)
            registrations[key] = None
            if upper and lower and upper[0]["page"] != lower[0]["page"]:
                stacked = house_envelope.stacked_offset(upper, lower)
                if stacked:
                    dx, dy, evidence = stacked
                    registrations[key] = {"move": lambda row, dx=dx, dy=dy: [[x + dx, y + dy] for x, y in row["points_mm"]],
                                          "evidence": evidence}
                else:
                    registrations[key] = _plan_text_registration(paths, upper[0]["page"], lower[0]["page"],
                                                                 lower[0]["mm_per_px"])
        return registrations[key]

    result = {}
    for room in traced:
        if room["rank"] == ranks[0]:
            result[room["trace_id"]] = {"kind": "ground", "reason": (
                f"{room['level'] or 'The lowest level'} is the house's lowest level: its floor sits on the ground, and a "
                "slab on the ground adds no cooling load (Phase 1 rule, 2026-10-15).")}
            continue
        below = max(rank for rank in ranks if rank < room["rank"])
        lower = level_rows(below)
        level_below = lower[0]["level"] if lower else "the level below"
        match = registration(room["rank"], below) if room["page"] == (level_rows(room["rank"]) or [{}])[0].get("page") else None
        if not match:
            result[room["trace_id"]] = {"kind": "assumed_cooled", "reason": (
                f"This plan couldn't be matched to the {level_below} plan (no stair or lift traced on both, and no "
                "dimension text the two share): taken as over air-conditioned rooms, the most likely case for a house "
                "(labelled assumption).")}
            continue
        result[room["trace_id"]] = {"kind": "split", "level_below": level_below, "method": match["evidence"],
                                    "parts": house_envelope.floor_split(match["move"](room), lower)}
    # What is over each room: the top level has the roof; a lower room is under the level above where that level's
    # floor (its traced rooms, the gaps between them closed) is over it, and under the roof elsewhere.
    roofs, coverages = {}, {}
    roof_note = _roof_plan_note(paths)
    for room in traced:
        if room["rank"] == ranks[-1]:
            roofs[room["trace_id"]] = {"parts": [{"below": "open", "fraction": 1.0, "rooms": []}], "method": "",
                                       "reason": f"{room['level'] or 'The top level'} is the house's top level: the roof is over it."
                                                 + (f" {roof_note}" if roof_note else "")}
            continue
        above = min(rank for rank in ranks if rank > room["rank"])
        own_sheet = (level_rows(room["rank"]) or [{}])[0].get("page")
        if room["page"] != own_sheet:
            roofs[room["trace_id"]] = {"unmatched": (
                f"its outline was traced on plan page {room['page']}, not on the {room['level'] or 'its level'}'s plan "
                f"(page {own_sheet}), so it can't be laid over the plan above")}
            continue
        match = registration(above, room["rank"])
        if not match:
            continue                       # can't tell what's over it: the labelled level-order assumption applies
        upper = [{**row, "points_mm": match["move"](row)} for row in level_rows(above)]
        level_above = upper[0]["level"] if upper else ""
        footprint = house_envelope.upper_footprint(upper)
        if footprint is None:
            continue
        coverage = coverages.setdefault(above, _level_coverage(paths, level_above, footprint.area / 1e6))
        if coverage:
            roofs[room["trace_id"]] = {"unmatched": coverage}
            continue
        roofs[room["trace_id"]] = {"parts": _above_parts(house_envelope.above_split(room["points_mm"], upper, footprint),
                                                         level_above, match["evidence"], roof_note),
                                   "method": match["evidence"], "level_above": level_above}
    return {"floors": result, "roofs": roofs}


# The level above's traced rooms must cover this share of its floor before the floor outside them is taken as roof.
MIN_UPPER_COVERAGE = 0.8


def _level_floor_area(paths, level_name):
    """(m², where from) for a level's whole floor: the floor area the drawings print for it ("First floor area 177.76
    m²", read by the page reading), else the sum of its rooms' areas; (None, "") when neither is known."""
    level = " ".join(str(level_name or "").casefold().split())
    if level:
        pattern = re.compile(re.escape(level).replace(r"\ ", r"\s+") + r"\s+(?:area|gfa)\s*[:=]?\s*([\d,]+(?:\.\d+)?)\s*m", re.I)
        pages = _read(paths["root"] / "page_inventory.json", {}).get("pages") or {}
        for number, page in sorted(pages.items(), key=lambda item: int(item[0]) if str(item[0]).isdigit() else 0):
            for row in (page or {}).get("information") or [] if isinstance(page, dict) else []:
                found = pattern.search(str((row or {}).get("what") or "")) if isinstance(row, dict) else None
                if found:
                    return float(found.group(1).replace(",", "")), f"printed on p. {number}"
    try:
        from backend import reviewer_room_geometry_service
        areas = reviewer_room_geometry_service.current_traced_areas(paths["root"]).values()
    except (OSError, ValueError, TypeError, KeyError):
        return None, ""
    total = sum(float(row["area_m2"]) for row in areas if isinstance(row.get("area_m2"), (int, float))
                and " ".join(str(row.get("level_name") or "").casefold().split()) == level)
    return (total, "the sum of its rooms' areas") if total else (None, "")


def _level_coverage(paths, level_name, footprint_m2):
    """"" when the level's traced rooms cover enough of its floor to tell where the roof is over the level below;
    otherwise why not (said in the labelled assumption and the Phase 1 gap)."""
    floor_m2, where = _level_floor_area(paths, level_name)
    if not floor_m2 or footprint_m2 >= MIN_UPPER_COVERAGE * floor_m2:
        return ""
    return (f"the {level_name} plan's traced rooms cover only {footprint_m2:.0f} m² of its {floor_m2:.0f} m² floor "
            f"({where}), so where that floor ends and the roof is directly over this room isn't known")


def _above_parts(split, level_above, evidence, roof_note):
    """house_envelope.above_split rows in the shape _house_roof_surfaces takes, each with its cited reason."""
    method = f" Lined up with the {level_above} plan by {evidence}." if evidence else ""
    roof_cite = f" {roof_note}" if roof_note else ""
    parts = []
    for row in split:
        names = ", ".join(row["rooms"])
        over = row["over"]
        if over == "roof":
            parts.append({"below": "open", "fraction": row["fraction"], "rooms": [], "reason": (
                f"No part of the {level_above} is over this part of the room (a single-storey part): the roof is "
                f"directly over it.{method}{roof_cite}")})
        elif over == "outdoor":
            parts.append({"below": "outdoor", "fraction": row["fraction"], "rooms": row["rooms"], "reason": (
                f"Under {names} (outdoors, a balcony or deck above): the slab over it is exposed like a roof.{method}{roof_cite}")})
        elif over == "void":
            parts.append({"below": "open", "key": "void", "fraction": row["fraction"], "rooms": row["rooms"], "reason": (
                f"Under the {names} of the {level_above}: the room is open to the roof over that void, so the roof "
                f"counts as this part's top.{method}")})
        elif over == "upper_untraced":
            parts.append({"below": "cooled", "key": "untraced", "fraction": row["fraction"], "rooms": [f"the {level_above}"], "reason": (
                f"Under the {level_above}'s floor where no room of it is traced (a stair, hall or landing inside its "
                f"outline): taken as part of the air-conditioned storey, so no heat flows (labelled assumption).{method}")})
        else:
            parts.append({"below": over, "fraction": row["fraction"], "rooms": row["rooms"]})
    return parts


def _roof_plan_note(paths):
    """A citation of the roof plan's own notes ("concrete roof below; balcony below"), or ""."""
    pages = _roof_plan_pages(paths)
    if not pages:
        return ""
    inventory = (_read(paths["root"] / "page_inventory.json", {}).get("pages") or {}).get(str(pages[0])) or {}
    what = next((str(row.get("what") or "") for row in inventory.get("information") or []
                 if isinstance(row, dict) and row.get("kind") == "room_geometry"), "")
    return f"Roof plan p. {pages[0]}" + (f": “{what[:220]}”." if what else ".")


_DERIVED_MEMO = {}
_DERIVED_MEMO_LOCK = threading.Lock()


def _derived(path, compute):
    """compute(parsed JSON) for a saved file, worked out once per saved version (size, mtime, inode). For small values
    taken from big files: a room join read the 87 MB vector_geometry.json 30 times for each page's image size, and the
    3.7 MB ai_input.json 45 times for the PDF's path (Turramurra copy, 40–67 s a join; practice run 2026-11-28)."""
    path = Path(path)
    try:
        stat = path.stat()
    except OSError:
        return compute({})
    key = (str(path), compute.__name__, stat.st_size, stat.st_mtime_ns, stat.st_ino)
    with _DERIVED_MEMO_LOCK:
        if key in _DERIVED_MEMO:
            return deepcopy(_DERIVED_MEMO[key])
    value = compute(_read(path, {}))
    with _DERIVED_MEMO_LOCK:
        if len(_DERIVED_MEMO) > 256:
            _DERIVED_MEMO.clear()
        _DERIVED_MEMO[key] = deepcopy(value)
    return value


def _source_pdf_of(ai_input):
    return ai_input.get("source_pdf") if isinstance(ai_input, dict) else None


def _image_systems_of(geometry):
    pages = (geometry.get("geometry_key_points", {}) if isinstance(geometry, dict) else {}).get("pages", [])
    return {page.get("page"): page.get("coordinate_systems", {}).get("image_px", {}) for page in pages if isinstance(page, dict)}


def _source_pdf(root):
    return _derived(Path(root) / "ai_input.json", _source_pdf_of)


def _image_systems(root):
    return _derived(Path(root) / "vector_geometry.json", _image_systems_of)


def _plan_text_registration(paths, upper_page, lower_page, lower_mm_per_px):
    """{"move", "evidence"} lining the upper sheet up with the lower one by the dimension numbers and grid letters both
    print at the same places (house_envelope.plan_text_registration), worked in sheet points so each plan's own scale
    calibration doesn't matter; else None."""
    from ai import house_envelope
    source = _source_pdf(paths["root"])
    systems = _image_systems(paths["root"])
    if not source or not Path(source).exists() or upper_page == lower_page:
        return None
    from backend import pdf_page_text_cache
    top = pdf_page_text_cache.page_words(paths["root"], source, upper_page)
    bottom = pdf_page_text_cache.page_words(paths["root"], source, lower_page)
    if top is None or bottom is None:
        return None
    fit = house_envelope.plan_text_registration(top[0], bottom[0])
    widths = (top[1], bottom[1])
    if not fit:
        return None
    px_per_pt = []
    for page, width in ((upper_page, widths[0]), (lower_page, widths[1])):
        image_width = (systems.get(page) or {}).get("image_width")
        if not image_width or not width:
            return None
        px_per_pt.append(float(image_width) / float(width))
    upper_scale, lower_scale = px_per_pt
    dx, dy = fit["dx_pt"], fit["dy_pt"]

    def move(row):
        return [[(x / upper_scale + dx) * lower_scale * lower_mm_per_px, (y / upper_scale + dy) * lower_scale * lower_mm_per_px]
                for x, y in row["points_px"]]
    anchors = ", ".join(fit["anchors"][:6])
    return {"move": move, "evidence": (f"the dimension figures and grid letters printed at the same places on both sheets "
                                       f"({fit['votes']} matches, e.g. {anchors})")}


def _house_roof_surfaces(room, part, area, basis, citation, reviewer):
    """The roof and ceiling surfaces of a house room part: exposed roof where nothing (or an outdoor space) is above,
    a ceiling at no heat flow under a cooled room, a ceiling to a buffer space under a room that isn't cooled."""
    surfaces = []
    method = f" Matched to the {basis.get('level_above', 'level above')} plan by {basis['method']}." if basis.get("method") else ""
    for share in basis["parts"]:
        share_area = area * share["fraction"]
        names = ", ".join(share["rooms"])
        common = {"owner_room_label": room.get("label", ""), "owner_level_name": room.get("level_name", ""),
                  "opening_coverage": "not_applicable", "confidence": 0.6, "page": part.get("page"), "evidence": [citation],
                  "reviewer_trace_id": part.get("trace_id", ""), "reviewer": reviewer, "verification_status": "provisional",
                  "gross_area_m2": share_area}
        if share["below"] in {"open", "outdoor"}:
            reason = share.get("reason") or basis.get("reason") or (f"Under {names} (outdoors): the slab over it is exposed like a roof." if share["below"] == "outdoor"
                                             else "No room of the level above is over this part: the roof is over it.")
            reason = reason if share.get("reason") else reason + method
            surfaces.append({**common, "surface_key": f"reviewer-trace:{part['trace_id']}:roof" + ("" if share["fraction"] >= 1 else f":{share.get('key') or share['below']}"),
                             "label": f"{room.get('label', 'Room')} roof" + (f" (under {names})" if names else ""),
                             "physical_type": "roof", "thermal_role": "external", "external_exposure": "external",
                             "orientation": "horizontal", "rationale": reason,
                             "assumptions": ["flat_roof_over_traced_footprint"], "phase1_assumption": reason})
        elif share["below"] == "cooled":
            reason = share.get("reason") or f"Under {names}, air-conditioned to the same temperature: no heat flows.{method}"
            notes = ({"phase1_assumptions": [{"component": HOUSE_ROOF_NOT_LINED_UP, "reason": reason}]}
                     if basis.get("level_rule") == "under_level_above" else {"phase1_assumption": reason})
            surfaces.append({**notes, **common, "surface_key": f"reviewer-trace:{part['trace_id']}:ceiling" + (f":{share['key']}" if share.get("key") else ""),
                             "label": f"{room.get('label', 'Room')} ceiling (under {names})",
                             "physical_type": "ceiling", "thermal_role": "conditioned_adjacent", "external_exposure": "",
                             "boundary_condition": "floor_above", "orientation": "",
                             "boundary_source": "A floor or other conditioned space above, at the room's temperature: no heat flows.",
                             "rationale": reason})
        else:
            reason = (f"Under {names} (not air-conditioned in a house): the buffer-space estimate (outdoor temperature "
                      f"minus 3 K) applies.{method}")
            surfaces.append({**common, "surface_key": f"reviewer-trace:{part['trace_id']}:ceiling:not-cooled",
                             "label": f"{room.get('label', 'Room')} ceiling under {names}",
                             "physical_type": "ceiling", "thermal_role": "fixed_adjacent", "external_exposure": "",
                             "boundary_condition": "unconditioned_space", "orientation": "",
                             "rationale": reason, "phase1_assumption": reason})
    return surfaces


def _house_area_only_floor(house, room):
    """Floor basis for a house room found by area only (no outline to stack): the lowest level on the ground, any
    other level over air-conditioned rooms (labelled)."""
    from ai import house_envelope
    rank = house_envelope.level_rank(room.get("level_name"))
    if rank is not None and rank <= house.get("lowest_rank", rank):
        return {"kind": "ground", "reason": f"{room.get('level_name')} is the house's lowest level: its floor sits on "
                                            "the ground, and a slab on the ground adds no cooling load (Phase 1 rule, 2026-10-15)."}
    return {"kind": "assumed_cooled", "reason": "Found by its area only, so what is under it can't be matched: taken as over "
                                                "air-conditioned rooms, the most likely case for a house (labelled assumption)."}


def _house_floor_surfaces(room, part, area, basis, citation, reviewer):
    """The floor surfaces of a house room part, from _house_floor_bases."""
    if basis["kind"] == "ground":
        return [_floor_surface(room, part, area, {"kind": "ground", "reason": basis["reason"]}, citation, reviewer)]
    if basis["kind"] == "assumed_cooled":
        parts = [{"below": "cooled", "fraction": 1.0, "rooms": [], "reason": basis["reason"]}]
    else:
        parts = basis["parts"] or [{"below": "open", "fraction": 1.0, "rooms": []}]
    surfaces = []
    for share in parts:
        share_area = area * share["fraction"]
        names = ", ".join(share["rooms"])
        method = f" Matched to the {basis.get('level_below', 'level below')} plan by {basis['method']}." if basis.get("method") else ""
        if share["below"] == "not_cooled":
            floor = _floor_surface(room, part, share_area, {"kind": "unconditioned_below", "reason": (
                f"Over {names} (not air-conditioned in a house): the buffer-space estimate (outdoor temperature "
                f"minus 3 K) applies.{method}")}, citation, reviewer)
            floor["surface_key"] += ":not-cooled"
            floor["label"] = f"{room.get('label', 'Room')} floor over {names}"
        elif share["below"] == "cooled":
            reason = share.get("reason") or f"Over {names}, air-conditioned to the same temperature: no heat flows.{method}"
            floor = {"surface_key": f"reviewer-trace:{part['trace_id']}:floor:cooled",
                     "label": f"{room.get('label', 'Room')} floor" + (f" over {names}" if names else " over air-conditioned rooms"),
                     "owner_room_label": room.get("label", ""), "owner_level_name": room.get("level_name", ""),
                     "physical_type": "floor", "thermal_role": "conditioned_adjacent", "external_exposure": "",
                     "boundary_condition": "conditioned_space", "orientation": "", "gross_area_m2": share_area,
                     "opening_coverage": "not_applicable", "confidence": 0.6, "page": part.get("page"), "evidence": [citation],
                     "reviewer_trace_id": part.get("trace_id", ""), "reviewer": reviewer, "verification_status": "provisional",
                     "boundary_source": "Air-conditioned space below at the room's temperature: no heat flows.",
                     "rationale": reason, "phase1_assumption": reason}
        else:
            what = f"{names} (outdoors)" if share["below"] == "outdoor" else "no traced room (an open space or an untraced room)"
            reason = (f"Over {what}: what is under this part of the floor isn't air-conditioned or isn't known, so the "
                      f"method's labelled adjacent-space estimate from the design weather is used, not zero.{method}")
            floor = {"surface_key": f"reviewer-trace:{part['trace_id']}:floor:{share['below']}",
                     "label": f"{room.get('label', 'Room')} floor over " + (names or "an open or untraced space"),
                     "owner_room_label": room.get("label", ""), "owner_level_name": room.get("level_name", ""),
                     "physical_type": "floor", "thermal_role": "unresolved", "external_exposure": "",
                     "boundary_condition": "unresolved", "orientation": "", "gross_area_m2": share_area,
                     "opening_coverage": "not_applicable", "confidence": 0.4, "page": part.get("page"), "evidence": [citation],
                     "reviewer_trace_id": part.get("trace_id", ""), "reviewer": reviewer, "verification_status": "provisional",
                     "rationale": reason, "phase1_assumption": reason}
        surfaces.append(floor)
    return surfaces


def _roof_assumption(paths, ai_input, site, room):
    """(roof, note) when no roof answer exists for a room: the AI roof task's most-likely rule over the same drawing
    facts (a slab or building above -> not exposed; otherwise exposed), so the roof is never left unassessed."""
    from ai import autonomous_tasks
    packet = autonomous_tasks.build_roof_facts(ai_input, site, {"room_id": room.get("room_id"), "room_label": room.get("label"),
                                                                "level_name": room.get("level_name")})
    roof, why = autonomous_tasks.roof_fallback(packet)
    return roof, why


def _floor_surface(room, part, area, floor_basis, citation, reviewer):
    """The room's floor as a surface: a ground slab (shown or assumed) adds no load under the ASHRAE preliminary rule;
    a floor over an unconditioned space uses the buffer-space estimate. Both are listed with their reason."""
    over_unconditioned = floor_basis.get("kind") == "unconditioned_below"
    return {"surface_key": f"reviewer-trace:{part['trace_id']}:floor",
            "label": f"{room.get('label', 'Room')} floor" + (" over an unconditioned space" if over_unconditioned else " (slab)"),
            "owner_room_label": room.get("label", ""), "owner_level_name": room.get("level_name", ""),
            "physical_type": "floor", "thermal_role": "fixed_adjacent" if over_unconditioned else "ground_contact",
            "external_exposure": "", "boundary_condition": "unconditioned_below" if over_unconditioned else "ground",
            "orientation": "", "gross_area_m2": area, "opening_coverage": "not_applicable", "confidence": 0.6,
            "page": part.get("page"), "evidence": [citation], "reviewer_trace_id": part.get("trace_id", ""),
            "reviewer": reviewer, "verification_status": "provisional",
            "rationale": floor_basis.get("reason", ""), "phase1_assumption": floor_basis.get("reason", "")}


_UNCONDITIONED_BELOW = re.compile(r"\b(?:car\s*park\s+(?:below|under)|(?:over|above)\s+(?:the\s+)?(?:car\s*park|basement|"
                                  r"loading\s+dock|void)|void\s+(?:below|under)|basement\s+below|suspended\s+(?:slab|floor))\b", re.I)
_ON_GROUND = re.compile(r"\b(?:slab\s+on\s+(?:ground|grade)|ground\s+(?:floor\s+)?slab|on[- ]grade\s+slab)\b", re.I)


def _floor_basis(ai_input):
    """What is under the tenancy's floor, for Phase 1 (user decision 2026-10-15): a ground slab adds no cooling load.
    "unconditioned_below" when the drawings show a car park, void, basement or suspended slab below (the floor stays
    an unresolved exception); otherwise a ground slab, from the drawings or assumed as the most likely case for a shop.
    Returns {"kind", "reason", "page"}."""
    pages = (ai_input or {}).get("drawing_set", {}).get("pages", []) if isinstance(ai_input, dict) else []
    shown = None
    for page in pages:
        if not isinstance(page, dict):
            continue
        text = " ".join(str((page.get("structured_content") or {}).get("markdown", "")).split())
        below = _UNCONDITIONED_BELOW.search(text)
        if below:
            excerpt = text[max(0, below.start() - 60):below.end() + 60]
            return {"kind": "unconditioned_below", "page": page.get("page"),
                    "reason": f"The drawings show an unconditioned space below (p. {page.get('page')}: “{excerpt}”); "
                              "the floor needs its construction and the space's temperature."}
        ground = _ON_GROUND.search(text)
        if ground and shown is None:
            shown = {"page": page.get("page"), "excerpt": text[max(0, ground.start() - 40):ground.end() + 40]}
    if shown:
        return {"kind": "ground", "page": shown["page"],
                "reason": f"Slab on ground (p. {shown['page']}: “{shown['excerpt']}”): no cooling load through it."}
    return {"kind": "assumed_ground", "page": None,
            "reason": "Assumed: the floor is a slab on the ground or over another conditioned space (most likely for a "
                      "shop; the drawings don't say), so it adds no cooling load."}


def _phase1_coverage(report, candidates, input_set=None):
    """Say how much of the job a Phase 1 subtotal covers, so a partial or empty one is never read as the answer.

    report["phase1_coverage"] lists the rooms included and the rooms left out (with why). The number is always given
    and the job moves on (user rule 2026-11-03), but it is labelled partial when a room wasn't counted, or when the
    included rooms have no wall, roof or window resolved, so that 0 kW is never read as an answer (an island bar with no
    outside walls once came out as a 0.0 kW "result"). A room whose every boundary resolved to conditioned space (a
    floor above, neighbours, a mall) is different: its envelope load really is zero, so it counts as resolved and the
    result says why. Assumed values (a roof, a height, north) don't make a result partial."""
    rooms = (((input_set or {}).get("material") or {}).get("hourly_load_model") or {}).get("rooms", [])
    all_internal = sorted(str(room.get("name") or "") for room in rooms if isinstance(room, dict)
                          and (room.get("cooling_load") or {}).get("envelope_not_applicable") is True)
    included = [row["label"] for row in candidates if row.get("status") == "calculated" and row.get("area_m2") is not None]
    left_out = [{"label": row["label"],
                 "reason": "no area yet" if row.get("area_m2") is None else "its use isn't resolved"}
                for row in candidates if row["label"] not in included]
    summary = report.get("preliminary_surface_summary") or {}
    surfaces = int(summary.get("included") or 0) + int(summary.get("openings_included") or 0)
    internal = [name for name in included if name in all_internal]
    resolved = surfaces > 0 or (bool(included) and len(internal) == len(included))
    partial_reasons = [f"{row['label']} is not counted: {row['reason']}." for row in left_out]
    if included and not resolved:
        partial_reasons.append(f"No wall, roof or window of {_names(included)} could be resolved, so their envelope load "
                               "isn't counted.")
    report["phase1_coverage"] = {"rooms_found": len(candidates), "rooms_included": included, "rooms_left_out": left_out,
                                 "surfaces_included": surfaces, "rooms_fully_internal": internal,
                                 "complete": bool(included), "partial": bool(partial_reasons),
                                 "partial_reasons": partial_reasons,
                                 "partial_label": _partial_label(left_out, included and not resolved)}
    if internal:
        report["phase1_automation_note"] = " ".join(filter(None, [
            str(report.get("phase1_automation_note") or ""),
            f"{_names(internal)}: every wall and the ceiling face conditioned space (a floor above, neighbours or a "
            f"mall), so {'its' if len(internal) == 1 else 'their'} envelope load is 0 kW."]))


def _partial_label(left_out, envelope_missing):
    """"Partial: 2 rooms not counted", "Partial: walls not assessed", or "" for a whole result."""
    parts = []
    if left_out:
        parts.append(f"{len(left_out)} room{'' if len(left_out) == 1 else 's'} not counted")
    if envelope_missing:
        parts.append("walls not assessed")
    return f"Partial: {' and '.join(parts)}" if parts else ""


def _names(names):
    names = list(names)
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1] if names else ""


def _auto_start_provider(web, project):
    """Start the existing bounded provider job only when all consent guards pass."""
    paths = _paths(project)
    settings = _settings(paths)
    configured = bool(os.environ.get("OPENAI_API_KEY"))
    status = ai_preliminary.provider_eligibility(settings, configured)
    if status != "eligible":
        _write(paths["run"], {"schema_version": 1, "status": status, "updated_at": ai_preliminary.now(),
                               "message": "No provider request was created."})
        return status
    # The evidence-only provider remains authoritative for transport, budget,
    # request manifests, and input redaction. The preliminary layer only asks
    # it to run using its already-bounded page selection.
    from backend import vision_extraction_service
    state = vision_extraction_service.get(web, project)
    group_ids = [item["group_id"] for item in state.get("available_groups", [])]
    if not group_ids:
        _write(paths["run"], {"schema_version": 1, "status": "awaiting_provider", "updated_at": ai_preliminary.now(),
                               "message": "No eligible ranked evidence groups are available."})
        return "awaiting_provider"
    try:
        vision_extraction_service.post(web, project, {"action": "start", "settings": {
            "owner_opt_in": True, "selected_group_ids": group_ids,
        }})
    except Exception as error:
        _write(paths["run"], {"schema_version": 1, "status": "provider_pending", "updated_at": ai_preliminary.now(), "message": str(error)[:500]})
        return "provider_pending"
    _write(paths["run"], {"schema_version": 1, "status": "provider_running", "updated_at": ai_preliminary.now(),
                           "message": "The bounded evidence-only provider job has started; preliminary assembly follows successful validation."})
    return "provider_running"


def after_pdf_analysis(web, project, start_provider=True):
    """Queue local room detection before any downstream resolver runs.

    Room inference is local and does not require AI-provider consent.  The
    persisted job invokes the shared model-input resolver after its normalized
    room-use and geometry artifacts are written.  Provider-backed work remains
    a separate, explicitly opted-in path. start_provider=False (a new upload held for the Start button,
    analyse_project(start_ai=False)) runs the local room detection only: no provider run starts.
    """
    if not project.get("review_dir"):
        return "not_available"
    try:
        from backend import room_inference_service
        room_inference_service.post(web, project, {"action": "start"})
    except (ValueError, KeyError, OSError, TypeError, AttributeError):
        # The UI exposes a retry/remediation path; analysis itself remains
        # successful even when local room extraction cannot start.
        pass
    if not start_provider:
        return "awaiting_start"
    return _auto_start_provider(web, project)


def provider_completed(web, project):
    """Called only after the existing provider result is validated/materialized."""
    paths = _paths(project)
    settings = _settings(paths)
    if not settings["automatic_analysis_enabled"]:
        return "disabled"
    try:
        from backend import model_input_resolution_service
        model_input_resolution_service.post(web, project, {"action": "resolve"})
    except (ValueError, KeyError, OSError, TypeError, AttributeError):
        pass
    _resolve_room_uses(_paths(project), persist=True)
    _assemble(web, project, source="provider")
    try:
        _calculate(web, project)
    except RoomScopeNotConfirmed:
        # The provider can propose rooms, but only a reviewer can confirm
        # which ones make up the draft total.
        return "awaiting_room_confirmation"
    return "completed"


def post(web, project, data):
    paths = _paths(project)
    action = data.get("action", "get")
    # The UI submits the current settings with every action. Persisting them
    # here prevents a stale form from silently starting a provider job under
    # older consent or budget values.
    if action != "get" and isinstance(data.get("settings"), dict):
        _save_settings(paths, data["settings"])
    if action == "save_settings":
        pass
    elif action == "resolve_from_packs":
        current = _resolution(paths)
        if "research_consent" in data:
            current["research_consent"] = bool(data["research_consent"])
            _save_resolution(paths, value_resolver.validate_value_resolution(current), "value_resolution_research_consent")
        _resolve_from_packs(paths, project)
    elif action == "queue_source_research":
        current = _resolution(paths)
        if "research_consent" in data:
            current["research_consent"] = bool(data["research_consent"])
        updated = value_resolver.queue_research_job(current, data.get("target", ""), data.get("target_id", ""), data.get("context", {}), data.get("reason", ""))
        _save_resolution(paths, updated, "value_resolution_research_queued", [data.get("target_id", "")])
    elif action == "queue_missing_source_research":
        _queue_missing_research(paths, project, bool(data.get("research_consent", False)))
    elif action == "accept_project_source":
        current = _resolution(paths)
        updated = value_resolver.add_project_source(current, data.get("project_source", {}))
        _save_resolution(paths, updated, "value_resolution_project_source_accepted", [data.get("project_source", {}).get("target_id", "")])
    elif action == "apply_override":
        current = _resolution(paths)
        updated = value_resolver.add_override(current, data.get("override", {}))
        _save_resolution(paths, updated, "value_resolution_override_applied", [data.get("override", {}).get("target_id", "")])
    elif action == "rebuild_preliminary_model":
        _assemble(web, project, source="value_resolution")
    elif action == "assemble":
        _assemble(web, project)
    elif action == "calculate":
        _calculate(web, project)
    elif action == "confirm_room_scope":
        _confirm_room_scope(paths, data)
    elif action == "run":
        _auto_start_provider(web, project)
    elif action == "prepare_codex_handoff":
        _prepare_codex_handoff(web, project)
    elif action == "apply_codex_response":
        _apply_codex_response(web, project)
    elif action in {"save_manual_placeholder", "save_placeholder_proposal"}:
        raw_proposal = data.get("placeholder_proposal") if action == "save_placeholder_proposal" else data.get("manual_placeholder_entities")
        proposal = ai_preliminary.validate_placeholder_proposal(raw_proposal)
        prior = _read(paths["run"], {})
        _write(paths["run"], {"schema_version": 1, "status": "manual_placeholder_ready", "source": "manual_placeholder",
                               "updated_at": ai_preliminary.now(), "manual_placeholder_entities": proposal["rooms"],
                               "manual_placeholder_proposal": proposal,
                               "local_room_inference_proposal": None,
                               "manual_placeholder_fingerprint": ai_preliminary.fingerprint(proposal),
                               "previous_input_fingerprint": prior.get("input_fingerprint", "")})
        _resolve_room_uses(paths, persist=True)
    else:
        raise ValueError("AI preliminary action must be save_settings, save_manual_placeholder, save_placeholder_proposal, prepare_codex_handoff, apply_codex_response, resolve_from_packs, queue_source_research, queue_missing_source_research, accept_project_source, apply_override, rebuild_preliminary_model, run, assemble, confirm_room_scope, or calculate.")
    project["updated_at"] = ai_preliminary.now()
    web.update_project(project)
    return _response(web, project, data.get("response_view", "full"), check_freshness=True)
