"""Each test that runs a user's calculation or a range run gets its own user-calculation lock file. The real one is
machine-wide ($TMPDIR/archie-user-calculation.lock): a test holding it would pause a local server's range work, and a
real calculation running meanwhile would hold the test up."""

import tempfile
from pathlib import Path
from unittest import mock

from backend import assumption_range_service


def isolate(test):
    folder = tempfile.TemporaryDirectory()
    test.addCleanup(folder.cleanup)
    patcher = mock.patch.object(assumption_range_service, "_USER_CALCULATION_LOCK",
                                Path(folder.name) / "archie-user-calculation.lock")
    patcher.start()
    test.addCleanup(patcher.stop)
