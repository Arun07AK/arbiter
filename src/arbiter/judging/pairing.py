"""Choose the next pair for a judge in pairwise mode.

Active selection in the spirit of Gavel, but simpler to defend:
1. never show a pair the judge has already compared, or a conflicted project;
2. prefer projects with the fewest comparisons so far (coverage first);
3. among those, pair with the closest current Bradley-Terry strength, where
   one comparison tells us the most.
"""

from __future__ import annotations

import math
import random
from collections.abc import Iterable, Mapping


def next_pair(
    eligible: Iterable[str],
    comparisons_count: Mapping[str, int],
    seen_pairs: set[frozenset[str]],
    strength: Mapping[str, float],
    seed: int = 0,
) -> tuple[str, str] | None:
    items = sorted(set(eligible))
    if len(items) < 2:
        return None
    rng = random.Random(seed)
    rng.shuffle(items)
    items.sort(key=lambda p: comparisons_count.get(p, 0))
    for a in items:
        best, best_gap = None, math.inf
        la = math.log(strength.get(a, 1.0))
        for b in items:
            if b == a or frozenset((a, b)) in seen_pairs:
                continue
            gap = abs(math.log(strength.get(b, 1.0)) - la) + 0.25 * comparisons_count.get(b, 0)
            if gap < best_gap:
                best, best_gap = b, gap
        if best is not None:
            return (a, best) if rng.random() < 0.5 else (best, a)
    return None
