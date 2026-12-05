"""Module-level jobs used by the process-worker tests."""

import os
import time

from backend.job_runner import BackgroundJob, checkpoint, read_json, write_json


QUICK_JOB = BackgroundJob("quick_job.json", [("work", "Working")], "quick-worker",
                          "Quick job interrupted", entry="tests.fixtures_job_worker:QUICK_JOB")
SLOW_JOB = BackgroundJob("slow_job.json", [("work", "Working")], "slow-worker",
                         "Slow job interrupted", entry="tests.fixtures_job_worker:SLOW_JOB")
CRASH_JOB = BackgroundJob("crash_job.json", [("work", "Working")], "crash-worker",
                          "Crash job interrupted", entry="tests.fixtures_job_worker:CRASH_JOB")


def run_job(web, project_id, step, fields):
    project = {"id": project_id, "review_dir": fields["review_dir"]}
    job = {"quick": QUICK_JOB, "slow": SLOW_JOB, "crash": CRASH_JOB}[fields["kind"]]
    path = job.path(project)
    record = read_json(path)
    record["ran_in"] = os.getpid()
    record["thread_name"] = __import__("threading").current_thread().name
    write_json(path, record)
    if fields["kind"] == "crash":
        os._exit(7)
    if fields.get("start_slow"):
        SLOW_JOB.start(web, project, {"kind": "slow", "review_dir": fields["review_dir"]},
                       lambda *args: None)
    if fields["kind"] == "slow":
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            checkpoint()
            time.sleep(.02)
    return {}
