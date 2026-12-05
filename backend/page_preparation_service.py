"""Prepare a job's drawing pages on the server, as one background job.

Before this, the browser drove the steps (save the page choice, then rebuild the
prepared drawings, then rebuild the drawing checks). Closing the page between
steps left the job half-prepared. The server now runs all steps in one thread
and records progress in page_preparation_job.json, which the workspace polls.
"""

import json
from pathlib import Path
import threading
import traceback

from backend.job_runner import BackgroundJob, now

JOB_FILE = "page_preparation_job.json"
STEPS = [("pages", "Saving the page choice and reading the pages"),
         ("drawings", "Preparing the drawings"),
         ("checks", "Setting up the drawing checks")]
_JOB = BackgroundJob(JOB_FILE, STEPS, "archie-page-preparation",
                     "Preparing the pages stopped before it finished (the server was restarted). Start it again.",
                     entry="backend.page_preparation_service:_JOB")
_RUNNING = _JOB.running


def _pages(data):
    """The page rows to save: [{page, detected_type, decision, scale_confirmed, note}], as the engineer screen sends them."""
    rows = data.get("pages")
    if not isinstance(rows, list) or not rows:
        raise ValueError("Choose at least one drawing page.")
    seen, clean = set(), []
    for row in rows:
        if not isinstance(row, dict) or type(row.get("page")) is not int or row["page"] < 1 or row["page"] in seen:
            raise ValueError("Each page needs a unique positive page number.")
        seen.add(row["page"])
        clean.append({"page": row["page"], "detected_type": str(row.get("detected_type", ""))[:80],
                      "decision": str(row.get("decision", "Confirm as detected"))[:80],
                      "scale_confirmed": row.get("scale_confirmed") is True, "note": str(row.get("note", ""))[:300]})
    return clean


def status(web, project):
    return _JOB.status(project)



def run_job(web, project_id: str, step, fields: dict, project: dict | None = None) -> dict | None:
    pages = fields["page_rows"]
    run_checks = fields["run_checks"]
    from backend import autonomous_tasks_service
    project = project if project is not None else web.project_by_id(project_id)
    if run_checks:
        # The checks' slowest part (the survey bearings) needs only the PDF: start it now, beside the page steps.
        threading.Thread(target=_warm_survey_bearings, args=(project,), daemon=True,
                         name="archie-survey-bearings").start()
    step("pages")
    web.save_page_decisions(web.project_by_id(project_id),
                            {"source_pdf": project.get("name", ""), "reviewed_at": now(), "pages": pages})
    step("drawings")
    prepared = web.start_without_ai_evidence(web.project_by_id(project_id))
    if not prepared.get("has_reasoning_packet"):
        raise RuntimeError("The drawings could not be prepared from these pages.")
    if run_checks:
        step("checks")
        autonomous_tasks_service.run_all(web, web.project_by_id(project_id))
    return {}


def start(web, project, data):
    pages = _pages(data)
    run_checks = data.get("run_checks", True) is not False
    fields = {"steps": [key for key, _ in STEPS if run_checks or key != "checks"],
              "pages": [row["page"] for row in pages], "page_rows": pages, "run_checks": run_checks,
              "requested_by": " ".join(str(data.get("requested_by") or "").split())[:80]}

    return _JOB.start(web, project, fields, lambda web, project_id, step: run_job(web, project_id, step, fields, project=project), action=data.get("action", "start"), expected_run_id=data.get("expected_run_id"))


def _warm_survey_bearings(project):
    """Read the drawing set's boundary bearings in the background; a failure only means the checks read them later."""
    from backend import survey_axis_service
    from pdf_pipeline.spatial_ocr import resolve_source_path
    try:
        packet_path = Path(project.get("packet") or "")
        if not packet_path.is_file():
            return
        packet = json.loads(packet_path.read_text(encoding="utf-8"))
        pdf = resolve_source_path(packet.get("pdf", ""), packet_path.parent)
        survey_axis_service.warm(project["review_dir"], pdf)
    except Exception:
        traceback.print_exc()
