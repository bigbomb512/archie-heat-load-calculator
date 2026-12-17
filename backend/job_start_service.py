"""The check screen between upload and reading: its data, and the Start button that starts the AI once.

A new upload is held (start_status "awaiting_start") after the free local read of the PDF. check() lists the PDF's
pages with plain names and what each is read for, marking the pages Archie would read by default. start() saves the
user's page choice and optional typed site address, then starts page preparation, page reading and the skills,
exactly once however many times it is pressed. A job without start_status is an older job that has already started.
"""

from pathlib import Path
import re
import threading
from urllib.parse import urlencode

from ai import site_location_resolution
from backend import job_service, new_job_service, page_choice, page_inventory_service, page_preparation_service, skill_workflow_service
from backend.job_runner import read_json, write_json

SITE_FILE = "site_location_resolution.json"
# Page kind -> (plain name, what Archie reads it for).
KINDS = {
    "floor_plan": ("Floor plan", "rooms and windows"),
    "site_plan": ("Site plan", "north and site"),
    "elevation": ("Elevations", "heights"),
    "section": ("Section", "ceilings"),
    "roof_plan": ("Roof plan", "roof"),
    "reflected_ceiling_plan": ("Ceiling plan", "ceilings"),
    "cover_or_drawing_list": ("Cover page", "not needed"),
    "document_repository_cover": ("Cover page", "not needed"),
}
SCHEDULE_TYPES = {"equipment_or_fixture_schedule", "schedule"}
FLOOR_NAME = re.compile(r"\b(lower ground|upper ground|ground|first|second|third|fourth|fifth|basement|mezzanine|"
                        r"level\s+\w+)\b", re.I)
# One Start at a time, so two requests (double click, two tabs) can't both see the job as held.
_LOCK = threading.Lock()


def _label(sheet):
    """(plain page name, what it's read for); "Page N" and "not needed" for a page of no known kind."""
    kind, title = sheet.get("type", ""), str(sheet.get("title") or "")
    if kind == "floor_plan":
        floor = FLOOR_NAME.search(title)
        if floor:
            return " ".join(floor.group(1).split()).capitalize() + " floor plan", KINDS[kind][1]
    if kind in SCHEDULE_TYPES and re.search(r"\b(window|door|glazing)", title, re.I):
        return "Window & door schedule", "glass sizes"
    return KINDS.get(kind, (f"Page {sheet['page']}", "not needed"))


def _thumbnails(project):
    """{page: thumbnail path inside the job folder} from the job's packet.json."""
    packet = read_json(Path(project.get("packet") or "")) if project.get("packet") else {}
    return {row["page"]: row["path"] for row in packet.get("thumbnails") or []
            if isinstance(row, dict) and type(row.get("page")) is int and row.get("path")}


def thumbnail_path(project, page):
    """The page's thumbnail file, from the packet only, or None when the packet has none inside the job folder."""
    relative = _thumbnails(project).get(page)
    if not relative or not project.get("review_dir"):
        return None
    root = Path(project["review_dir"]).resolve()
    candidate = (root / relative).resolve()
    try:
        candidate.relative_to(root)
    except ValueError:
        return None
    return candidate if candidate.suffix.lower() == ".png" and candidate.is_file() else None


def _sheets(web, project):
    return web.analysis_response(project).get("sheets", [])


def check(web, project):
    """The check screen's data: whether the local read has finished, and the pages with the default choice."""
    analysed = bool(project.get("analysed") and project.get("packet"))
    error = ""
    if not web.awaiting_start(project):
        state = "started"
    else:
        run = new_job_service.status(web, project)
        if run.get("state") in {"running", "stopping"}:
            state = "reading"
        elif run.get("state") == "failed":
            state, error = "failed", run.get("error", "")
        elif analysed:
            state = "ready"
        elif run.get("state") == "not_started":
            # The server restarted after upload, before the local read began: nothing will read it on its own.
            state, error = "failed", "Reading the PDF didn't start."
        else:
            state = "reading"
    pages = []
    if analysed and state != "reading":
        sheets = _sheets(web, project)
        chosen = (page_choice.chosen_pages(project) or web.selected_pages(project)) if state == "started" else None
        if chosen is None:
            chosen = [row["page"] for row in new_job_service.default_pages(web, project)]
        thumbnails = _thumbnails(project)
        for sheet in sheets:
            label, purpose = _label(sheet)
            pages.append({"page": sheet["page"], "title": str(sheet.get("title") or ""), "label": label,
                          "purpose": purpose, "read": sheet["page"] in chosen,
                          "thumbnail": ("/api/page-thumbnail?" + urlencode({"project_id": project["id"], "page": sheet["page"]})
                                        if sheet["page"] in thumbnails else "")})
    return {"state": state, "error": error, "page_count": int(project.get("pages") or len(pages)),
            "pages": pages, "address_found": ""}


def _chosen_pages(sheets, raw):
    """The chosen page numbers, checked: each one in the PDF, and at least one floor plan when the local read found
    any. A scanned set whose pages it couldn't classify has none, and any choice of its pages may start."""
    by_page = {sheet["page"]: sheet for sheet in sheets}
    pages = raw if isinstance(raw, list) else []
    if not pages:
        raise ValueError("Choose at least one floor plan to read.")
    for page in pages:
        if type(page) is not int or page not in by_page:
            raise ValueError(f"Page {page} isn't in this PDF.")
    chosen = sorted(set(pages))
    has_floor_plan = any(sheet.get("type") == "floor_plan" for sheet in sheets)
    if has_floor_plan and not any(by_page[page].get("type") == "floor_plan" for page in chosen):
        raise ValueError("Choose at least one floor plan to read.")
    return [by_page[page] for page in chosen]


def _confirmed_site(project, address):
    """The site location record with the typed address confirmed (checked before anything is saved)."""
    current = read_json(Path(project["review_dir"]) / SITE_FILE)
    return site_location_resolution.validate_site_location_resolution({**current, "confirmed_address": address})


def _discarded(sheet):
    """A page skipped on the check screen: discarded, so it is left out of the AI packet and the page readers."""
    return {**new_job_service.page_decision(sheet), "decision": "Discard"}


def start(web, project, data):
    """Start reading the chosen pages. data: {"pages": [int, ...], "site_address": str | None}."""
    data = data or {}
    with _LOCK:
        project = web.project_by_id(project["id"])
        if not web.awaiting_start(project):
            return check(web, project)          # already started: a second click or tab starts nothing
        state = check(web, project)["state"]
        if state == "failed":
            raise ValueError("Reading the PDF stopped.")
        if state != "ready":
            raise ValueError("Archie is still reading the PDF. Try again in a few seconds.")
        sheets = _chosen_pages(_sheets(web, project), data.get("pages"))
        raw_address = data.get("site_address")
        address = " ".join(raw_address.split()) if isinstance(raw_address, str) else ""
        site = _confirmed_site(project, address) if address else None
        chosen = {sheet["page"] for sheet in sheets}
        # Every page gets a decision: a page left out would count as "Confirm as detected" and still reach the AI
        # readers, so a skipped page is discarded, as the review page's Discard does.
        rows = [new_job_service.page_decision(sheet) if sheet["page"] in chosen else _discarded(sheet)
                for sheet in _sheets(web, project)]
        # A held job has never prepared its pages, so any preparation record found after a failure is this Start's.
        preparation_record = page_preparation_service._JOB.path(project)
        had_record = preparation_record.exists()
        # Saved first, so any later request sees the job as started; the chosen pages go in the same save, as the one
        # record of which pages the user chose (backend/page_choice.py).
        web.update_project({"id": project["id"], "start_status": "started", "start_pages": sorted(chosen)})
        try:
            project = web.project_by_id(project["id"])
            if site is not None:
                job_service.save_job_setup(project, {"address": address})
                write_json(Path(project["review_dir"]) / SITE_FILE, site)
            page_preparation_service.start(web, project, {"pages": rows, "requested_by": "Start"})
        except BaseException:
            # Nothing is running: put the job back on the check screen so Start can be pressed again. The preparation
            # record this Start wrote goes too, or the check screen would read it as a failed read of the PDF.
            if not had_record:
                preparation_record.unlink(missing_ok=True)
            web.update_project({"id": project["id"], "start_status": "awaiting_start"}, removed=("start_pages",), undo_start=True)
            raise
        page_inventory_service.start_after_analysis(web, project, pages=sorted(chosen))
        skill_workflow_service.start_after_analysis(web, project)
    return check(web, web.project_by_id(project["id"]))
