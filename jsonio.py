"""
Crash-safe JSON file helpers for the settings/state files that are still
JSON (channel settings, schedule, goals, milestones, agent memory, caches).

``atomic_write_json`` writes to a temp file in the same directory and swaps
it in with os.replace(), so a reader (or a crash mid-write) can never see a
half-written file. Callers that previously did
``path.write_text(json.dumps(...))`` lost data whenever two processes wrote
at once or the process died mid-write, and the next ``json.loads`` failed and
fell back to an empty default — silently wiping the file on the next save.
"""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any


def atomic_write_text(path: Path | str, text: str, encoding: str = "utf-8") -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding=encoding) as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def atomic_write_json(path: Path | str, data: Any, indent: int = 2) -> None:
    atomic_write_text(path, json.dumps(data, indent=indent, ensure_ascii=False, default=str))


def read_json(path: Path | str, default: Any = None) -> Any:
    """Read JSON; a missing file returns *default*. A corrupt file is kept
    aside as <name>.corrupt (never silently overwritten) and *default* returned."""
    path = Path(path)
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        try:
            path.replace(path.with_name(path.name + ".corrupt"))
        except OSError:
            pass
        return default
