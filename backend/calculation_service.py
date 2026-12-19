"""Calculate a job on the server, as one background job (the workspace's Calculate button).

Steps: apply the Project-tab answers, rebuild the draft model (so typed areas, measured
rooms and heights are in it), confirm the cooled rooms, calculate. When the model inputs
are missing or out of date (the first Calculate on a job), the evidence workflow and the
model-input resolver run first, then the steps are retried once. Progress is recorded in
calculation_job.json, which the workspace polls, so closing the page doesn't stop it.
"""

import re
import math
import logging
import time
from pathlib import Path

from backend.job_runner import BackgroundJob

JOB_FILE = "calculation_job.json"
STEPS = [("answers", "Applying available project information"),
         ("evidence", "Resolving Phase 1 drawing evidence"),
         ("model", "Building the model from your rooms"),
         ("rooms", "Resolving room scope from drawing evidence"),
         ("inputs", "Resolving calculation inputs and assumptions"),
         ("calculate", "Calculating the room load")]
_JOB = BackgroundJob(JOB_FILE, STEPS, "archie-calculation",
                     "The calculation stopped before it finished (the server was restarted). Press Calculate again.",
                     entry="backend.calculation_service:_JOB")
_RUNNING = _JOB.running


def _hold_range_work(project):
    """Range work stays paused from the run's start until its worker has saved the view the pages wait for (fix wave C:
    run_job's own hold ended before that save, and a range case started beside it)."""
    from backend import assumption_range_service
    return assumption_range_service.user_calculation(project, restart_range=False)


_JOB.run_hold = _hold_range_work
NEEDS_INPUTS = re.compile(r"missing required|out of date|resolve model inputs|stale", re.IGNORECASE)
WORKFLOW_TIMEOUT_S = 600


def _phase1_drawing_problems(project, include_supervisor=True):
    """Prerequisites checked before both assembly and calculation."""
    from backend import ai_preliminary_service
    from backend.job_progress import STEPS, in_flight, step_state
    if not project.get("review_dir"):
        return ["Prepare the drawing set first."]
    root = Path(project["review_dir"])
    reasons = []
    if not project.get("reasoning_packet"):
        reasons.append("Prepare the drawing set first.")
    for _kind, filename, label in STEPS:
        if _kind == "supervisor" and not include_supervisor:
            continue
        if in_flight(ai_preliminary_service._read(root / filename, {})):
            reasons.append(f"Waiting for {label} to finish.")
    manifest = ai_preliminary_service._read(root / "skill_workflow_run.json", {})
    if (not manifest.get("run_id") or manifest.get("scope") != "phase1_envelope"
            or step_state(manifest.get("status")) not in {"done", "failed"}):
        reasons.append("The empty-room drawing review has not finished.")
    if manifest.get("source_fingerprint"):
        from backend import skill_workflow_service
        paths = skill_workflow_service._project_paths(project)
        current = skill_workflow_service._source_fingerprint(paths, skill_workflow_service.load_catalog())
        if current != manifest["source_fingerprint"]:
            reasons.append("The drawings changed after the review. Resume the envelope review first.")
    if include_supervisor:
        from backend import phase1_supervisor_service as supervisor
        state = supervisor.status(None, project)
        if state.get("step_state") != "done" or not state.get("current"):
            reasons.append("Finish checking the empty-room model before calculating.")
    return reasons


def _rebuild_out_of_date_inputs(web, project, source, statuses=("stale",)):
    """Assemble the model again when its inputs are out of date (call under the job's mutation lock), and record the
    review as taken in, so the rebuilt files don't make the review itself look out of date. Returns the model."""
    from backend import ai_preliminary_service, skill_workflow_service
    from backend.job_runner import read_json
    model = ai_preliminary_service.get(web, project, "workspace", check_freshness=True)
    if model.get("status") in statuses:
        ai_preliminary_service._assemble(web, project, source=source)
        manifest = read_json(Path(project["review_dir"]) / "skill_workflow_run.json")
        skill_workflow_service.take_in_downstream(project, manifest.get("run_id"))
        model = ai_preliminary_service.get(web, project, "workspace", check_freshness=True)
    return model


def save_when_idle(project, save, refused="A calculation is running. Wait for it to finish, then save the fixes."):
    """Run save() only while no calculation runs for the job, holding the job's lock, so a save can't land while start()
    rebuilds the inputs (the model would be built from the old fix but marked current), nor between another save's read
    and write of the same file (a join or split rewriting quick_fixes.json): it waits, then is refused if one started."""
    with _JOB.mutation_lock(project):
        if _JOB.status(project).get("status") in {"queued", "running", "stopping"}:
            raise ValueError(refused)
        return save()


def phase1_readiness(web, project):
    """No elapsed-time fallback: settled drawing evidence and a usable room are required."""
    from backend import ai_preliminary_service
    reasons = _phase1_drawing_problems(project)
    if reasons:
        return {"ready": False, "reasons": reasons, "usable_rooms": [], "exceptions": []}
    root = Path(project["review_dir"])
    model = ai_preliminary_service.get(web, project, "workspace", check_freshness=True)
    if model.get("status") == "stale":
        return {"ready": False, "reasons": ["Rebuilding calculation inputs from the finished drawing review is required."], "usable_rooms": [], "exceptions": []}
    candidates = (model.get("room_scope") or {}).get("candidates", [])
    inputs = ai_preliminary_service._read(root / "ai_preliminary_input_set.json", {})
    room_inputs = ((inputs.get("material") or {}).get("hourly_load_model") or {}).get("rooms", [])
    by_id = {row.get("room_id"): row for row in room_inputs}
    usable, exceptions = [], []
    for row in candidates:
        area = row.get("area_m2")
        room = by_id.get(row.get("model_room_id") or row.get("key"), {})
        envelope = room.get("cooling_load") or {}
        envelope_ready = bool(envelope.get("envelope_surfaces") or envelope.get("glazing_surfaces")
                              or envelope.get("envelope_not_applicable") is True)
        valid = (envelope_ready and isinstance(area, (int, float)) and not isinstance(area, bool) and math.isfinite(area) and area > 0
                 and row.get("status") == "calculated" and row.get("include", True))
        (usable if valid else exceptions).append(row.get("key") or row.get("name") or "Unnamed room")
    if not usable:
        reasons.append("No room has supported area, room-use and envelope inputs yet. Resume the drawing review to resolve them.")
    return {"ready": bool(usable), "reasons": reasons, "usable_rooms": usable, "exceptions": exceptions}


def status(web, project):
    job = _JOB.status(project)
    readiness = phase1_readiness(web, project)
    from backend.job_runner import read_json
    auto = read_json(Path(project["review_dir"]) / "phase1_automatic_start.json")
    manifest = read_json(Path(project["review_dir"]) / "skill_workflow_run.json")
    supervisor_fp = read_json(Path(project["review_dir"]) / "phase1_supervisor_job.json").get("result_fingerprint", "")
    offer = bool(auto.get("supervisor_fingerprint", "") == supervisor_fp and readiness["ready"] and auto.get("error") and auto.get("run_id") == manifest.get("run_id")
                 and job.get("status") not in {"running", "queued", "stopping", "failed", "interrupted"})
    # A current report is never replaced by a recovery button.
    if offer:
        from backend import ai_preliminary_service
        model = ai_preliminary_service.get(web, project, "workspace", check_freshness=True)
        report = model.get("phase1_base_room_load_report") or {}
        offer = not report or report.get("status") in {"not_calculated", "blocked"} or model.get("phase1_base_room_load_report_stale", False)
    return {**job, "readiness": readiness, "offer_start": bool(offer), "automatic_start_problem": auto.get("error", "") if offer else ""}


def view_updating(project):
    """True while the saved view is older than the newest calculation report: the figures a page reads may be the old
    ones. Keyed on the files, never on which processes are alive (fix wave C: the calculation's worker exited without
    saving its view while a range run kept the job busy, and the old figures were taken as current). A status poll that
    finds no calculation process left saving the view builds and saves it (ai_preliminary_service._checked_workspace_view),
    so this turns false once that is done."""
    from backend import ai_preliminary_service
    return ai_preliminary_service.view_behind_report(Path(project["review_dir"]))


# The files whose "finished" write is followed by the Phase 1 hand-off (job_runner and the envelope review). A hand-off
# can only have been missed if one of them was written after the server's last startup check of that job began.
HANDOFF_CHECKED_FILE = "phase1_handoff_checked.json"
HANDOFF_TRIGGER_FILES = ("new_job_job.json", "page_preparation_job.json", "page_inventory_job.json",
                         "page_extraction_job.json", "drawing_tasks_job.json", "phase1_supervisor_job.json",
                         "calculation_job.json", "skill_workflow_run.json")


def _handoff_maybe_missed(root):
    """False only when no trigger file changed since the last startup check of this job began: nothing to recover.
    Only the startup check notes the time (in its own thread at boot); a hand-off run by a finishing job doesn't, as
    those run on job threads and a late write raced folder clean-up (2026-11-21). A job worked on since the last
    restart is therefore checked in full once; the others are skipped."""
    from backend.job_runner import read_json
    checked = read_json(Path(root) / HANDOFF_CHECKED_FILE).get("started_ns")
    if not isinstance(checked, int):
        return True
    for name in HANDOFF_TRIGGER_FILES:
        try:
            if (Path(root) / name).stat().st_mtime_ns > checked:
                return True
        except OSError:
            continue
    return False


def maybe_start_phase1(web, project):
    from backend import ai_preliminary_service
    from backend.job_runner import read_json, write_json
    from backend.job_progress import in_flight
    if web is None:
        return None
    current = web.project_by_id(project["id"]) if hasattr(web, "project_by_id") else project
    if not current.get("review_dir"):
        return None
    # A finished later step may have exposed drawing questions after the drawing job ended.
    # The handoff owns their delivery and then runs again with the new drawing evidence.
    from backend import ai_provider, drawing_tasks_service as drawings
    from backend.job_progress import stage_blocker
    root = Path(current["review_dir"])
    supervisor_job = read_json(root / "phase1_supervisor_job.json")
    drawing_state = drawings.status(None, current)
    waiting = drawings._waiting(root)
    # One automatic follow-up pass per set of waiting questions: a pass re-runs the review, the model check and the
    # calculation, and if it in turn leaves new questions the "Check and resume" button is offered instead of looping.
    waiting_keys = sorted(f"{row.get('task')}:{row.get('target')}" for row in waiting)
    follow_up_path = root / "drawing_follow_up.json"
    follow_up = read_json(follow_up_path)
    if (waiting and waiting_keys != follow_up.get("waiting") and int(follow_up.get("passes") or 0) < 1
            and not supervisor_job.get("provider_limited")
            and not drawing_state.get("provider_limited") and not drawing_state.get("unresolved")
            and not in_flight(supervisor_job)
            and not stage_blocker(current, "supervisor") and ai_provider.configured()
            and drawings._JOB.key(current) not in drawings._JOB.running):
        write_json(follow_up_path, {"waiting": waiting_keys, "passes": int(follow_up.get("passes") or 0) + 1})
        drawings.start(web, current, then_skills=True)
        return None
    if _phase1_drawing_problems(current, include_supervisor=False):
        return None
    from backend import phase1_supervisor_service as supervisor
    checked = supervisor.status(web, current)
    if checked.get("step_state") != "done" or not checked.get("current"):
        # Failed/interrupted checks retain deliberate recovery controls; a new job starts itself once.
        if checked.get("status") in {"none", "done", "stale"}:
            supervisor.start(web, current)
        return None
    # Serialize automatic handoffs from different finishing jobs and browser recovery requests.
    with _JOB.mutation_lock(current):
        model = _rebuild_out_of_date_inputs(web, current, "automatic_phase1_handoff", {"stale", "not_calculated"})
        ready = phase1_readiness(web, current)
        if not ready["ready"]:
            return None
    base = model.get("phase1_base_room_load_report") or {}
    if base and base.get("status") not in {"not_calculated", "blocked"} and not model.get("phase1_base_room_load_report_stale"):
        return None
    root = Path(current["review_dir"])
    run_id = read_json(root / "skill_workflow_run.json").get("run_id")
    marker = root / "phase1_automatic_start.json"
    # Failed automatic startup stays actionable until the operator retries it or a new review finishes.
    previous = read_json(marker)
    supervisor_fp = read_json(root / "phase1_supervisor_job.json").get("result_fingerprint", "")
    if previous.get("run_id") == run_id and previous.get("supervisor_fingerprint", "") == supervisor_fp and (previous.get("error") or _JOB.status(current).get("status") in {"failed", "interrupted"}):
        return None
    try:
        result = start(web, current, {"phase": "phase1_base_room", "reviewer": "Automatic, after the drawing review"})
        write_json(marker, {"run_id": run_id, "supervisor_fingerprint": supervisor_fp, "status": "started"})
        return result
    except Exception as error:
        write_json(marker, {"run_id": run_id, "supervisor_fingerprint": supervisor_fp, "error": str(error) or type(error).__name__})
        return None


def reconcile_finished_reviews(web):
    """Recover a missed handoff after server restart, without restarting stopped AI jobs."""
    from backend.job_runner import read_json, write_json
    seen = set()
    for project in web.load_projects().values():
        if not isinstance(project, dict) or not project.get("id") or not project.get("reasoning_packet"):
            continue
        root = project.get("review_dir")
        if not root or str(Path(root).resolve()) in seen:
            continue
        seen.add(str(Path(root).resolve()))
        # Interrupted/failed calculation jobs require deliberate operator recovery.
        if _JOB.status(project).get("status") in {"running", "queued", "stopping", "failed", "interrupted"}:
            continue
        manifest = read_json(Path(root) / "skill_workflow_run.json")
        if manifest.get("scope") != "phase1_envelope" or manifest.get("status") not in {"completed", "needs_review", "provisional", "failed", "blocked"}:
            continue
        if not _handoff_maybe_missed(root):
            continue
        started_ns = time.time_ns()
        try:
            maybe_start_phase1(web, project)
        except Exception:
            logging.getLogger(__name__).exception("Could not recover the completed drawing review handoff", extra={"project_id": project.get("id")})
            continue
        try:
            write_json(Path(root) / HANDOFF_CHECKED_FILE, {"started_ns": started_ns})
        except OSError:
            pass


def _include_map(data):
    include = data.get("include") or {}
    if not isinstance(include, dict) or any(not isinstance(key, str) or type(value) is not bool for key, value in include.items()):
        raise ValueError("Room choices must map room keys to true or false.")
    return include


def _rows(scope, include):
    """Include AI-resolved comfort rooms with area; unresolved use/area stays an exception."""
    rows = []
    for row in scope.get("candidates") or []:
        calculable = row.get("status") == "calculated" and row.get("area_m2") is not None
        chosen = include.get(row.get("key"))
        cooled = calculable and (chosen if chosen is not None else bool(row.get("include", True)))
        reason = "" if cooled else ("AI could not resolve a supported room use or area." if not calculable else "Excluded by room selection.")
        rows.append({"key": row.get("key"), "include": cooled, "reason": reason})
    return rows


def full_load_possible(project):
    """Whether the full run would find a room to calculate, by its own rule (_rows): a room with a resolved use and
    area that isn't marked not cooled. Read-only. When the job's files can't be read, True, so the run itself says why."""
    from backend import ai_preliminary_service, quick_fix_service
    try:
        paths = ai_preliminary_service._paths(project)
        # The workspace view's cached compact input set: the parts the room list reads, decoded once per saved file.
        input_set = ai_preliminary_service._file_derived(paths["current_set"], {}, "workspace_input",
                                                         ai_preliminary_service._workspace_input)["input_set"]
        if not input_set:
            return False
        if ai_preliminary_service._stale_reasons(paths, input_set):
            return True  # the run rebuilds out-of-date inputs first, so a correction saved since may add a room
        scope = ai_preliminary_service._room_scope_state(paths, input_set)
        return any(row["include"] for row in _rows(scope, quick_fix_service.cooled_choices(paths["root"])))
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return True


def _resolve_inputs(web, project_id):
    """Wait for an active PDF review, then resolve using its accepted findings."""
    from backend import ai_preliminary_service, model_input_resolution_service, skill_workflow_service
    project = web.project_by_id(project_id)
    manifest = ai_preliminary_service._read(Path(project["review_dir"]) / "skill_workflow_run.json", {})
    reviewing = (manifest.get("scope") in {"pdf_review", "phase1_envelope"} and manifest.get("status") in {"queued", "running"}
                 and skill_workflow_service.is_running(project))
    if reviewing:
        deadline = time.monotonic() + WORKFLOW_TIMEOUT_S
        while skill_workflow_service.is_running(project):
            if time.monotonic() > deadline:
                raise RuntimeError("PDF review took longer than 10 minutes. Retry the review, then calculate again.")
            time.sleep(1)
    # Evidence exceptions are listed by the resolver itself; they don't stop it (as in the engineer screen).
    model_input_resolution_service.post(web, web.project_by_id(project_id), {"action": "resolve"})



def run_job(web, project_id: str, step, fields: dict, project: dict | None = None) -> dict | None:
    """The user's calculation. Range work (assumption_range_service) waits while it runs, and a full load stops the
    job's range in flight and has it worked out again for the result this load saves."""
    from backend import assumption_range_service
    project = project if project is not None else web.project_by_id(project_id)
    with assumption_range_service.user_calculation(project, restart_range=fields["phase"] == "full"):
        return _run_calculation(web, project_id, step, fields, project)


def _run_calculation(web, project_id: str, step, fields: dict, project: dict | None = None) -> dict | None:
    phase = fields["phase"]
    include = fields["include"]
    reviewer = fields["reviewer"]
    from backend import ai_preliminary_service, job_service, skill_workflow_service
    project = project if project is not None else web.project_by_id(project_id)
    paths = ai_preliminary_service._paths(project)
    step("answers")
    if job_service.job_setup(project).get("above"):
        job_service.apply_roof_answer(web, project)

    phase1_note = ""
    if phase == "phase1_base_room":
        step("evidence")
        readiness = phase1_readiness(web, project)
        if not readiness["ready"]:
            raise ValueError(" ".join(readiness["reasons"]))
        if readiness["exceptions"]:
            phase1_note = "Unresolved or excluded rooms: " + ", ".join(readiness["exceptions"]) + "."

    if phase == "full":
        from backend import equipment_catalogue_service
        proposal = ai_preliminary_service._proposal_for_resolution(paths, equipment=False)
        names = [room["label"] for room in proposal.get("rooms", []) if room.get("label")]
        coverage = equipment_catalogue_service.assess_for_calculation(project, names)

    def model_and_calculate():
        step("model")
        # A house's windows are placed on the rooms as they are now. The window step otherwise runs only when drawing
        # questions are built, so rooms finished after it left the load with old placements (the sample house's full
        # run, 12 Dec 2026: 0 of 19 windows on walls, 18 on the finished rooms). Unchanged rooms reuse the saved result;
        # a change makes the inputs out of date, so the model below is rebuilt.
        from backend import house_windows_service
        house_windows_service.apply(web, web.project_by_id(project_id), paths["root"])
        input_set = ai_preliminary_service._read(paths["current_set"], {})
        if not input_set or ai_preliminary_service._stale_reasons(paths, input_set):
            ai_preliminary_service._assemble(web, web.project_by_id(project_id))
        step("rooms")
        input_set = ai_preliminary_service._read(paths["current_set"], {})
        scope = ai_preliminary_service._room_scope_state(paths, input_set)
        if phase == "full":
            # Rooms marked cooled or not on the quick-fix screen, unless this request chooses them itself.
            from backend import quick_fix_service
            rows = _rows(scope, {**quick_fix_service.cooled_choices(paths["root"]), **include})
            if not any(row["include"] for row in rows):
                raise ValueError("No room has an area yet. The AI could not resolve a room area from the drawings.")
            ai_preliminary_service._confirm_room_scope(paths, {"reviewer": reviewer, "rows": rows,
                                                                "candidate_fingerprint": scope.get("candidate_fingerprint", "")})
        step("calculate")
        ai_preliminary_service._calculate(web, web.project_by_id(project_id), scope=phase)
        # The job's table of values, from what this calculation used (written before the review is taken in below).
        from backend import job_values_service
        job_values_service.write(web, web.project_by_id(project_id))

    # The review whose results this calculation uses (the evidence step above may have run a new one).
    review_run = ai_preliminary_service._read(paths["root"] / "skill_workflow_run.json", {}).get("run_id")
    resolved = False
    try:
        try:
            model_and_calculate()
        except ValueError as error:
            if not NEEDS_INPUTS.search(str(error)):
                raise
            step("inputs")
            _resolve_inputs(web, project_id)
            resolved = True
            model_and_calculate()
    except BaseException:
        # The model was (re)assembled from the review's results before the calculation stopped: those rewritten
        # files are still downstream of the review, so a failed calculation mustn't make it look out of date
        # (Turramurra, 2026-11-18: "Missing required artifacts: hourly load model" after the rebuild).
        try:
            skill_workflow_service.take_in_downstream(web.project_by_id(project_id), review_run)
        except BaseException:          # e.g. the job was cancelled meanwhile: the original error is what counts
            logging.getLogger(__name__).debug("Could not record the review as taken in after a stopped calculation", exc_info=True)
        raise
    project = web.project_by_id(project_id)
    project["updated_at"] = __import__("ai.ai_preliminary", fromlist=["now"]).now()
    web.update_project(project)
    # The files this calculation just rewrote come from the review's own results: the review is still current
    # (only for the review run that was current when the calculation started).
    skill_workflow_service.take_in_downstream(project, review_run)
    report = ai_preliminary_service._read(paths["base_report"] if phase == "phase1_base_room" else paths["report"], {})
    if phase1_note and phase == "phase1_base_room":
        # Added to Phase 1's own note (e.g. why a fully internal room is 0 kW), not written over it.
        report["phase1_automation_note"] = " ".join(filter(None, [phase1_note, str(report.get("phase1_automation_note") or "")]))
        ai_preliminary_service._write(paths["base_report"], report)
    peak = report.get("included_scope_peak") or {}
    return {"phase": phase, "total_kw": peak.get("final_design_total_kw", peak.get("design_total_kw")),
            "inputs_resolved": resolved, "excluded_rooms": report.get("excluded_spaces", [])}


def start(web, project, data):
    include = _include_map(data)
    reviewer = " ".join(str(data.get("reviewer") or "").split())[:80] or "Operator"
    phase = data.get("phase", "full")
    if phase not in {"phase1_base_room", "full"}:
        raise ValueError("Calculation phase must be phase1_base_room or full.")

    with _JOB.mutation_lock(project):
        if phase == "phase1_base_room" and _JOB.status(project).get("status") not in {"running", "queued", "stopping"}:
            # A saved fix (Fix tab, a rename on Rooms) leaves the inputs out of date; with the drawings settled, rebuild
            # them here rather than refuse (8 Dec 2026: every update after a quick-fix save was refused). Only this
            # request writes: the readiness check pages call on every visit stays read-only.
            if not _phase1_drawing_problems(project):
                _rebuild_out_of_date_inputs(web, project, "phase1_start_after_fixes")
            readiness = phase1_readiness(web, project)
            if not readiness["ready"]:
                raise ValueError(" ".join(readiness["reasons"]))
            from backend import ai_preliminary_service
            model = ai_preliminary_service.get(web, project, "workspace", check_freshness=True)
            base = model.get("phase1_base_room_load_report") or {}
            if base.get("status") not in {None, "", "not_calculated", "blocked"} and not model.get("phase1_base_room_load_report_stale"):
                from backend.job_runner import recovery
                return {**_JOB.status(project), "status": "done", "phase": phase, "deduplicated": True, "recovery": recovery("done")}
        fields = {"requested_by": reviewer, "phase": phase, "include": include, "reviewer": reviewer}
        return _JOB.start(web, project, fields, lambda web, project_id, step: run_job(web, project_id, step, fields, project=project),
                          action=data.get("action", "start"), expected_run_id=data.get("expected_run_id"))
