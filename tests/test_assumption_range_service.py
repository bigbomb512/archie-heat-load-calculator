"""Assumption range cases on disposable jobs; no cooling calculation is run."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest import mock

from ai import construction_u_values
from tests import user_calculation_lock
from backend import ai_preliminary_service, assumption_range_service as service, contractor_report


def write(root, name, value):
    (root / name).write_text(json.dumps(value), encoding="utf-8")


def read(root, name):
    return json.loads((root / name).read_text(encoding="utf-8"))


class Job(unittest.TestCase):
    def setUp(self):
        user_calculation_lock.isolate(self)
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "job"
        self.root.mkdir()
        self.project = {"id": "job", "review_dir": str(self.root), "name": "Test house"}
        self.report = {"included_scope_peak": {"final_design_total_kw": 9.0},
                       "preliminary_input_set_fingerprint": "first"}
        write(self.root, ai_preliminary_service._paths(self.project)["report"].name, self.report)
        self.set_surfaces(windows=[{"source": "assumption pack"}], walls=True, roof=True)
        write(self.root, "reviewer_room_geometry.json", {"page_north": {
            "1": {"plan_up_azimuth_deg": 20, "declaration_source": "ai_determined"},
            "2": {"plan_up_azimuth_deg": 350, "declaration_source": "ai_determined"}}})
        write(self.root, "room_use_resolution.json", {"dwelling_context": {"is_dwelling": True}})
        rows = []
        for unknown in service.load_cases()["unknowns"]:
            for case in unknown["cases"]:
                change = case["change"]
                if change["kind"] == "construction" and change.get("construction_id"):
                    rows.append({"id": change["construction_id"], "surface": change["surface"],
                                 "section": "Frame walls" if change["surface"] == "wall" else "Pitched roofs",
                                 "name": case["label"], "u_value_w_m2k": 0.5 + len(rows) * 0.2})
        patcher = mock.patch.object(construction_u_values, "load_table", return_value={"constructions": rows})
        patcher.start()
        self.addCleanup(patcher.stop)

    def set_surfaces(self, *, windows=(), walls=False, roof=False):
        envelope = ([{"kind": "opaque_wall", "boundary_method": "external"}] if walls else [])
        envelope += ([{"kind": "roof"}] if roof else [])
        write(self.root, "ai_preliminary_input_set.json", {"material": {"hourly_load_model": {
            "rooms": [{"cooling_load": {"envelope_surfaces": envelope, "glazing_surfaces": list(windows)}}]}}})

    def unknowns(self):
        return {row["key"]: row for row in service.open_unknowns(self.root, self.report)}


class OpenUnknownsTests(Job):
    def test_windows_answer_and_certificates(self):
        self.assertTrue(self.unknowns()["windows"]["open"])
        write(self.root, "glazing_answers.json", {"all": {"u_value_w_m2k": 3.0, "shgc": 0.4}})
        self.assertFalse(self.unknowns()["windows"]["open"])
        self.assertTrue(self.unknowns()["windows"]["answered"])
        (self.root / "glazing_answers.json").unlink()
        self.set_surfaces(windows=[{"source": "NatHERS certificate"}, {"glazing_source": "WERS certificate"}])
        self.assertFalse(self.unknowns()["windows"]["open"])
        self.set_surfaces(windows=[{"source": "certificate"}, {"source": "assumption pack"}])
        self.assertTrue(self.unknowns()["windows"]["open"])

    def test_construction_requires_surface_and_no_answer(self):
        self.set_surfaces(walls=False, roof=False)
        self.assertFalse(self.unknowns()["wall"]["open"])
        self.assertFalse(self.unknowns()["roof"]["open"])
        self.set_surfaces(walls=True, roof=True)
        self.assertTrue(self.unknowns()["wall"]["open"])
        self.assertTrue(self.unknowns()["roof"]["open"])
        write(self.root, "construction_answers.json", {"wall": {"all": {"construction_id": "wall"}},
                                                        "roof": {"rooms": {"Living": {"construction_id": "roof"}}}})
        for key in ("wall", "roof"):
            self.assertFalse(self.unknowns()[key]["open"])
            self.assertTrue(self.unknowns()[key]["answered"])

    def test_ai_north_becomes_answered_when_reviewer_declares_it(self):
        self.assertTrue(self.unknowns()["north"]["open"])
        write(self.root, "reviewer_room_geometry.json", {"page_north": {
            "1": {"plan_up_azimuth_deg": 20, "source": "reviewer_typed_page_up_bearing"}}})
        self.assertFalse(self.unknowns()["north"]["open"])
        self.assertTrue(self.unknowns()["north"]["answered"])


class RunTests(Job):
    def test_two_processes_never_run_ranges_at_once(self):
        events = Path(self.temp.name) / "range-events.txt"
        ready = [Path(self.temp.name) / f"ready-{index}" for index in range(2)]
        script = """
import os
from pathlib import Path
import sys
import time
from backend.assumption_range_service import _one_range_at_a_time

events, own_ready, other_ready = map(Path, sys.argv[1:])
own_ready.touch()
deadline = time.monotonic() + 10
while not other_ready.exists():
    if time.monotonic() > deadline:
        raise TimeoutError("Other process did not become ready")
    time.sleep(0.01)
with _one_range_at_a_time():
    with events.open("a", encoding="utf-8") as log:
        log.write(f"start {os.getpid()} {time.monotonic()}\\n")
    time.sleep(0.5)
    with events.open("a", encoding="utf-8") as log:
        log.write(f"end {os.getpid()} {time.monotonic()}\\n")
"""

        def run_child(index):
            return subprocess.run([sys.executable, "-c", script, str(events),
                                   str(ready[index]), str(ready[1 - index])],
                                  capture_output=True, text=True, timeout=30)

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(run_child, range(2)))
        for result in results:
            self.assertEqual(result.returncode, 0, result.stderr)
        intervals = {}
        for line in events.read_text(encoding="utf-8").splitlines():
            event, pid, timestamp = line.split()
            intervals.setdefault(pid, {})[event] = float(timestamp)
        self.assertEqual(len(intervals), 2)
        self.assertTrue(all(set(interval) == {"start", "end"} for interval in intervals.values()))
        first, second = sorted(intervals.values(), key=lambda interval: interval["start"])
        self.assertLessEqual(first["end"], second["start"])

    def test_range_runs_as_a_background_job_and_refuses_a_second_start(self):
        release = threading.Event()
        entered = threading.Event()

        def wait_for_release(_project):
            entered.set()
            release.wait(5)

        with mock.patch.dict("os.environ", {"ARCHIE_JOBS_OUT_OF_PROCESS": "0"}), \
             mock.patch.object(service, "_run_logged", side_effect=wait_for_release):
            try:
                self.assertEqual(service._JOB.entry, "backend.assumption_range_service:_JOB")
                self.assertTrue(service._start(self.project))
                self.assertTrue(entered.wait(5))
                self.assertFalse(service._start(self.project))
            finally:
                release.set()
            deadline = time.monotonic() + 5
            while service._JOB.status(self.project)["status"] != "done" and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertEqual(service._JOB.status(self.project)["status"], "done")

    def test_full_load_does_not_wait_for_range_runs(self):
        """Task 3.6. A range case is a full calculation competing with the user's full load for the machine, and a range
        started on the old result used to run all its cases before the new result's range could start. The range's case
        in flight stops when the full load starts, no case runs while it does, and the range is then worked out for the
        new result, not the one it started on. The case here stands in for a slow one: it only reaches the stopping points a
        real case reaches at each file it writes (job_runner.checkpoint), and it would run for 4 s if not stopped."""
        from backend import calculation_service, job_runner
        events, lock = [], threading.Lock()
        first_case = threading.Event()

        def note(*event):
            with lock:
                events.append(event)

        def slow_case(copy, *_project):
            report = read(Path(copy), "hourly_ai_preliminary_load_report.json")
            fingerprint = report["preliminary_input_set_fingerprint"]
            note("case-start", fingerprint)
            first_case.set()
            outcome = "case-stopped"
            try:
                deadline = time.monotonic() + (4 if fingerprint == "first" else 0)
                while time.monotonic() < deadline:
                    job_runner.checkpoint()
                    time.sleep(0.01)
                outcome = "case-done"
            finally:
                note(outcome, fingerprint)
            return report["included_scope_peak"]["final_design_total_kw"]

        def full_load(_web, _project_id, step, fields, project=None):
            note("calc-start")
            step("calculate")
            time.sleep(1)
            write(self.root, "hourly_ai_preliminary_load_report.json",
                  {"included_scope_peak": {"final_design_total_kw": 9.5}, "preliminary_input_set_fingerprint": "second"})
            note("calc-end")
            return {"phase": fields["phase"], "total_kw": 9.5}

        def wait_for(job, deadline_s=15):
            deadline = time.monotonic() + deadline_s
            while job.status(self.project)["status"] in {"queued", "running", "stopping"} and time.monotonic() < deadline:
                time.sleep(0.02)
            return job.status(self.project)["status"]

        with mock.patch.dict("os.environ", {"ARCHIE_JOBS_OUT_OF_PROCESS": "0"}), \
             mock.patch.object(service, "_calculate", side_effect=slow_case), \
             mock.patch.object(calculation_service, "_run_calculation", side_effect=full_load):
            self.assertTrue(service._start(self.project))
            self.assertTrue(first_case.wait(5))
            calculation_service.start(None, self.project, {"phase": "full", "reviewer": "Sam"})
            self.assertEqual(wait_for(calculation_service._JOB), "done")
            self.assertEqual(wait_for(service._JOB), "done")

        order = [event[0] for event in events]
        calc_start, calc_end = order.index("calc-start"), order.index("calc-end")
        # The case in flight when the load started stopped before the load finished.
        self.assertIn(("case-stopped", "first"), events[calc_start:calc_end], events)
        # No case started while the load ran; every case after it is for the new result.
        self.assertNotIn("case-start", order[calc_start:calc_end], events)
        self.assertTrue(all(event[1] == "second" for event in events[calc_end + 1:] if event[0].startswith("case")), events)
        state = read(self.root, service.CACHE_NAME)
        self.assertEqual(state["status"], "calculated")
        self.assertEqual(state["key"], service._key(read(self.root, "hourly_ai_preliminary_load_report.json")))
        self.assertEqual(state["saved_kw"], 9.5)

    def test_every_case_changes_only_its_copy(self):
        originals = {path.name: path.read_bytes() for path in self.root.iterdir() if path.is_file()}
        cases = {case["id"]: case["change"] for unknown in service.load_cases()["unknowns"]
                 for case in unknown["cases"]}
        seen = {}

        def calculate(copy, *_project):
            copy = Path(copy)
            glass = read(copy, "glazing_answers.json") if (copy / "glazing_answers.json").exists() else {}
            construction = read(copy, "construction_answers.json") if (copy / "construction_answers.json").exists() else {}
            north = read(copy, "reviewer_room_geometry.json")["page_north"]
            # A wall or roof case is its U-value typed in, with no handbook construction_id (see the cases file).
            walls = (construction.get("wall") or {}).get("all") or {}
            roofs = (construction.get("roof") or {}).get("all") or {}
            for answer in (walls, roofs):
                if answer:
                    self.assertEqual(answer["construction_id"], "")
            signature = (glass.get("all", {}).get("u_value_w_m2k"),
                         ("wall", walls.get("u_value_w_m2k")) if walls else None,
                         ("roof", roofs.get("u_value_w_m2k")) if roofs else None,
                         north["1"]["plan_up_azimuth_deg"])
            for case_id, change in cases.items():
                if change["kind"] == "glazing" and signature[0] == change["u_value_w_m2k"]:
                    self.assertEqual(glass["all"]["shgc"], change["shgc"])
                    seen[case_id] = True
                    return 9.0 + change["shgc"]
                if change["kind"] == "construction" and (change["surface"], change["u_value_w_m2k"]) in signature[1:3]:
                    seen[case_id] = True
                    return 9.0 + change["u_value_w_m2k"]
                if change["kind"] == "north" and signature[3] == 200:
                    self.assertEqual(north["2"]["plan_up_azimuth_deg"], 170)
                    seen[case_id] = True
                    return 9.8
            return 9.0

        with mock.patch.object(service, "_calculate", side_effect=calculate):
            result = service.run(self.project)
        self.assertEqual(result["status"], "calculated")
        self.assertEqual(result["total_cases"], 1 + len(cases))
        self.assertEqual(result["cases"][0]["case_id"], "baseline")
        self.assertEqual(set(seen), set(cases))
        self.assertEqual({path.name: path.read_bytes() for path in self.root.iterdir()
                          if path.name in originals}, originals)

    def test_one_failed_case_does_not_stop_the_rest(self):
        calls = 0

        def calculate(copy, *_project):
            nonlocal calls
            calls += 1
            glass = read(Path(copy), "glazing_answers.json") if (Path(copy) / "glazing_answers.json").exists() else {}
            if glass.get("all", {}).get("u_value_w_m2k") == 2.9:
                raise RuntimeError("case failed")
            return 9.0

        with mock.patch.object(service, "_calculate", side_effect=calculate):
            with self.assertLogs(service.__name__, "ERROR"):
                result = service.run(self.project)
        self.assertEqual(result["status"], "calculated")
        self.assertEqual(calls, result["total_cases"])
        failed = next(row for row in result["cases"] if row["case_id"] == "double_low_e")
        self.assertIn("RuntimeError: case failed", failed["error"])
        self.assertIn("kw", result["cases"][-1])

    def test_changed_baseline_stops_before_alternatives(self):
        with mock.patch.object(service, "_calculate", return_value=9.021) as calculate:
            result = service.run(self.project)
        self.assertEqual(result["status"], "inputs_changed")
        self.assertEqual(result["baseline_kw"], 9.021)
        self.assertEqual(len(result["cases"]), 1)
        calculate.assert_called_once()


class CompactAndGetTests(Job):
    def test_compact_uses_only_calculated_cases_and_ranks_by_unit_then_swing(self):
        unknowns = self.unknowns()
        state = {"cases": [
            {"unknown": "windows", "case_id": "w1", "label": "W1", "kw": 10.1},
            {"unknown": "windows", "case_id": "w2", "label": "W2", "error": "failed"},
            {"unknown": "wall", "case_id": "wall1", "label": "Wall", "kw": 7.0},
            {"unknown": "roof", "case_id": "roof1", "label": "Roof", "kw": 9.4},
            {"unknown": "north", "case_id": "north1", "label": "North", "error": "failed"}]}
        result = service.compact(state, self.report, list(unknowns.values()), True)
        self.assertEqual((result["low_kw"], result["high_kw"]), (7.0, 10.1))
        self.assertEqual([row["key"] for row in result["unknowns"]], ["wall", "windows", "roof", "north"])
        self.assertEqual(result["unknowns"][0]["swing_kw"], 2.0)
        self.assertIsNone(result["unknowns"][-1]["swing_kw"])
        self.assertEqual(result["unknowns"][1]["cases"][1]["status"], "not_calculated")
        base = contractor_report.ducted(9.0, True)["suggested"]
        for row in result["unknowns"]:
            for case in row["cases"]:
                if case["status"] == "calculated":
                    self.assertEqual(case["changes_unit"], contractor_report.ducted(case["kw"], True)["suggested"] != base)

    def test_get_cache_and_report_fingerprint(self):
        self.assertEqual(service.get(self.project, start=False)["status"], "not_started")
        state = {"key": service._key(self.report), "status": "calculated", "unknowns": [{"key": "windows"}],
                 "cases": [{"unknown": "windows", "case_id": "double_low_e", "label": "Low e", "kw": 8.0}]}
        write(self.root, service.CACHE_NAME, state)
        self.assertEqual(service.get(self.project, start=False)["status"], "calculated")
        self.report["preliminary_input_set_fingerprint"] = "second"
        write(self.root, "hourly_ai_preliminary_load_report.json", self.report)
        self.assertEqual(service.get(self.project, start=False)["status"], "not_started")

    def test_get_without_report_or_open_unknowns(self):
        (self.root / "hourly_ai_preliminary_load_report.json").unlink()
        self.assertEqual(service.get(self.project, start=False)["status"], "not_calculated")
        write(self.root, "hourly_ai_preliminary_load_report.json", self.report)
        self.set_surfaces()
        write(self.root, "reviewer_room_geometry.json", {"page_north": {}})
        self.assertEqual(service.get(self.project, start=False)["status"], "nothing_open")

    def test_feature_flag_off_does_not_start_thread(self):
        with mock.patch.dict("os.environ", {"ARCHIE_ASSUMPTION_RANGE": "off"}), mock.patch.object(service, "_start") as start:
            self.assertEqual(service.get(self.project)["status"], "not_started")
        start.assert_not_called()


if __name__ == "__main__":
    unittest.main()
