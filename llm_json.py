"""
Small, strict helpers for reading scores out of LLM JSON replies.

Models sometimes return an index as "3" instead of 3, a score as "8/10",
"high" or null. Previously a string index silently failed to match (every
candidate then got a neutral default score), and one non-numeric value
raised inside float() and threw away a whole batch of scores.
"""
from __future__ import annotations

import re
from typing import Any, Optional


def as_index(value: Any) -> Optional[int]:
    """3, "3", 3.0 -> 3; anything else -> None."""
    try:
        if isinstance(value, bool):
            return None
        f = float(str(value).strip())
        return int(f) if f.is_integer() and f >= 0 else None
    except (TypeError, ValueError):
        return None


def as_score(value: Any, lo: float, hi: float, default: float) -> float:
    """Parse a numeric score and clamp it to [lo, hi]; "8/10" -> 8; junk -> default."""
    if isinstance(value, bool) or value is None:
        return default
    if isinstance(value, (int, float)):
        num = float(value)
    else:
        m = re.search(r"-?\d+(?:\.\d+)?", str(value))
        if not m:
            return default
        num = float(m.group())
    return max(lo, min(hi, num))
