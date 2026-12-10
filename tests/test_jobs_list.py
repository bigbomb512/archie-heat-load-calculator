import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from backend import job_service, job_summary_service, security, web_app


class JobsListTests(unittest.TestCase):
    def test_address_normalisation_and_newest_run_grouping(self):
        self.assertEqual(web_app.normalise_site_address('  139A Burns Road, Turramurra NSW 2074, Lot 2 DP 12345'),
                         '139a burns road turramurra')
        rows = [
            {'id': 'new', 'address': '139A Burns Road, Turramurra NSW 2074', 'archived': False},
            {'id': 'other', 'address': '', 'found_site': '', 'archived': False},
            {'id': 'old', 'found_site': '139a burns road turramurra - Lot 2 DP 12345', 'archived': False},
            {'id': 'unknown', 'address': '', 'archived': False},
            {'id': 'archived', 'address': '139A Burns Road, Turramurra', 'archived': True},
        ]
        groups = web_app.group_site_jobs(rows)
        self.assertEqual([row['id'] for row in groups], ['new', 'other', 'unknown', 'archived'])
        self.assertEqual([row['id'] for row in groups[0]['earlier_runs']], ['old'])

    def test_saved_loads_and_stale_flag_in_list(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            projects = {}
            for name in ('current', 'stale', 'building', 'none'):
                folder = root / name
                folder.mkdir()
                projects[name] = {'id': name, 'name': name + '.pdf', 'review_dir': str(folder),
                                  'updated_at': '2026-01-01'}
            for name in ('current', 'stale'):
                (root / name / 'hourly_ai_preliminary_load_report.json').write_text(json.dumps({
                    'included_scope_peak': {'final_design_total_kw': 37.52}}))
            (root / 'building' / 'phase1_base_room_load_report.json').write_text(json.dumps({
                'included_scope_peak': {'design_total_kw': 12.34}}))
            def summary(_web, project):
                return {'result_stale': project['id'] == 'stale', 'address': '', 'found_site': ''}
            with patch.object(web_app, 'load_projects', return_value=projects), \
                 patch.object(job_service, 'project_list_summary', side_effect=summary):
                rows = {row['id']: row for row in web_app.project_list()}
            self.assertEqual((rows['current']['cooling_load_kw'], rows['current']['cooling_load_kind'], rows['current']['result_stale']),
                             (37.52, 'final', False))
            self.assertEqual((rows['stale']['cooling_load_kw'], rows['stale']['cooling_load_kind'], rows['stale']['result_stale']),
                             (37.52, 'final', True))
            self.assertEqual((rows['building']['cooling_load_kw'], rows['building']['cooling_load_kind']),
                             (12.34, 'building_only'))
            self.assertEqual((rows['none']['cooling_load_kw'], rows['none']['cooling_load_kind']), (None, 'none'))

    def test_list_says_whether_the_load_is_ready_for_sizing(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            projects = {}
            for name in ('unread', 'ready', 'building', 'shop', 'none'):
                folder = root / name
                folder.mkdir()
                projects[name] = {'id': name, 'name': name + '.pdf', 'review_dir': str(folder), 'updated_at': '2026-01-01'}
                if name != 'shop':
                    (folder / 'room_use_resolution.json').write_text(json.dumps({'dwelling_context': {'is_dwelling': True}}))
            for name in ('unread', 'ready', 'shop'):
                (root / name / 'hourly_ai_preliminary_load_report.json').write_text(json.dumps({
                    'included_scope_peak': {'final_design_total_kw': 5.9}}))
            (root / 'building' / 'phase1_base_room_load_report.json').write_text(json.dumps({
                'included_scope_peak': {'design_total_kw': 4.2}}))
            for name in ('ready', 'building'):
                (root / name / 'house_windows.json').write_text(json.dumps({'coverage_status': 'placed'}))
            for name in ('ready', 'shop'):  # the job page has checked these: every cooled room counted
                job_summary_service.save_verdict(projects[name], job_summary_service.folder_stamp(projects[name]), 0)
            def summary(_web, project):
                return {'result_stale': False, 'address': '', 'found_site': ''}
            with patch.object(web_app, 'load_projects', return_value=projects), \
                 patch.object(job_service, 'project_list_summary', side_effect=summary):
                rows = {row['id']: row for row in web_app.project_list()}
            got = {name: (row['cooling_load_ready'], row['cooling_load_not_ready_reason']) for name, row in rows.items()}
            # A recalculation running in the background: no reason, so the list shows no hollow figure.
            with patch.object(web_app, 'load_projects', return_value=projects), \
                 patch.object(job_service, 'project_list_summary', side_effect=summary), \
                 patch('backend.calculation_service._JOB.status', side_effect=lambda project: {
                     'status': 'running' if project['id'] == 'unread' else 'none'}):
                running = {row['id']: row for row in web_app.project_list()}['unread']
            self.assertEqual((running['cooling_load_ready'], running['cooling_load_not_ready_reason']), (False, ''))
            self.assertEqual(got, {
                'unread': (False, "Windows haven't been read from the drawings yet."),
                'ready': (True, ''),
                'building': (False, "People, lights and appliances aren't included yet."),
                'shop': (True, ''),
                'none': (False, '')})

    def test_list_uses_the_job_pages_count_of_uncounted_rooms_and_never_guesses_ready(self):
        # 9 Dec 2026: the sample house read Ready in the list while its job page said 2 cooled rooms weren't counted.
        with TemporaryDirectory() as directory:
            folder = Path(directory) / 'house'
            folder.mkdir()
            project = {'id': 'house', 'name': 'house.pdf', 'review_dir': str(folder), 'updated_at': '2026-01-01'}
            (folder / 'room_use_resolution.json').write_text(json.dumps({'dwelling_context': {'is_dwelling': True}}))
            (folder / 'house_windows.json').write_text(json.dumps({'coverage_status': 'placed'}))
            report = folder / 'hourly_ai_preliminary_load_report.json'
            report.write_text(json.dumps({'included_scope_peak': {'final_design_total_kw': 17.69}}))

            def verdict():
                with patch.object(web_app, 'load_projects', return_value={'house': project}), \
                     patch.object(job_service, 'project_list_summary',
                                  return_value={'result_stale': False, 'address': '', 'found_site': ''}):
                    row = web_app.project_list()[0]
                return row['cooling_load_ready'], row['cooling_load_not_ready_reason']
            check = (False, "Open the job to check that every cooled room is counted.")
            self.assertEqual(verdict(), check)  # never opened: not called ready
            job_summary_service.save_verdict(project, job_summary_service.folder_stamp(project), 2)
            self.assertEqual(verdict(), (False, "2 cooled rooms aren't counted yet."))
            job_summary_service.save_verdict(project, job_summary_service.folder_stamp(project), 0)
            self.assertEqual(verdict(), (True, ''))
            report.write_text(json.dumps({'included_scope_peak': {'final_design_total_kw': 18.2}}))  # worked out again
            self.assertEqual(verdict(), check)
            # Codex review: a room marked cooled changes no report, but the saved count no longer applies.
            job_summary_service.save_verdict(project, job_summary_service.folder_stamp(project), 0)
            self.assertEqual(verdict(), (True, ''))
            (folder / 'quick_fixes.json').write_text(json.dumps({'rooms': {'kitchen': {'cooled': True}}}))
            self.assertEqual(verdict(), check)
            # Codex review: a same-size edit to an older file, with a report dated later (clock skew), still counts.
            import os
            os.utime(report, ns=(4_000_000_000_000_000_000, 4_000_000_000_000_000_000))
            (folder / 'quick_fixes.json').write_text(json.dumps({'rooms': {'a': {'cooled': True}, 'b': {'cooled': False}}}))
            job_summary_service.save_verdict(project, job_summary_service.folder_stamp(project), 0)
            (folder / 'quick_fixes.json').write_text(json.dumps({'rooms': {'a': {'cooled': False}, 'b': {'cooled': True}}}))
            self.assertEqual(verdict(), check)
            # Codex review: a slower, older request must not replace a newer count with an out-of-date one.
            older = job_summary_service.folder_stamp(project)
            (folder / 'quick_fixes.json').write_text(json.dumps({'rooms': {'a': {'cooled': True}}}))
            job_summary_service.save_verdict(project, job_summary_service.folder_stamp(project), 2)
            job_summary_service.save_verdict(project, older, 0)
            self.assertEqual(verdict(), (False, "2 cooled rooms aren't counted yet."))
            job_summary_service.save_verdict(project, job_summary_service.folder_stamp(project), 0)
            (folder / 'preliminary_geometry_fingerprint.cache').write_text('x')  # written just by viewing the job
            self.assertEqual(verdict(), (True, ''))
            (folder / job_summary_service.VERDICT_FILE).write_text('{broken')
            self.assertEqual(verdict(), check)

    def test_archive_save_read_and_editor_gate(self):
        with TemporaryDirectory() as directory:
            registry = Path(directory) / 'projects.json'
            registry.write_text(json.dumps({'one': {'id': 'one', 'name': 'one.pdf'}}))
            identity = security.Identity(subject='user', email='user@example.com', development=False)
            def request(value):
                return SimpleNamespace(_identity=lambda: identity, body=value)
            with patch.object(web_app, 'PROJECTS_FILE', registry), \
                 patch.object(web_app, 'read_json_body', side_effect=lambda req: req.body), \
                 patch.object(security, 'require_project_role', return_value='editor') as role:
                self.assertEqual(web_app.api_project_archive(request({'project_id': 'one', 'archived': True}))['archived'], True)
                self.assertTrue(web_app.load_projects()['one']['archived'])
                self.assertTrue(web_app.project_list()[0]['archived'])
                self.assertEqual(web_app.api_project_archive(request({'project_id': 'one', 'archived': False}))['archived'], False)
                self.assertFalse(web_app.load_projects()['one']['archived'])
                self.assertEqual(role.call_args.args[2], 'editor')
                with self.assertRaisesRegex(ValueError, 'true or false'):
                    web_app.api_project_archive(request({'project_id': 'one', 'archived': 'true'}))
            with patch.object(web_app, 'PROJECTS_FILE', registry), \
                 patch.object(web_app, 'read_json_body', return_value={'project_id': 'one', 'archived': True}), \
                 patch.object(security, 'require_project_role', side_effect=security.SecurityError('denied')):
                with self.assertRaises(security.SecurityError):
                    web_app.api_project_archive(request({}))
                self.assertFalse(web_app.load_projects()['one']['archived'])


if __name__ == '__main__':
    unittest.main()
