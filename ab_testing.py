"""
Automatic A/B testing — epsilon-greedy exploration for variant selection.

Why this exists
----------------
Without deliberate exploration, the pipeline always ships the single
highest-scored title/hook/thumbnail concept — which means self_optimize.py
can only ever confirm "the #1-scored candidate worked or didn't"; it can
never learn whether the *scoring itself* is well-calibrated, because a
lower-scored alternative never gets tried in production. Epsilon-greedy
exploration occasionally (default 15% of selections) ships the #2 candidate
instead of #1, so real outcome data eventually covers more of the scoring
space. This is the actual mechanism behind "automatic A/B testing" in the
growth-platform brief — not just a label on top of the existing top-1 pick.
"""
from __future__ import annotations

import random

EPSILON = 0.15


def select_with_experiment(n_candidates: int, epsilon: float = EPSILON) -> tuple[int, bool]:
    """
    Returns (index, is_experiment) into an already best-first-sorted
    candidate list. With probability *epsilon* (and only when a second
    candidate exists), explores index 1 instead of exploiting index 0.
    """
    if n_candidates > 1 and random.random() < epsilon:
        return 1, True
    return 0, False
