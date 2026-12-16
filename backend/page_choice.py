"""Which pages of the PDF the user chose to have read: the one place that rule lives.

A job that went through the check screen has start_status; Start saves the pages the user kept as start_pages on the
job's record, in the same save that marks it started. Every reader that picks pages for AI work asks here, so a page
skipped on the check screen never reaches the AI.

A job from before the check screen has no start_status: chosen_pages() is None and every reader behaves as it always
did (all pages).
"""

import json
from pathlib import Path


def _decision_pages(project):
    """The saved page choice (reviewed_decisions.json) without its discarded pages, or None when none is saved."""
    path = Path(project.get("review_dir") or "") / "reviewed_decisions.json"
    if not project.get("review_dir") or not path.is_file():
        return None
    try:
        rows = json.loads(path.read_text(encoding="utf-8")).get("pages", [])
    except (OSError, ValueError, AttributeError):
        return None
    pages = {row["page"] for row in rows if isinstance(row, dict) and type(row.get("page")) is int
             and row.get("decision") != "Discard"}
    return pages or None


def chosen_pages(project):
    """The set of page numbers the user chose on the check screen, or None for a job that didn't go through it (and
    so reads every page, as before). A job that went through Start but has no start_pages (started before they were
    saved) falls back to its saved page choice; with neither, None."""
    if not isinstance(project, dict) or "start_status" not in project:
        return None
    pages = project.get("start_pages")
    if isinstance(pages, list):
        chosen = {page for page in pages if type(page) is int}
        if chosen:
            return chosen
    return _decision_pages(project)


def project_for_folder(root):
    """The saved job whose folder is root, or None (a folder no saved job names, e.g. a copy)."""
    from backend import web_app
    try:
        target = Path(root).resolve()
        for record in web_app.load_projects().values():
            if isinstance(record, dict) and record.get("review_dir") and Path(record["review_dir"]).resolve() == target:
                return record
    except (OSError, ValueError, TypeError):
        return None
    return None


def chosen_pages_for_folder(root):
    """chosen_pages() for the job that owns this folder; None when no saved job names it."""
    project = project_for_folder(root)
    return chosen_pages(project) if project else None


def keep(pages, chosen):
    """Only the chosen ones of pages (page numbers, or rows / readings keyed by page); all of them when chosen is None.
    A dict keyed by page number (int or digit string) stays a dict; a list of rows keeps rows whose "page" is chosen."""
    if chosen is None:
        return pages
    if isinstance(pages, (set, frozenset)):
        return {page for page in pages if page in chosen}
    if isinstance(pages, dict):
        return {key: value for key, value in pages.items() if str(key).isdigit() and int(key) in chosen}
    return [row for row in pages
            if (row.get("page") if isinstance(row, dict) else row) in chosen]
