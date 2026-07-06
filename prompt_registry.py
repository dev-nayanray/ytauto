"""
Prompt versioning — tracks which exact prompt template produced each
generation call.

Why this exists
----------------
Every v3 engine's prompts live as Python string templates that get tuned
over time (wording tweaks, new rules, different examples). Without
versioning, there's no way to answer "did the new title prompt actually
outperform the old one" — the prompt text and the resulting performance
data are disconnected. This hashes a template the first time it's used,
logs it to db.prompt_versions (full snapshot, not just the hash, so the
exact wording is always recoverable later), and returns a short version id
callers can attach to whatever they persist — self_optimize.py uses this to
attribute a channel's improving/declining metrics to a specific prompt
version, not just "the code as of some date".
"""
from __future__ import annotations

import hashlib
import logging

import db

logger = logging.getLogger(__name__)


def version_of(template: str) -> str:
    """Short, stable version id for a prompt template's exact text."""
    return hashlib.sha256(template.encode("utf-8")).hexdigest()[:10]


def track(name: str, template: str) -> str:
    """
    Records this exact template under *name* the first time it's seen and
    returns its version id. Cheap to call on every generation — the
    underlying write is a no-op existence check after the first occurrence.
    Never raises: a tracking failure must not block generation.
    """
    version = version_of(template)
    try:
        is_new = db.register_prompt_version(name, version, template)
        if is_new:
            logger.info(f"Prompt version tracked: {name} v{version} (new)")
    except Exception as exc:
        logger.debug(f"Prompt version tracking failed for '{name}': {exc}")
    return version


def history(name: str | None = None) -> list[dict]:
    return db.get_prompt_versions(name)
