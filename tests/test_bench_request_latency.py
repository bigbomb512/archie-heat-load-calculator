"""Latency bench statistics and the server's default worker mode."""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from backend import web_app
from tools.bench_request_latency import summarise


class BenchRequestLatencyTests(unittest.TestCase):
    def test_summarise_reports_percentiles(self):
        self.assertEqual(summarise(list(range(1, 101))),
                         {"n": 100, "p50": 50.5, "p95": 95.05, "max": 100})

    def test_web_app_main_sets_the_switch(self):
        with tempfile.TemporaryDirectory() as folder:
            for initial, expected in ((None, "1"), ("0", "0")):
                with self.subTest(initial=initial), \
                     patch.object(web_app, "STACK_DUMP_FILE", Path(folder) / "server_stacks.log"), \
                     patch.dict(os.environ, {"ARCHIE_RECOVER_HANDOFFS": "off"}), \
                     patch.object(web_app.security, "config") as config, \
                     patch.object(web_app, "_register_stack_dump"), \
                     patch.object(web_app, "ArchieHTTPServer") as server, \
                     patch.object(sys, "argv", ["web_app.py", "--port", "0"]):
                    if initial is None:
                        os.environ.pop("ARCHIE_JOBS_OUT_OF_PROCESS", None)
                    else:
                        os.environ["ARCHIE_JOBS_OUT_OF_PROCESS"] = initial
                    config.return_value.production = False
                    web_app.main()
                    self.assertEqual(os.environ["ARCHIE_JOBS_OUT_OF_PROCESS"], expected)
                    server.assert_called_once()
                    server.return_value.serve_forever.assert_called_once()


if __name__ == "__main__":
    unittest.main()
