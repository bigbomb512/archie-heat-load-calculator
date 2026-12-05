"""File-stamp-validated fingerprints shared by job workers and web processes."""

import fcntl
import hashlib
import json
import os
from pathlib import Path
import tempfile


CACHE_NAME = ".fingerprints.cache"
_LIMIT = 2000


def _stamp(path):
    try:
        stat = path.stat()
    except OSError:
        return None
    return [stat.st_mtime_ns, stat.st_size, getattr(stat, "st_ino", 0)]


def _key(path, use_saved):
    return f"{path.name}|{use_saved}"


def _entries(root):
    try:
        cache = json.loads((root / CACHE_NAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(cache, dict) or cache.get("version") != 1:
        return {}
    entries = cache.get("entries")
    return entries if isinstance(entries, dict) else {}


def lookup(path: Path, use_saved: bool) -> str | None:
    path = Path(path)
    stamp = _stamp(path)
    if stamp is None:
        return None
    entry = _entries(path.parent).get(_key(path, use_saved))
    if (isinstance(entry, list) and len(entry) == 4 and entry[:3] == stamp
            and isinstance(entry[3], str)):
        return entry[3]
    return None


def store(path: Path, use_saved: bool, fingerprint: str) -> None:
    path = Path(path)
    stamp = _stamp(path)
    if stamp is None:
        return
    root = path.parent
    lock_name = hashlib.sha256(str(root.resolve()).encode("utf-8")).hexdigest()
    lock_path = Path(tempfile.gettempdir()) / f"archie-fingerprints-{lock_name}.lock"
    with lock_path.open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            entries = _entries(root).copy()
            key = _key(path, use_saved)
            entries.pop(key, None)
            entries[key] = [*stamp, fingerprint]
            while len(entries) > _LIMIT:
                entries.pop(next(iter(entries)))
            staged = None
            try:
                with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=root,
                                                 prefix=f"{CACHE_NAME}.", suffix=".stage",
                                                 delete=False) as handle:
                    staged = Path(handle.name)
                    json.dump({"version": 1, "entries": entries}, handle)
                os.replace(staged, root / CACHE_NAME)
            finally:
                if staged is not None:
                    staged.unlink(missing_ok=True)
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


def warm(root: Path) -> int:
    from backend import ai_preliminary_service

    count = 0
    for path in Path(root).glob("*.json"):
        if path.name in {CACHE_NAME, ".workspace_view.cache"}:
            continue
        for use_saved in (False, True):
            if lookup(path, use_saved) is None:
                ai_preliminary_service._file_fingerprint(path, {}, use_saved=use_saved)
                count += 1
    return count
