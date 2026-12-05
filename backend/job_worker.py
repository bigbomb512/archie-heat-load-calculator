"""Run one file-backed BackgroundJob in a child Python process."""

import argparse
import importlib
import os

from backend.job_runner import read_json


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--job", required=True)
    parser.add_argument("--project-id", required=True)
    parser.add_argument("--review-dir", required=True)
    parser.add_argument("--job-id", required=True)
    args = parser.parse_args(argv)
    os.environ["ARCHIE_JOB_WORKER"] = "1"
    from backend import web_app as web
    module_name, attribute = args.job.split(":", 1)
    job = getattr(importlib.import_module(module_name), attribute)
    try:
        project = web.project_by_id(args.project_id)
    except ValueError:
        project = None
    if project is None:
        project = {"id": args.project_id, "review_dir": args.review_dir}
    elif not project.get("review_dir"):
        project = {**project, "review_dir": args.review_dir}
    if read_json(job.path(project)).get("job_id") != args.job_id:
        return 1
    return 0 if job.run_in_this_process(web, project, args.job_id) else 1


if __name__ == "__main__":
    import sys
    sys.exit(main(sys.argv[1:]))
