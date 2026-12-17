"""Pass 2 of the PDF review on the server: read the values of one kind of information from every page pass 1 flagged.

For each extractor (ai/page_extraction.py), every page whose pass 1 reading lists that kind is rendered at 150 dpi
and sent to the AI on its own (large sheets as overlapping sections), through the same Codex CLI route as pass 1.
Replies are cached by image and extractor version, so a retry reads only what failed. Items are merged across
pages into findings, each checked against the page's text layer where it has one.

Findings are proposals. The operator accepts, edits or rejects each one; nothing here changes a calculation input.
A decision belongs to the run it was made on (same pass 1 readings, page images and extractor version) and is
ignored once those change.

Files in the job folder: page_extraction_job.json (progress), page_extraction.json (findings per kind),
page_extraction_decisions.json (the operator's decisions), page_extraction/ (images, page text, AI replies).
"""

from concurrent.futures import ThreadPoolExecutor, as_completed
import hashlib
import json
import math
from pathlib import Path
import struct
import subprocess
import threading
import time

from ai import equipment_heat
from ai.page_extraction import (EXTRACTORS, batch_prompt, build_prompt, merge, normalise_name, possible_duplicates,
                                printed_schedule, tiles, validate_reply)
from backend import ai_provider, page_inventory_service as pass1
from backend.job_runner import BackgroundJob, now, read_json, write_json

JOB_FILE = "page_extraction_job.json"
RESULT_FILE = "page_extraction.json"
DECISIONS_FILE = "page_extraction_decisions.json"
WORK_DIR = "page_extraction"
DPI = 150
TRANSIENT_READ_RETRIES = 2
TRANSIENT_RETRY_DELAYS = (1, 3)
STEPS = [("pages", "Choosing the pages"), ("read", "Reading values"), ("merge", "Merging across pages")]
_JOB = BackgroundJob(JOB_FILE, STEPS, "archie-page-extraction",
                     "Reading values stopped before it finished (the server was restarted). Retry to read the rest.",
                     entry="backend.page_extraction_service:_JOB")
_RUNNING = _JOB.running


def _transient_connection_error(error):
    """Whether an AI request failed in a way that is usually safe to retry unchanged."""
    message = " ".join(str(error).split()).casefold()
    return any(marker in message for marker in (
        "remote end closed connection", "remote disconnected", "connection reset",
        "connection aborted", "connection closed", "timed out", "temporary failure",
    ))


def png_size(path):
    with open(path, "rb") as handle:
        header = handle.read(24)
    return struct.unpack(">II", header[16:24])


# Pages not read for values: a render or photo shows what the schedule and plans already list, and read on their own
# they gave repeat items (Butcher Buffet's TVs and fridges) and half the reading calls (Casa Nova: 19 of 43 pages,
# none with an item not found elsewhere; 2026-10-24).
SKIPPED_PAGE_TYPES = {"render_or_photo"}


def flagged_pages(project, kind):
    """Pages whose pass 1 reading lists this kind of information (renders and photos left out)."""
    from backend import page_choice
    result = read_json(Path(project["review_dir"]) / pass1.RESULT_FILE)
    # Only pages the user chose on the check screen (all pages for a job from before it).
    pages = page_choice.keep(result.get("pages") or {}, page_choice.chosen_pages(project))
    return sorted(int(page) for page, row in pages.items()
                  if row.get("page_type") not in SKIPPED_PAGE_TYPES
                  and any(item.get("kind") == kind for item in row.get("information", [])))


def page_images(pdf, folder, pages, dpi=DPI):
    """{(page, section): (image path, section count)} at dpi; large pages as overlapping crops."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    signature = f"{pass1.pdf_signature(pdf)}|{dpi}"
    marker = read_json(folder / "rendered.json")
    if marker.get("signature") != signature:
        for old in folder.glob("*.png"):
            old.unlink()
        marker = {"signature": signature}
    result = {}
    for page in pages:
        whole = folder / f"page_{page:03d}.png"
        if not whole.is_file():
            subprocess.run(["pdftoppm", "-png", "-singlefile", "-f", str(page), "-l", str(page), "-r", str(dpi),
                            str(pdf), str(whole.with_suffix(""))], check=True, capture_output=True, timeout=600)
        sections = tiles(*png_size(whole))
        if len(sections) == 1:
            result[(page, 0)] = (whole, 1)
            continue
        for index, (x0, y0, x1, y1) in enumerate(sections):
            crop = folder / f"page_{page:03d}_s{index}.png"
            if not crop.is_file():
                subprocess.run(["pdftoppm", "-png", "-singlefile", "-f", str(page), "-l", str(page), "-r", str(dpi),
                                "-x", str(x0), "-y", str(y0), "-W", str(x1 - x0), "-H", str(y1 - y0),
                                str(pdf), str(crop.with_suffix(""))], check=True, capture_output=True, timeout=600)
            result[(page, index)] = (crop, len(sections))
    write_json(folder / "rendered.json", marker)
    return result


def page_texts(pdf, folder, pages):
    """The PDF's own text layer per page (empty for scans), kept to check readings against."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    texts = {}
    for page in pages:
        path = folder / f"page_{page:03d}.txt"
        if not path.is_file():
            result = subprocess.run(["pdftotext", "-f", str(page), "-l", str(page), "-layout", str(pdf), "-"],
                                    capture_output=True, text=True, timeout=300)
            path.write_text(result.stdout if result.returncode == 0 else "", encoding="utf-8")
        texts[page] = path.read_text(encoding="utf-8")
    return texts


def _cache_key(image, extractor, model, codes=None):
    digest = hashlib.sha256(Path(image).read_bytes()).hexdigest()
    with_codes = "|" + hashlib.sha256(json.dumps(codes, sort_keys=True).encode()).hexdigest() if codes else ""
    return hashlib.sha256(f"{digest}|{extractor['version']}|{model}{with_codes}".encode()).hexdigest()[:32]


def schedule_pages(pages, pass1_pages):
    """The pages pass 1 found to be schedules (by type, or a title naming a schedule): read first, for their codes."""
    found = []
    for page in pages:
        row = pass1_pages.get(str(page)) or {}
        if row.get("page_type") == "schedule" or "schedule" in str(row.get("title") or "").casefold():
            found.append(page)
    return found


def schedule_codes(readings):
    """{code: name} from the schedule pages' items (the first name read for each code)."""
    codes = {}
    for _page, _section, items in readings:
        for item in items:
            code = str(item.get("code") or "").strip()
            if code and code not in codes:
                codes[code] = str(item.get("name") or "").strip()
    return codes


def read_sections(extractor, images, cache_dir, provider, workers=None, on_done=None, batch=None, codes=None, check=None):
    """Read every section (cached per section). Returns ([(page, section, items)], {"page.section": reason}, calls).

    Sections not in the cache are read a few per call (pass1.pass2_batch_size()), each its own full-size image; each
    section's items are checked and cached on their own, and one left out of a reply is read again on its own."""
    from backend.job_runner import current_check
    check = check or current_check()
    cache_dir = Path(cache_dir)
    cache_dir.mkdir(parents=True, exist_ok=True)
    model = getattr(provider, "model", "") or "default"
    readings, failures, calls = [], {}, 0
    lock = threading.Lock()

    stopped = threading.Event()
    path_of = lambda key: cache_dir / f"{_cache_key(images[key][0], extractor, model, codes)}.json"

    def save(key, items, raw, together=None):
        page, section = key
        write_json(path_of(key), {"page": page, "section": section, "extractor": extractor["version"], "model": model,
                                  "read_at": now(), "items": items, "raw": raw,
                                  **({"read_with": [list(other) for other in together]} if together else {})})

    def one(key):
        check()
        page, section = key
        image, count = images[key]
        if stopped.is_set():  # the plan's usage limit was hit: further calls would fail the same way
            return [(key, None, stopped.reason)], 0
        for attempt in range(TRANSIENT_READ_RETRIES + 1):
            check()
            try:
                reply, raw = provider.propose(build_prompt(extractor, page, section, count, codes), image_paths=[image])
                items = validate_reply(extractor, reply)
                break
            except pass1.UsageLimitReached as error:
                stopped.reason = str(error)
                stopped.set()
                return [(key, None, str(error))], attempt + 1
            except Exception as error:
                if attempt < TRANSIENT_READ_RETRIES and _transient_connection_error(error):
                    time.sleep(TRANSIENT_RETRY_DELAYS[attempt])
                    continue
                return [(key, None, " ".join(str(error).split())[:400] or error.__class__.__name__)], attempt + 1
        save(key, items, raw)
        return [(key, items, None)], attempt + 1

    def several(keys):
        check()
        if len(keys) == 1:
            return one(keys[0])
        if stopped.is_set():
            return [(key, None, stopped.reason) for key in keys], 0
        try:
            reply, raw = provider.propose(batch_prompt(extractor, [(page, section, images[(page, section)][1]) for page, section in keys], codes),
                                          image_paths=[images[key][0] for key in keys])
        except pass1.UsageLimitReached as error:
            stopped.reason = str(error)
            stopped.set()
            return [(key, None, str(error)) for key in keys], 1
        except Exception as error:
            if "JSON" in str(error):          # the reply itself was unreadable: read each image on its own instead
                reply, raw = {}, {}
            elif _transient_connection_error(error):
                # The connection failed before a batch reply arrived. Recover each section on its own, with bounded
                # retries; do not make the operator retry the whole uncached batch manually.
                results, made = [], 1
                for key in keys:
                    rows, extra = one(key)
                    results.extend(rows)
                    made += extra
                return results, made
            else:
                reason = " ".join(str(error).split())[:400] or error.__class__.__name__
                return [(key, None, reason) for key in keys], 1
        answers = reply.get("images") if isinstance(reply, dict) and isinstance(reply.get("images"), dict) else {}
        results, made, again = [], 1, []
        for index, key in enumerate(keys, 1):
            try:
                items = validate_reply(extractor, answers.get(str(index)))
            except ValueError:
                again.append(key)
                continue
            save(key, items, {**{name: value for name, value in (raw or {}).items() if name != "reply_text"},
                              "reply_text": json.dumps(answers.get(str(index)), ensure_ascii=False)}, keys)
            results.append((key, items, None))
        for key in again:
            rows, extra = one(key)
            results.extend(rows)
            made += extra
        return results, made

    todo = []
    for key in sorted(images):
        cached = read_json(path_of(key))
        if "items" in cached:
            readings.append((key[0], key[1], cached["items"]))
        else:
            todo.append(key)
    size = batch or pass1.pass2_batch_size()
    chunks = [todo[index:index + size] for index in range(0, len(todo), size)]
    if on_done and readings:
        on_done(len(readings), len(images))
    with ThreadPoolExecutor(max_workers=max(1, workers if workers is not None else ai_provider.parallel_calls())) as pool:
        futures = [pool.submit(several, chunk) for chunk in chunks]
        for future in as_completed(futures):
            rows, made = future.result()
            with lock:
                calls += made
                for (page, section), items, failure in rows:
                    if items is None:
                        failures[f"{page}.{section}"] = failure
                    else:
                        readings.append((page, section, items))
                if on_done:
                    on_done(len(readings) + len(failures), len(images))
    return sorted(readings, key=lambda row: (row[0], row[1])), failures, calls


def run_fingerprint(extractor, project, images):
    """What a decision is tied to: the extractor version, pass 1's readings and the page images read."""
    pass1_result = read_json(Path(project["review_dir"]) / pass1.RESULT_FILE)
    digests = sorted((f"{page}.{section}", hashlib.sha256(Path(image).read_bytes()).hexdigest())
                     for (page, section), (image, _count) in images.items())
    return hashlib.sha256(json.dumps([extractor["version"], pass1_result.get("pages"), digests],
                                     sort_keys=True).encode()).hexdigest()[:24]


def _extractor(kind):
    if kind not in EXTRACTORS:
        raise ValueError(f"No extractor for {kind!r}. Available: {', '.join(sorted(EXTRACTORS))}.")
    return EXTRACTORS[kind]


def _auto_accept_clear_findings(root, kind, result):
    """Record clear text-backed equipment readings as accepted; leave uncertain rows for the operator."""
    if kind != "equipment_appliances":
        return 0
    run = result.get("run")
    if not run:
        return 0
    decisions = read_json(Path(root) / DECISIONS_FILE)
    rows = decisions.setdefault(kind, {})
    accepted = 0
    for finding in result.get("findings", []):
        if (finding.get("evidence") != "supported" or finding.get("text_match") is not True
                or finding.get("pictures_only") or finding.get("conflicts")):
            continue
        previous = rows.get(finding["id"], {})
        if previous.get("run") == run:
            continue
        rows[finding["id"]] = {
            "status": "accepted", "value": finding["value"], "run": run,
            "reviewer": "AI (text verified)", "source": "ai_high_confidence",
            "reason": "The item is supported by the drawing text and has no conflicting readings.", "at": now(),
        }
        accepted += 1
    if accepted:
        write_json(Path(root) / DECISIONS_FILE, decisions)
    return accepted


def rooms(project):
    """The job's room names, for assigning equipment to a room."""
    from backend import ai_preliminary_service
    try:
        proposal = ai_preliminary_service._proposal_for_resolution(ai_preliminary_service._paths(project), equipment=False)
    except Exception:
        return []
    return sorted(str(row.get("label")) for row in proposal.get("rooms", []) if isinstance(row, dict) and row.get("label"))


def suggested_room(location, room_names):
    """The room whose name appears in the printed location ("KITCHEN AREA" -> "Kitchen"), else ""."""
    text = f" {normalise_name(location)} "
    matches = [name for name in room_names if normalise_name(name) and f" {normalise_name(name)} " in text]
    return max(matches, key=len) if matches else ""


def status(web, project, kind="equipment_appliances"):
    extractor = _extractor(kind)
    job = _JOB.status(project)
    problem = job.pop("error", "")  # sent as "problem": the workspace treats an "error" field as a failed request
    result = read_json(Path(project["review_dir"]) / RESULT_FILE).get(kind, {})
    decisions = read_json(Path(project["review_dir"]) / DECISIONS_FILE).get(kind, {})
    room_names = rooms(project) if kind == "equipment_appliances" else []
    catalogue_coverage = None
    catalogue_rows = {}
    if kind == "equipment_appliances":
        from backend import equipment_catalogue_service
        catalogue_coverage = equipment_catalogue_service.resolve(project, room_names)
        catalogue_rows = {row["id"]: row for row in catalogue_coverage["records"]}
    findings = []
    for row in result.get("findings", []):
        decision = decisions.get(row["id"], {})
        if decision.get("run") != result.get("run"):
            decision = {}
        extra = {}
        if kind == "equipment_appliances":
            decided = decision.get("value") or {}
            extra = {"heat": {"heat_w": None, "rated_source": "Equipment catalogue", "needed": catalogue_rows.get(row["id"], {}).get("reasons", [])},
                     "catalogue_resolution": catalogue_rows.get(row["id"], {}),
                     "suggested_room": suggested_room(row["value"].get("location"), room_names),
                     "accepted_heat_w": catalogue_rows.get(row["id"], {}).get("sensible_total_w"),
                     "accepted_latent_w": catalogue_rows.get(row["id"], {}).get("latent_total_w"),
                     "from_data_sheet": decision.get("status") == "accepted" and equipment_heat.from_data_sheet(decided),
                     "in_calculation": catalogue_rows.get(row["id"], {}).get("status") in equipment_catalogue_service.COUNTED}
        automatic = catalogue_rows.get(row["id"], {}).get("status") in equipment_catalogue_service.COUNTED
        findings.append({**row, **extra, "status": "accepted" if automatic else decision.get("status", "proposed"), "decided_value": decision.get("value"),
                         "reviewer": decision.get("reviewer", ""), "reviewed_at": decision.get("at", "")})
    if kind == "equipment_appliances":
        for row_id, matches in possible_duplicates(findings).items():
            row = next(item for item in findings if item["id"] == row_id)
            row["possibly_same_as"] = [{"id": match["id"], "label": f"{match['value'].get('code', '')} {match['value'].get('name', '')}".strip()}
                                       for match in matches]
    if job.get("partial"):
        from backend.job_runner import recovery
        job["recovery"] = recovery("failed", "Some equipment sections could not be read. Completed readings are kept.")
    open_count = (catalogue_coverage["summary"]["no_value"] + catalogue_coverage["summary"]["no_room"]
                  if catalogue_coverage is not None else sum(1 for row in findings if row["status"] == "proposed"))
    return {**job, "problem": problem, "kind": kind, "label": extractor["label"], "pages": result.get("pages", []),
            "failures": result.get("failures", {}), "findings": findings, "open": open_count,
            "run": result.get("run", ""), "read_at": result.get("read_at", ""), "rooms": room_names,
            "equipment_coverage": catalogue_coverage}



def run_job(web, project_id: str, step, fields: dict, project: dict | None = None) -> dict | None:
    project = project if project is not None else web.project_by_id(project_id)
    root = Path(project["review_dir"])
    pdf = Path(str(project.get("pdf") or ""))
    kinds = fields["kinds"]
    provider = pass1._provider("pass2")
    job_path = _JOB.path(project)
    problems, totals = [], {}
    for kind in kinds:
        extractor = EXTRACTORS[kind]
        step("pages", f"Choosing the pages for {extractor['label'].lower()}")
        pages = flagged_pages(project, kind)
        images = page_images(pdf, root / WORK_DIR / "pages", pages)
        texts = page_texts(pdf, root / WORK_DIR / "text", pages)

        def progress(done, total):
            job = read_json(job_path)
            job.update({"sections_done": done, "section_count": total})
            write_json(job_path, job)

        step("read", f"Reading {extractor['label'].lower()} from {len(pages)} pages")
        pass1_pages = read_json(root / pass1.RESULT_FILE).get("pages") or {}
        recorded = ai_provider.recorded(provider, root, f"pass2:{kind}")
        cache = root / WORK_DIR / "replies" / kind
        # The schedule pages are read first; the other pages are then read with the schedule's codes, so a plan
        # label ("COMBI OVEN") comes back as the scheduled item (E06) instead of a second copy of it.
        first = set(schedule_pages(pages, pass1_pages)) if kind == "equipment_appliances" else set()
        ahead = {key: value for key, value in images.items() if key[0] in first}
        rest = {key: value for key, value in images.items() if key[0] not in first}
        readings, failures, calls = read_sections(extractor, ahead, cache, recorded,
                                                  on_done=lambda done, _total: progress(done, len(images))) if ahead else ([], {}, 0)
        # A schedule printed as text gives every code exactly (the AI's reading of it can miss or misread rows):
        # the plans are read with that list, and the merge ties readings to its rows.
        printed = (printed_schedule({page: texts.get(page, "") for page in first})
                   if kind == "equipment_appliances" else {})
        codes = {code: row["name"] for code, row in printed.items()} or schedule_codes(readings)
        more, more_failures, more_calls = read_sections(
            extractor, rest, cache, recorded, codes=codes or None,
            on_done=lambda done, _total: progress(len(ahead) + done, len(images))) if rest else ([], {}, 0)
        readings, calls = sorted(readings + more, key=lambda row: (row[0], row[1])), calls + more_calls
        failures = {**failures, **more_failures}
        step("merge")
        findings = merge(extractor, readings, texts, {int(page): row.get("page_type") for page, row in pass1_pages.items()},
                         schedule=printed)
        results = read_json(root / RESULT_FILE)
        results[kind] = {"schema_version": 1, "extractor": extractor["version"],
                         "run": run_fingerprint(extractor, project, images), "read_at": now(), "pages": pages,
                         "sections": len(images), "failures": failures, "findings": findings}
        write_json(root / RESULT_FILE, results)
        _auto_accept_clear_findings(root, kind, results[kind])
        totals[kind] = {"findings": len(findings), "calls": calls}
        if failures:
            pages_failed = sorted({int(key.split(".")[0]) for key in failures})
            problems.append(f"{extractor['label']}: {len(failures)} of {len(images)} page sections couldn't be read "
                            f"(pages {', '.join(map(str, pages_failed))}). First reason: {failures[min(failures)]}")
    step("merge")
    _start_skills(web, project_id)
    return {"kinds": totals, "partial": bool(problems), "problems": problems}


def start(web, project, data=None):
    """Read the values of every kind with an extractor (or data["kinds"]) in one run."""
    data = data or {}
    kinds = data.get("kinds") or list(EXTRACTORS)
    for kind in kinds:
        _extractor(kind)
    root = Path(project["review_dir"])
    pdf = Path(str(project.get("pdf") or ""))
    if not pdf.is_file():
        raise ValueError("The job's PDF isn't available on this computer, so its pages can't be read.")
    if not read_json(root / pass1.RESULT_FILE).get("pages"):
        raise ValueError("Read some pages first (pass 2 reads the pages it flags).")
    try:
        pass1._provider("pass2")
    except pass1.PageReadingUnavailable as error:
        if _JOB.status(project).get("status") not in {"queued", "running"}:
            write_json(_JOB.path(project), {"schema_version": 1, "status": "blocked", "error": str(error), "finished_at": now()})
        return status(web, project, kinds[0])

    fields = {"kinds": kinds, "sections_done": 0, "section_count": 0}
    started = _JOB.start(web, project, fields, lambda web, project_id, step: run_job(web, project_id, step, fields, project=project), action=data.get("action", "start"), expected_run_id=data.get("expected_run_id"))
    return {**status(web, project, kinds[0]), "deduplicated": bool(started.get("deduplicated"))}


def _check_equipment_numbers(value):
    """Rating, factor and the data sheet's heat to room, as numbers in range; a data-sheet figure names its source."""
    for field, low, high in (("rated_input_w", 0, None), ("heat_to_space_factor", 0, 1),
                             ("sensible_to_room_w", 0, None), ("latent_to_room_w", 0, None)):
        if value.get(field) in (None, ""):
            value[field] = None
            continue
        try:
            number = float(value[field])
        except (TypeError, ValueError):
            raise ValueError(f"{field.replace('_', ' ')} must be a number.") from None
        if not math.isfinite(number) or number < low or (high is not None and number > high) or (field == "rated_input_w" and number == 0):
            raise ValueError({"rated_input_w": "Rated power must be above 0 W.",
                              "heat_to_space_factor": "The heat-to-room factor must be between 0 and 1.",
                              "sensible_to_room_w": "The heat to the room must be above 0 W.",
                              "latent_to_room_w": "The moisture heat can't be negative."}[field])
        value[field] = number
    if "equipment_schedule" in value:
        from backend.equipment_catalogue_service import _schedule
        if not _schedule(value["equipment_schedule"]):
            raise ValueError("Provide 24 fractions from 0 to 1 for weekday, saturday, sunday and holiday; Sunday and holiday must match the shared calculation day type.")
    if "quantity" in value and (type(value["quantity"]) is not int or value["quantity"] <= 0):
        raise ValueError("Equipment quantity must be a positive whole number.")
    value["heat_reference"] = " ".join(str(value.get("heat_reference") or "").split())[:160]
    if value["latent_to_room_w"] is not None and value["sensible_to_room_w"] is None:
        raise ValueError("Enter the data sheet's heat to the room (sensible) with its moisture heat.")
    if value["sensible_to_room_w"] is not None and not value["heat_reference"]:
        raise ValueError("Say where the heat figure comes from (the data sheet's make and model).")


def review(web, project, data):
    """Accept (optionally with an edited value), or reject, one finding of the current run."""
    kind = data.get("kind", "equipment_appliances")
    _extractor(kind)
    current = status(web, project, kind)
    finding = next((row for row in current["findings"] if row["id"] == data.get("finding_id")), None)
    if not finding:
        raise ValueError("That finding isn't part of the current reading. Refresh and try again.")
    decision = data.get("decision")
    if decision not in {"accepted", "rejected"}:
        raise ValueError("Choose accept or reject.")
    value = data.get("value")
    if decision == "accepted":
        if value is None:
            if finding["conflicts"]:
                raise ValueError("The pages disagree on this item. Choose or edit the value before accepting it.")
            value = finding["value"]
        if not isinstance(value, dict) or not str(value.get("name", "")).strip():
            raise ValueError("An accepted item needs at least a name.")
        if kind == "equipment_appliances":
            _check_equipment_numbers(value)
    root = Path(project["review_dir"])
    decisions = read_json(root / DECISIONS_FILE)
    decisions.setdefault(kind, {})[finding["id"]] = {
        "status": decision, "value": value if decision == "accepted" else None, "run": current["run"],
        "reviewer": " ".join(str(data.get("reviewer") or "").split())[:80] or "Operator", "at": now()}
    write_json(root / DECISIONS_FILE, decisions)
    return status(web, project, kind)


def accepted(project, kind="equipment_appliances"):
    """The accepted values of the current run, for whatever uses them next (the calculation is not wired yet)."""
    root = Path(project["review_dir"])
    result = read_json(root / RESULT_FILE).get(kind, {})
    decisions = read_json(root / DECISIONS_FILE).get(kind, {})
    return [{"id": row["id"], "pages": row["pages"], **decisions[row["id"]]["value"]}
            for row in result.get("findings", [])
            if decisions.get(row["id"], {}).get("status") == "accepted" and decisions[row["id"]].get("run") == result.get("run")]


def _start_skills(web, project_id):
    """After the equipment: the AI answers the drawing tasks (scale, room outlines, walls…), then the skills run, each
    on its case file built from pass 1 and 2, so the room skills see the traced rooms. Without a provider for the
    drawing tasks, the skills start straight away."""
    if web is None:
        return
    from backend import drawing_tasks_service, skill_workflow_service
    project = web.project_by_id(project_id)
    try:
        drawing_tasks_service.start(web, project, then_skills=True)
        return
    except ValueError:
        pass
    try:
        skill_workflow_service.start_after_reading(web, project)
    except ValueError:
        pass


def start_after_pass1(web, project):
    """Pass 1 finished: read the values of every kind that has an extractor and flagged pages, then the skills."""
    kinds = [kind for kind in EXTRACTORS if flagged_pages(project, kind)]
    if kinds:
        try:
            start(web, project, {"kinds": kinds})
            return
        except ValueError:
            pass
    _start_skills(web, project["id"])
