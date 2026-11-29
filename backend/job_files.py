"""A cheap signature of a job's saved files, for caching values worked out from them."""

from pathlib import Path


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


def cache_path(root, name):
    """Where a job's rebuildable value <name> is kept between server restarts: outside the job folder (reading a job
    must never change its files; evaluation tools read saved jobs), in ARCHIE_CACHE_DIR or the system temp folder."""
    import hashlib as _hashlib
    import os as _os
    import tempfile as _tempfile
    base = Path(_os.environ.get("ARCHIE_CACHE_DIR") or Path(_tempfile.gettempdir()) / "archie-cache")
    job = _hashlib.sha256(str(Path(root).resolve()).encode("utf-8")).hexdigest()[:20]
    return base / job / f"{name}.cache"


def disk_memo(root, name, key, compute):
    """compute(), kept under a JSON-serialisable key (cache_path), so a value that only changes with its input files
    survives a server restart: the first page after a restart worked these out again (Turramurra copy: 12 s for the
    room data, 2026-11-29). A missing, unreadable or mismatched cache is recomputed."""
    import json as _json
    import os as _os
    path = cache_path(root, name)
    stored_key = _json.loads(_json.dumps(key))
    try:
        saved = _json.loads(path.read_text(encoding="utf-8"))
        if isinstance(saved, dict) and saved.get("key") == stored_key:
            return saved.get("value")
    except (OSError, ValueError):
        pass
    value = compute()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(f".{path.name}.{_os.getpid()}.tmp")
        temporary.write_text(_json.dumps({"key": stored_key, "value": value}), encoding="utf-8")
        _os.replace(temporary, path)
    except (OSError, TypeError, ValueError):
        pass
    return value
