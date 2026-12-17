"""A cheap signature of a job's saved files, for caching values worked out from them."""

import contextvars
from contextlib import contextmanager
from pathlib import Path

# Set by a caller that needs to know what its own writes left in some job files (room_join_service: a failed join puts
# a file back whole only if nobody wrote it after the join did). Each writer of those files calls note_write after its
# atomic replace; a write made in another thread or request isn't seen, so it counts as someone else's.
_TRACKED = contextvars.ContextVar("job_files_tracked_writes", default=None)


@contextmanager
def tracking_writes(names):
    """{file name: bytes this context last wrote to it}, for the named files."""
    writes = {}
    token = _TRACKED.set((frozenset(names), writes))
    try:
        yield writes
    finally:
        _TRACKED.reset(token)


def note_write(path, data: bytes):
    """Record the exact bytes the caller wrote (never a re-read: another request may have replaced the file since)."""
    tracked = _TRACKED.get()
    if tracked is None or Path(path).name not in tracked[0]:
        return
    tracked[1][Path(path).name] = bytes(data)


def signature(root, extra_files=()):
    """Size, modification time and inode of every JSON file in the job folder, plus any extra files.

    Saves go through an atomic replace, so any saved change alters the signature. Statting a 38-page job's
    ~300 JSON files takes about 15 ms, against seconds to re-read and fingerprint them.
    """
    files = sorted(Path(root).rglob("*.json")) + [Path(path) for path in extra_files if path]
    result = []
    for path in files:
        try:
            stat = path.stat()
            result.append((str(path), stat.st_mtime_ns, stat.st_size, getattr(stat, "st_ino", 0)))
        except OSError:
            result.append((str(path), None))
    return tuple(result)
