"""Typed room areas and ceiling heights are saved only through /api/quick-fix, so every change goes through the Apply
changes bar and records who made it (19 Dec 2026). Their old one-at-a-time routes are gone."""

import unittest
from unittest.mock import MagicMock, patch

from backend import web_app


class OldRoomSaveRoutesTests(unittest.TestCase):
    def post(self, path):
        handler = MagicMock()
        handler.path = path
        sent = []
        handler.send_json.side_effect = lambda body, status=200: sent.append((status, body))
        handler.send_error.side_effect = lambda status, *rest: sent.append((status, None))
        with patch.object(web_app, "api_save_job") as save:
            web_app.Handler.do_POST(handler)
        return save, sent

    def test_the_old_area_and_height_routes_save_nothing(self):
        for path in ("/api/room-area-override", "/api/room-height-override"):
            with self.subTest(path=path):
                save, _ = self.post(path)
                save.assert_not_called()

    def test_job_setup_still_saves(self):
        save, _ = self.post("/api/job-setup")
        save.assert_called_once()


if __name__ == "__main__":
    unittest.main()
