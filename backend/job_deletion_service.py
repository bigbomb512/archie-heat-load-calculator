"""Delete a job for good, so a client's drawings can be removed when they ask.

Deleting removes the job's record, its folder in output/web_review (pages, AI replies, results, exports) and its
uploaded PDF in output/uploads. It is refused unless:
- the job is archived first (Delete is only offered on archived jobs, so one click on the wrong row can't do it);
- the request names the job's id again as confirmation;
- nothing is running on the job (any background step could otherwise write into a folder being removed).

Files are removed only when they sit directly inside output/web_review or output/uploads, and a folder or PDF that
another job's record also points at is kept. Backups in output/backups are never touched: their names are returned
so the operator can remove them by hand. Server logs may still mention the job's name.
"""

from pathlib import Path
import shutil
import threading

# Background workers that are not tied to one job (no job id in their state): while one is alive, no job is deleted.
_UNKEYED_THREAD_NAMES = {"archie-survey-bearings", "assumption-range"}


def _background_jobs():
    """Every BackgroundJob a job can have, with a label for the message."""
    from backend import (calculation_service, drawing_tasks_service, new_job_service, page_extraction_service,
                         page_inventory_service, page_preparation_service, phase1_supervisor_service,
                         skill_workflow_service)
    return [
        ("the load calculation", calculation_service._JOB),
        ("the drawing tasks", drawing_tasks_service._JOB),
        ("reading the new job", new_job_service._JOB),
        ("page extraction", page_extraction_service._JOB),
        ("the page list", page_inventory_service._JOB),
        ("page preparation", page_preparation_service._JOB),
        ("the room model check", phase1_supervisor_service._JOB),
        ("the drawing review", skill_workflow_service._CONTROL),
    ]


def running_work(project):
    """Labels of the work still running on this job (empty when it is safe to delete)."""
    from backend import room_inference_service, skill_workflow_service, vision_extraction_service
    running = []
    for label, job in _background_jobs():
        if job.status(project).get("status") in {"queued", "running", "stopping"}:
            running.append(label)
    if project["id"] in room_inference_service._RUNNING:
        running.append("room detection")
    if project["id"] in skill_workflow_service._RUNNING:
        running.append("the drawing review")
    vision_job = vision_extraction_service._read(vision_extraction_service._paths(project)["job"], {})
    if (vision_job.get("status") in {"queued", "running", "cancel_requested"}
            and any(thread.is_alive() for thread in vision_extraction_service.THREADS.values())):
        running.append("drawing extraction")
    if any(thread.is_alive() and thread.name in _UNKEYED_THREAD_NAMES for thread in threading.enumerate()):
        running.append("a background check")
    return sorted(set(running))


def _inside(path, folder):
    """The resolved path when it sits directly inside folder, else None."""
    if not path:
        return None
    resolved = Path(path).resolve()
    return resolved if resolved.parent == Path(folder).resolve() and resolved.name else None


def _shared(projects, project_id, key, resolved):
    return [other_id for other_id, other in projects.items()
            if other_id != project_id and other.get(key) and Path(other[key]).resolve() == resolved]


def delete_job(web, project_id, confirm):
    """Delete an archived, idle job's record, folder and uploaded PDF. Returns what was removed and what was kept."""
    output = web.ROOT / "output"
    with web._PROJECTS_LOCK:
        projects = web.load_projects()
        project = projects.get(project_id)
        if not project:
            raise ValueError("Project was not found.")
        if confirm != project_id:
            raise ValueError("Confirm the delete by naming the job.")
        if project.get("archived") is not True:
            raise ValueError("Archive the job before deleting it.")
        running = running_work(project)
        if running:
            raise ValueError(f"The job can't be deleted while {', '.join(running)} is running. Stop it or wait for it to finish.")
        folder = _inside(project.get("review_dir"), output / "web_review")
        pdf = _inside(project.get("pdf"), output / "uploads")
        kept = []
        # A folder or PDF outside Archie's own folders is never removed; it is named so the operator can check it.
        kept_outside = [str(project[key]) for key, inside in (("review_dir", folder), ("pdf", pdf))
                        if project.get(key) and inside is None]
        if folder and _shared(projects, project_id, "review_dir", folder):
            kept.append(str(folder))
            folder = None
        if pdf and _shared(projects, project_id, "pdf", pdf):
            kept.append(str(pdf))
            pdf = None
        del projects[project_id]
        web.save_projects(projects)
        removed = []
        if folder and folder.is_dir():
            shutil.rmtree(folder)
            removed.append(str(folder))
        if pdf and pdf.is_file():
            pdf.unlink()
            removed.append(str(pdf))
    stamp = project_id.rsplit("-", 1)[-1]
    backups = output / "backups"
    backups_kept = sorted(str(item) for item in backups.iterdir()
                          if stamp.isdigit() and stamp in item.name) if backups.is_dir() else []
    return {"project_id": project_id, "deleted": True, "removed": removed, "kept_shared": kept,
            "kept_outside": kept_outside, "backups_kept": backups_kept}
