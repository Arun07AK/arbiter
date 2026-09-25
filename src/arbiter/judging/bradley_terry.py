"""Bradley-Terry estimation with the MM algorithm (Hunter, 2004).

P(i beats j) = s_i / (s_i + s_j). We add a weak prior: every item plays one
virtual win and one virtual loss against a fixed anchor of strength 1. That
keeps estimates finite for items that never lost (or never won) and keeps
disconnected comparison graphs on one comparable scale.
"""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Iterable, Mapping

Pair = tuple[str, str]  # (winner, loser)


def pairs_from_scores(scores_by_judge: Mapping[str, Mapping[str, float]]) -> dict[Pair, float]:
    """Convert per judge scores into (winner, loser) -> weight counts. Ties give 0.5 each way."""
    wins: dict[Pair, float] = defaultdict(float)
    for scores in scores_by_judge.values():
        items = sorted(scores.items())
        for a in range(len(items)):
            for b in range(a + 1, len(items)):
                (pa, va), (pb, vb) = items[a], items[b]
                if va > vb:
                    wins[(pa, pb)] += 1.0
                elif vb > va:
                    wins[(pb, pa)] += 1.0
                else:
                    wins[(pa, pb)] += 0.5
                    wins[(pb, pa)] += 0.5
    return dict(wins)


def bradley_terry(
    items: Iterable[str],
    wins: Mapping[Pair, float],
    prior: float = 1.0,
    iterations: int = 2000,
    tol: float = 1e-9,
) -> dict[str, float]:
    items = list(items)
    idx = set(items)
    w = defaultdict(float)  # total wins per item
    n = defaultdict(float)  # games between unordered pair
    for (a, b), c in wins.items():
        if a not in idx or b not in idx or a == b:
            continue
        w[a] += c
        key = (a, b) if a < b else (b, a)
        n[key] += c
    opponents: dict[str, list[tuple[str, float]]] = defaultdict(list)
    for (a, b), c in n.items():
        opponents[a].append((b, c))
        opponents[b].append((a, c))
    s = {i: 1.0 for i in items}
    for _ in range(iterations):
        new = {}
        for i in items:
            num = w[i] + prior
            den = sum(c / (s[i] + s[j]) for j, c in opponents[i]) + 2 * prior / (s[i] + 1.0)
            new[i] = num / den if den > 0 else s[i]
        # fix the scale: geometric mean 1
        g = math.exp(sum(math.log(v) for v in new.values()) / len(new)) if new else 1.0
        new = {i: v / g for i, v in new.items()}
        delta = max((abs(math.log(new[i]) - math.log(s[i])) for i in items), default=0.0)
        s = new
        if delta < tol:
            break
    return s


def win_probability(s: Mapping[str, float], a: str, b: str) -> float:
    return s[a] / (s[a] + s[b])
