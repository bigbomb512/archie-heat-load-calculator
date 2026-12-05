"""The Python-level stack dump includes running worker threads."""

import io
import threading
import unittest

from backend import web_app


class StackDumpTests(unittest.TestCase):
    def test_stack_dump_lists_every_thread_by_name(self):
        stop = threading.Event()
        ready = threading.Event()

        def wait():
            ready.set()
            stop.wait()

        worker = threading.Thread(target=wait, name="probe-worker")
        worker.start()
        try:
            self.assertTrue(ready.wait(5))
            handle = io.StringIO()
            web_app._write_stack_dump(handle)
            dump = handle.getvalue()
            self.assertIn("probe-worker", dump)
            self.assertIn("test_stack_dump_lists_every_thread_by_name", dump)
        finally:
            stop.set()
            worker.join()


if __name__ == "__main__":
    unittest.main()
