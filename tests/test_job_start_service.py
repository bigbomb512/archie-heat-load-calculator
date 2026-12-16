"""The check screen's data and its Start button (backend/job_start_service.py), with a stand-in web module."""

from http.server import ThreadingHTTPServer
import http.client
import json
from pathlib import Path
import tempfile
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from backend import job_service, job_start_service, new_job_service


# The sample house: cover (discarded), site plan, two floor plans, roof plan, two elevations, a section, the schedule.
SHEETS = [
    {"page": 1, "type": "cover_or_drawing_list", "title": "Da-100 Site Plan", "relevant": False, "selected_by_default": False},
    {"page": 2, "type": "site_plan", "title": "Site Plan", "plan_role": "site_plan", "relevant": True, "selected_by_default": True},
    {"page": 3, "type": "floor_plan", "title": "Ground Floor Plan", "plan_role": "main_floor_plan", "relevant": True, "selected_by_default": True},
    {"page": 4, "type": "floor_plan", "title": "First Floor Plan", "plan_role": "main_floor_plan", "relevant": True, "selected_by_default": True},
    {"page": 5, "type": "roof_plan", "title": "Roof Plan", "plan_role": "main_floor_plan", "relevant": True, "selected_by_default": True},
    {"page": 6, "type": "elevation", "title": "REV       B", "relevant": True, "selected_by_default": True},
    {"page": 7, "type": "elevation", "title": "REV       B", "relevant": True, "selected_by_default": True},
    {"page": 8, "type": "section", "title": "REV       B", "relevant": True, "selected_by_default": True},
    {"page": 9, "type": "equipment_or_fixture_schedule", "title": "Window & Door Schedule", "relevant": False, "selected_by_default": True},
]


class JobStartTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name) / "p1"
        (root / "thumbnails").mkdir(parents=True)
        packet = root / "packet.json"
        packet.write_text(json.dumps({"thumbnails": [{"page": n, "path": f"thumbnails/page_{n:03d}.png"} for n in range(1, 10)]}))
        self.root = root
        self.projects = {"p1": {"id": "p1", "name": "House.pdf", "pages": 9, "analysed": True, "packet": str(packet),
                                "review_dir": str(root), "start_status": "awaiting_start"}}
        self.web = SimpleNamespace(
            WEB_REVIEW=self.tmp.name,
            project_by_id=lambda project_id: dict(self.projects[project_id]),
            update_project=lambda project: self.projects[project["id"]].update(project),
            analysis_response=lambda project: {"sheets": SHEETS},
            awaiting_start=lambda project: project.get("start_status") == "awaiting_start",
            selected_pages=lambda project: None)
        self.prepared, self.page_reading, self.skills = [], [], []
        for target, name, calls in ((job_start_service.page_preparation_service, "start", self.prepared),
                                    (job_start_service.page_inventory_service, "start_after_analysis", self.page_reading),
                                    (job_start_service.skill_workflow_service, "start_after_analysis", self.skills)):
            patcher = patch.object(target, name, side_effect=lambda *args, calls=calls, **kwargs: calls.append((args, kwargs)) or {})
            patcher.start()
            self.addCleanup(patcher.stop)
        # The local read has finished.
        status = patch.object(new_job_service, "status", side_effect=lambda web, project: {"state": "not_started", "error": ""})
        self.run_status = status.start()
        self.addCleanup(status.stop)

    def project(self):
        return dict(self.projects["p1"])

    def test_check_lists_pages_with_plain_labels(self):
        result = job_start_service.check(self.web, self.project())
        self.assertEqual(result["state"], "ready")
        self.assertEqual(result["page_count"], 9)
        self.assertEqual(result["address_found"], "")
        pages = {row["page"]: row for row in result["pages"]}
        self.assertEqual(sorted(pages), list(range(1, 10)))
        self.assertIs(pages[1]["read"], False)
        self.assertEqual(pages[1]["label"], "Cover page")
        self.assertEqual(pages[3]["label"], "Ground floor plan")
        self.assertEqual(pages[3]["purpose"], "rooms and windows")
        self.assertIs(pages[3]["read"], True)
        self.assertEqual(pages[4]["label"], "First floor plan")
        self.assertEqual(pages[9]["purpose"], "glass sizes")
        self.assertEqual(pages[9]["label"], "Window & door schedule")
        self.assertEqual((pages[2]["label"], pages[2]["purpose"]), ("Site plan", "north and site"))
        self.assertEqual((pages[5]["label"], pages[5]["purpose"]), ("Roof plan", "roof"))
        self.assertEqual((pages[6]["label"], pages[6]["purpose"]), ("Elevations", "heights"))
        self.assertEqual((pages[8]["label"], pages[8]["purpose"]), ("Section", "ceilings"))
        self.assertEqual(pages[1]["purpose"], "not needed")
        self.assertEqual(pages[3]["title"], "Ground Floor Plan")
        self.assertEqual(pages[3]["thumbnail"], "/api/page-thumbnail?project_id=p1&page=3")

    def test_unknown_page_falls_back_to_its_number(self):
        sheets = SHEETS + [{"page": 10, "type": "other", "title": "", "relevant": False, "selected_by_default": False}]
        self.web.analysis_response = lambda project: {"sheets": sheets}
        pages = {row["page"]: row for row in job_start_service.check(self.web, self.project())["pages"]}
        self.assertEqual((pages[10]["label"], pages[10]["purpose"], pages[10]["thumbnail"]), ("Page 10", "not needed", ""))

    def test_check_while_reading(self):
        self.projects["p1"].update(analysed=False, packet="")
        self.run_status.side_effect = lambda web, project: {"state": "running", "error": ""}
        result = job_start_service.check(self.web, self.project())
        self.assertEqual(result["state"], "reading")
        self.assertEqual(result["pages"], [])

    def test_check_after_a_failed_read_gives_the_reason(self):
        self.projects["p1"].update(analysed=False, packet="")
        self.run_status.side_effect = lambda web, project: {"state": "failed", "error": "Reading the PDF stopped."}
        result = job_start_service.check(self.web, self.project())
        self.assertEqual((result["state"], result["error"]), ("failed", "Reading the PDF stopped."))

    def assert_nothing_started(self):
        self.assertEqual((self.prepared, self.page_reading, self.skills), ([], [], []))
        self.assertEqual(self.projects["p1"]["start_status"], "awaiting_start")

    def test_start_refuses_without_floor_plan(self):
        for pages in ([2, 9], []):
            with self.assertRaises(ValueError) as raised:
                job_start_service.start(self.web, self.project(), {"pages": pages, "site_address": None})
            self.assertEqual(str(raised.exception), "Choose at least one floor plan to read.")
        self.assert_nothing_started()

    def test_start_refuses_a_page_not_in_the_pdf(self):
        with self.assertRaises(ValueError) as raised:
            job_start_service.start(self.web, self.project(), {"pages": [3, 12]})
        self.assertEqual(str(raised.exception), "Page 12 isn't in this PDF.")
        self.assert_nothing_started()

    def test_start_refuses_while_the_pdf_is_still_being_read(self):
        self.projects["p1"].update(analysed=False, packet="")
        self.run_status.side_effect = lambda web, project: {"state": "running", "error": ""}
        with self.assertRaises(ValueError) as raised:
            job_start_service.start(self.web, self.project(), {"pages": [3]})
        self.assertEqual(str(raised.exception), "Archie is still reading the PDF. Try again in a few seconds.")
        self.assert_nothing_started()

    def test_start_starts_once(self):
        first = job_start_service.start(self.web, self.project(), {"pages": [3, 4]})
        second = job_start_service.start(self.web, self.project(), {"pages": [3]})
        self.assertEqual(self.projects["p1"]["start_status"], "started")
        self.assertEqual((len(self.prepared), len(self.page_reading), len(self.skills)), (1, 1, 1))
        self.assertEqual(first["state"], "started")
        self.assertEqual(second["state"], "started")

    def test_two_tabs_pressing_start_together_start_one_run(self):
        barrier = threading.Barrier(2)
        errors = []

        def press():
            try:
                barrier.wait(5)
                job_start_service.start(self.web, self.project(), {"pages": [3, 4]})
            except Exception as error:  # pragma: no cover - reported below
                errors.append(error)

        threads = [threading.Thread(target=press) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(5)
        self.assertEqual(errors, [])
        self.assertEqual((len(self.prepared), len(self.page_reading), len(self.skills)), (1, 1, 1))

    def test_start_saves_chosen_pages_only(self):
        job_start_service.start(self.web, self.project(), {"pages": [3, 4, 9]})
        (args, _kwargs), = self.prepared
        rows = args[2]["pages"]
        self.assertEqual([row["page"] for row in rows], [3, 4, 9])
        self.assertEqual([row["decision"] for row in rows], ["Confirm as floor plan", "Confirm as floor plan", "Keep as reference"])
        self.assertEqual(set(rows[0]), {"page", "detected_type", "decision", "scale_confirmed", "note"})
        # Page reading is told the chosen pages, so it never reads a page the user skipped.
        (_args, kwargs), = self.page_reading
        self.assertEqual(kwargs["pages"], [3, 4, 9])

    def test_typed_address_is_confirmed(self):
        address = "12 Smith St, Pennant Hills NSW 2120"
        job_start_service.start(self.web, self.project(), {"pages": [3], "site_address": address})
        self.assertEqual(job_service.job_setup(self.project())["address"], address)
        site = json.loads((self.root / "site_location_resolution.json").read_text())
        self.assertEqual(site["confirmed_address"], address)

    def test_blank_address_leaves_it_to_archie(self):
        with patch.object(job_start_service.job_service, "save_job_setup") as save:
            job_start_service.start(self.web, self.project(), {"pages": [3], "site_address": "  "})
        save.assert_not_called()
        self.assertFalse((self.root / "site_location_resolution.json").exists())

    def test_started_old_job_check_says_started(self):
        self.projects["p1"].pop("start_status")
        result = job_start_service.check(self.web, self.project())
        self.assertEqual(result["state"], "started")

    def test_start_allows_scan_with_no_classified_floor_plan(self):
        # A scanned set: the local read can't tell what any page is, so no page is a floor plan.
        scan = [{"page": page, "type": "other", "title": "", "relevant": False, "selected_by_default": False}
                for page in range(1, 4)]
        self.web.analysis_response = lambda project: {"sheets": scan}
        result = job_start_service.start(self.web, self.project(), {"pages": [2, 3]})
        self.assertEqual(result["state"], "started")
        (args, _kwargs), = self.prepared
        self.assertEqual([row["page"] for row in args[2]["pages"]], [2, 3])
        with self.assertRaises(ValueError):          # an empty choice is still refused
            self.projects["p1"]["start_status"] = "awaiting_start"
            job_start_service.start(self.web, self.project(), {"pages": []})

    def test_start_after_a_failed_read_says_read_it_again(self):
        self.projects["p1"].update(analysed=False, packet="")
        self.run_status.side_effect = lambda web, project: {"state": "failed", "error": "Reading the PDF stopped."}
        with self.assertRaises(ValueError) as raised:
            job_start_service.start(self.web, self.project(), {"pages": [3]})
        self.assertEqual(str(raised.exception), "Reading the PDF stopped. Read the PDF again.")
        self.assert_nothing_started()

    def test_check_when_the_local_read_never_started(self):
        # The server restarted after upload, before the local read began: nothing is running and nothing was read.
        self.projects["p1"].update(analysed=False, packet="")
        self.run_status.side_effect = lambda web, project: {"state": "not_started", "error": ""}
        result = job_start_service.check(self.web, self.project())
        self.assertEqual((result["state"], result["error"]), ("failed", "Reading the PDF didn't start. Read the PDF again."))


class JobCheckRouteTests(unittest.TestCase):
    """/api/job-check is open to viewers; page previews are editor-only, so a viewer gets none."""

    def call(self, role):
        from backend import web_app
        project = {"id": "p1", "review_dir": "/nowhere"}
        payload = {"state": "ready", "error": "", "page_count": 1, "address_found": "",
                   "pages": [{"page": 1, "title": "", "label": "Floor plan", "purpose": "rooms and windows", "read": True,
                              "thumbnail": "/api/page-thumbnail?project_id=p1&page=1"}]}
        request = SimpleNamespace(path="/api/job-check?project_id=p1", _identity=lambda: None)
        with patch.object(web_app, "project_by_id", return_value=project), \
                patch.object(web_app.security, "require_project_role", return_value=role), \
                patch.object(job_start_service, "check", return_value=payload):
            return web_app.api_job_check(request)

    def test_viewer_gets_no_thumbnails(self):
        self.assertEqual([row["thumbnail"] for row in self.call("viewer")["pages"]], [""])

    def test_thumbnail_access_is_checked_before_the_job_folder(self):
        # Someone without access gets "denied" whether or not the job folder exists.
        from backend import web_app
        request = SimpleNamespace(path="/api/page-thumbnail?project_id=p1&page=1", _identity=lambda: None)
        with patch.object(web_app, "project_by_id", return_value={"id": "p1", "review_dir": "/no/such/folder"}), \
                patch.object(web_app.security, "require_project_role", side_effect=web_app.security.SecurityError("denied")):
            with self.assertRaises(web_app.security.SecurityError):
                web_app.page_thumbnail(request)

    def test_editor_gets_thumbnails(self):
        self.assertEqual([row["thumbnail"] for row in self.call("editor")["pages"]],
                         ["/api/page-thumbnail?project_id=p1&page=1"])


class PageThumbnailRouteTests(unittest.TestCase):
    def test_serves_the_packets_thumbnail_for_that_page_only(self):
        from backend import web_app
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            job = root / "job"
            (job / "thumbnails").mkdir(parents=True)
            (job / "thumbnails" / "page_002.png").write_bytes(b"\x89PNG page two")
            (job / "secret.png").write_bytes(b"\x89PNG not a thumbnail")
            (job / "packet.json").write_text(json.dumps({"thumbnails": [{"page": 2, "path": "thumbnails/page_002.png"},
                                                                         {"page": 3, "path": "../outside.png"}]}))
            (root / "outside.png").write_bytes(b"\x89PNG outside")
            projects_file = root / "projects.json"
            projects_file.write_text(json.dumps({"job": {"id": "job", "review_dir": str(job), "packet": str(job / "packet.json")}}))
            with patch.object(web_app, "WEB_REVIEW", root), patch.object(web_app, "PROJECTS_FILE", projects_file):
                server = ThreadingHTTPServer(("127.0.0.1", 0), web_app.Handler)
                thread = threading.Thread(target=server.serve_forever, daemon=True)
                thread.start()
                try:
                    def get(path):
                        connection = http.client.HTTPConnection(*server.server_address, timeout=10)
                        try:
                            connection.request("GET", path)
                            response = connection.getresponse()
                            return response.status, response.getheader("Content-Type", ""), response.read()
                        finally:
                            connection.close()
                    self.assertEqual(get("/api/page-thumbnail?project_id=job&page=2"), (200, "image/png", b"\x89PNG page two"))
                    # A path in the request is never used: the packet says which file is the page's thumbnail.
                    self.assertEqual(get("/api/page-thumbnail?project_id=job&page=2&path=secret.png&artifact=secret.png")[2],
                                     b"\x89PNG page two")
                    for path in ("/api/page-thumbnail?project_id=job&page=3",           # outside the job folder
                                 "/api/page-thumbnail?project_id=job&page=4",           # no thumbnail in the packet
                                 "/api/page-thumbnail?project_id=job&page=x"):
                        status, _type, body = get(path)
                        self.assertEqual(status, 404, path)
                        self.assertNotIn(b"PNG", body)
                    # An unknown job is refused by the access check every project route goes through.
                    status, _type, body = get("/api/page-thumbnail?project_id=nobody&page=2")
                    self.assertEqual(status, 401)
                    self.assertNotIn(b"PNG", body)
                finally:
                    server.shutdown()
                    server.server_close()
                    thread.join()


if __name__ == "__main__":
    unittest.main()
