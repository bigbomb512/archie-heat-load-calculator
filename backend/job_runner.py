"""A long job for one project, with its progress in a JSON file.

The workspace starts a job, polls its status, and can be closed or reloaded meanwhile.
Used by page_preparation_service and calculation_service.
"""

from datetime import datetime, timezone
import json
import importlib
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
import traceback
import uuid
import fcntl
from contextlib import ExitStack, contextmanager, nullcontext
from functools import wraps


class JobCancelled(BaseException):
    """Control flow: ordinary provider error handlers must not swallow cancellation."""


_context = threading.local()
_workers = {}


def out_of_process_enabled():
    return os.environ.get("ARCHIE_JOBS_OUT_OF_PROCESS") == "1"


def checkpoint():
    check = getattr(_context, "check", None)
    if check:
        check()


def current_check():
    return getattr(_context, "check", None) or (lambda: None)


def guarded_write(function):
    @wraps(function)
    def wrapped(*args, **kwargs):
        guard = getattr(_context, "guard", None)
        with guard() if guard else nullcontext():
            checkpoint()
            return function(*args, **kwargs)
    return wrapped


# Every step's file uses its own status words ("needs_review", "interrupted", "queued"...); step_state turns any of them
# into one of five, so the screens, the recovery buttons and the prerequisite checks agree on what a word means.
_ACTIVE = frozenset({"queued", "running", "working", "reading", "in_progress", "pending"})
_DONE = frozenset({"done", "complete", "completed", "confirmed", "ready", "needs_review", "provisional", "not_needed"})
_FAILED = frozenset({"failed", "error", "blocked", "interrupted"})


def step_state(status):
    """waiting, active, stopping, done or failed, for any step's own status word."""
    status = str(status or "").lower()
    return ("stopping" if status == "stopping" else "active" if status in _ACTIVE else "done" if status in _DONE
            else "failed" if status in _FAILED else "waiting")


def recovery(state, reason=""):
    kind = step_state(state)
    if kind == "done":
        return {"action": None, "label": "", "reason": reason}
    if kind == "stopping":
        return {"action": None, "label": "Restarting…", "reason": reason or "Waiting for in-flight work to finish or time out; saved results are kept."}
    if kind == "active":
        return {"action": "restart", "label": "Restart this step", "reason": reason}
    return {"action": "resume", "label": "Try again" if state in {"failed", "error", "interrupted", "stale"} else "Check and resume", "reason": reason}


def now():
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def read_json(path):
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    stage = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.stage")
    stage.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")
    os.replace(stage, path)


def write_json(path, value):
    guard = getattr(_context, "guard", None)
    if guard:
        with guard():
            _write_json(path, value)
    else:
        checkpoint()
        _write_json(path, value)


def _process_alive(pid):
    """True when a process with this id is running (another server process may own a job)."""
    if type(pid) is not int or pid <= 0:
        return False
    worker = _workers.get(pid)
    if worker is not None and worker.poll() is not None:
        _workers.pop(pid, None)
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def folder_busy(root: Path) -> bool:
    """A job in this folder is still running in another process."""
    root = Path(root)
    for path in (*root.glob("*_job.json"), root / "skill_workflow_control.json"):
        job = read_json(path)
        if any(pid != os.getpid() and _process_alive(pid)
               for pid in (job.get("pid"), job.get("worker_pid"))):
            return True
    return False


class BackgroundJob:
    """One job file per project; at most one run per folder across local server processes."""

    def __init__(self, file_name, steps, thread_name, interrupted_message, entry=None):
        self.file_name = file_name
        self.steps = list(steps)  # [(key, label)]
        self.labels = dict(self.steps)
        self.thread_name = thread_name
        self.interrupted_message = interrupted_message
        self.entry = entry
        self.lock = threading.RLock()
        self.running = set()
        self._held_locks = threading.local()
        self._project_locks = {}
        # Optional: hold(project) -> context manager held from the run's start until its worker has saved the view.
        self.run_hold = None

    def path(self, project):
        return Path(project["review_dir"]) / self.file_name

    def key(self, project):
        """Runs are tracked per job file (the project folder), not per project ID: two project
        entries can point at the same folder, and must not start two runs over one job file."""
        return str(self.path(project).resolve())

    @contextmanager
    def mutation_lock(self, project):
        # The file lock also serializes requests from another local server process.
        key = self.key(project)
        with self.lock:
            project_lock = self._project_locks.setdefault(key, threading.RLock())
        with project_lock:
            held = getattr(self._held_locks, "keys", set())
            if key in held:
                yield
                return
            lock_path = self.path(project).with_suffix(".lock")
            lock_path.parent.mkdir(parents=True, exist_ok=True)
            with lock_path.open("a") as handle:
                fcntl.flock(handle, fcntl.LOCK_EX)
                self._held_locks.keys = held | {key}
                try:
                    yield
                finally:
                    self._held_locks.keys = held
                    fcntl.flock(handle, fcntl.LOCK_UN)

    def status(self, project):
        job = read_json(self.path(project))
        if not job:
            return {"id": project["id"], "status": "none", "step_state": "waiting", "recovery": recovery("none")}
        alive = self._alive(project, job)
        if job.get("status") in {"queued", "running"} and not alive:
            # A run writes its outcome before it stops counting as alive, so read again: the first read may predate a
            # run that finished meanwhile, which is not an interrupted one (CI, 6-10 Dec 2026).
            job = read_json(self.path(project)) or job
            if job.get("status") in {"queued", "running"}:
                job = {**job, "status": "interrupted", "error": self.interrupted_message}
        if alive and job.get("restart_requested"):
            job = {**job, "status": "stopping"}
            age = time.time() - job.get("restart_requested_at", time.time())
            job["restart_stalled"] = age > job.get("request_limit_s", 600)
        reason = ("The previous request is taking longer than its expected timeout. Restart is still pending; no replacement has started."
                  if job.get("restart_stalled") else "")
        return {"id": project["id"], **job, "step_state": step_state(job.get("status")),
                "recovery": recovery(job.get("status"), reason)}

    def request_restart(self, project, expected_run_id=None):
        """Signal an existing worker without revalidating its now-unavailable inputs/provider."""
        with self.mutation_lock(project):
            current = read_json(self.path(project))
            if expected_run_id and current.get("job_id") != expected_run_id:
                return {**self.status(project), "deduplicated": True}
            alive = self._alive(project, current)
            if current.get("status") not in {"queued", "running"} or not alive:
                return None
            if not current.get("restart_requested"):
                current.update(restart_requested=True, restart_requested_at=time.time())
                _write_json(self.path(project), current)
            return {**self.status(project), "deduplicated": True}

    def _alive(self, project, job):
        return (self.key(project) in self.running
                or (job.get("pid") != os.getpid() and _process_alive(job.get("pid")))
                or _process_alive(job.get("worker_pid")))

    def _create(self, project, fields):
        first = self.steps[0][0]
        process_mode = self.entry and out_of_process_enabled()
        job = {"schema_version": 1, "job_id": uuid.uuid4().hex, "status": "running", "step": first,
               "step_label": self.labels[first], "started_at": now(),
               "pid": None if process_mode else os.getpid(), **fields}
        if process_mode:
            job["_field_keys"] = list(fields)
            if os.environ.get("ARCHIE_JOB_WORKER") == "1":
                job["worker_pid"] = os.getpid()
        _write_json(self.path(project), job)
        if not process_mode:
            self.running.add(self.key(project))
        return job

    def _spawn(self, project, job):
        path = self.path(project)
        log = path.with_name(f"{Path(self.file_name).stem}.log")
        command = [sys.executable, "-m", "backend.job_worker", "--job", self.entry,
                   "--project-id", project["id"], "--review-dir", str(project["review_dir"]),
                   "--job-id", job["job_id"]]
        with log.open("a", encoding="utf-8") as handle:
            worker = subprocess.Popen(command, cwd=Path(__file__).resolve().parent.parent,
                                      start_new_session=True, stdout=handle, stderr=handle)
        _workers[worker.pid] = worker
        job["worker_pid"] = worker.pid
        _write_json(path, job)

    def start(self, web, project, fields, work, action="start", expected_run_id=None):
        checkpoint()
        with self.mutation_lock(project):
            current = read_json(self.path(project))
            if action == "restart" and expected_run_id and current.get("job_id") != expected_run_id:
                return {**self.status(project), "deduplicated": True}
            if current.get("status") in {"queued", "running"} and self._alive(project, current):
                if action == "restart" and not current.get("restart_requested"):
                    current.update(restart_requested=True, restart_requested_at=time.time())
                    _write_json(self.path(project), current)
                return {**self.status(project), "deduplicated": True}
            job = self._create(project, fields)
            if self.entry and out_of_process_enabled():
                self._spawn(project, job)
                return self.status(project)
        threading.Thread(target=self._run, args=(web, project, job["job_id"], fields, work),
                         daemon=True, name=self.thread_name).start()
        return self.status(project)

    def run_in_this_process(self, web, project, job_id):
        module_name = self.entry.split(":", 1)[0]
        run_job = importlib.import_module(module_name).run_job
        while True:
            with self.mutation_lock(project):
                job = read_json(self.path(project))
                if job.get("job_id") != job_id:
                    return False
                job["pid"] = os.getpid()
                _write_json(self.path(project), job)
            fields = {key: job[key] for key in job["_field_keys"]}
            replacement = self._run(web, project, job_id, fields,
                                    lambda web, project_id, step: run_job(web, project_id, step, fields))
            if not replacement:
                return True
            job_id = replacement

    def _run(self, web, project, job_id, fields, work):
        with ExitStack() as held:
            if self.run_hold is not None:
                held.enter_context(self.run_hold(project))
            return self._run_held(web, project, job_id, fields, work, held)

    def _run_held(self, web, project, job_id, fields, work, held):
        started = time.monotonic()
        path = self.path(project)

        def check():
            job = read_json(path)
            if job.get("job_id") != job_id or job.get("restart_requested"):
                raise JobCancelled()

        @contextmanager
        def guard():
            with self.mutation_lock(project):
                check()
                yield

        timing, current = {}, [self.steps[0][0], started]  # seconds per finished step, in run order
        last_view_refresh = None

        def close_step():
            key, since = current
            if key is not None:
                timing[key] = round(timing.get(key, 0) + time.monotonic() - since, 1)

        def step(key, label=None):
            nonlocal last_view_refresh
            with guard():
                changed = key != current[0]
                close_step()
                current[:] = [key, time.monotonic()]
                job = read_json(path)
                job.update(step=key, step_label=label or self.labels[key], timing=dict(timing))
                _write_json(path, job)
            if changed and os.environ.get("ARCHIE_JOB_WORKER") == "1":
                refreshed_at = time.monotonic()
                if last_view_refresh is None or refreshed_at - last_view_refresh >= 30:
                    last_view_refresh = refreshed_at
                    try:
                        from backend import ai_preliminary_service, fingerprint_cache
                        fingerprint_cache.warm(Path(project["review_dir"]))
                        ai_preliminary_service.save_workspace_view(web, project)
                    except Exception:
                        traceback.print_exc()

        _context.check, _context.guard = check, guard
        outcome = {}
        try:
            extra = work(web, project["id"], step) or {}
            check()
            outcome = {"status": "done", **extra}
        except JobCancelled:
            outcome = {"status": "interrupted"}
        except Exception as error:
            traceback.print_exc()
            outcome = {"status": "failed", "error": str(error) or error.__class__.__name__}
        finally:
            _context.check = _context.guard = None
            replacement = None
            with self.mutation_lock(project):
                job = read_json(path)
                if job.get("job_id") == job_id:
                    if job.get("restart_requested"):
                        replacement = self._create(project, fields)
                    else:
                        close_step()
                        job.update(outcome, finished_at=now(), seconds=round(time.monotonic() - started, 1),
                                   timing=dict(timing))
                        _write_json(path, job)
                        self.running.discard(self.key(project))
                else:
                    self.running.discard(self.key(project))
            if replacement:
                if os.environ.get("ARCHIE_JOB_WORKER") == "1":
                    return replacement["job_id"]
                threading.Thread(target=self._run, args=(web, project, replacement["job_id"], fields, work),
                                 daemon=True, name=self.thread_name).start()

            elif outcome.get("status") == "done" and os.environ.get("ARCHIE_JOB_WORKER") == "1":
                root = Path(project["review_dir"])
                try:
                    from backend import job_service
                    job_service._saved_result_facts(root)
                except Exception:
                    traceback.print_exc()
                try:
                    from backend import fingerprint_cache
                    fingerprint_cache.warm(root)
                except Exception:
                    traceback.print_exc()
                try:
                    from backend import ai_preliminary_service
                    ai_preliminary_service.save_workspace_view(web, project)
                except Exception:
                    traceback.print_exc()
                # The view the pages wait for is saved: range work (run_hold) may go on, and the Report page's setpoint
                # comparison (about 15 s) is worked out in a process of its own, after the save so it doesn't slow it
                # (fix wave C), rather than on the page's first view.
                held.close()
                if self.file_name == "calculation_job.json" and fields.get("phase") == "full":
                    try:
                        from backend import setpoint_comparison_service
                        setpoint_comparison_service.precompute_in_background(project)
                    except Exception:
                        traceback.print_exc()
            held.close()

            if not replacement and outcome.get("status") == "done" and self.file_name in {
                    "new_job_job.json", "page_preparation_job.json", "page_inventory_job.json",
                    "page_extraction_job.json", "drawing_tasks_job.json", "phase1_supervisor_job.json",
                    "calculation_job.json"} and web is not None:
                try:
                    from backend.calculation_service import maybe_start_phase1
                    maybe_start_phase1(web, project)
                except Exception:
                    traceback.print_exc()
            return None
