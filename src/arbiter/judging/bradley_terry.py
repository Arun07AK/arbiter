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
    items = list(dict.fromkeys(items))
    at = {item: k for k, item in enumerate(items)}
    w = [0.0] * len(items)  # total wins per item
    n: dict[tuple[int, int], float] = defaultdict(float)  # games between unordered pair
    for (a, b), c in wins.items():
        if a not in at or b not in at or a == b:
            continue
        w[at[a]] += c
        n[(at[a], at[b]) if a < b else (at[b], at[a])] += c
    pairs = [(a, b, c) for (a, b), c in n.items()]
    pairs_of: list[list[int]] = [[] for _ in items]  # positions in `pairs`
    for k, (a, b, _) in enumerate(pairs):
        pairs_of[a].append(k)
        pairs_of[b].append(k)
    s = [1.0] * len(items)
    for _ in range(iterations):
        term = [c / (s[a] + s[b]) for a, b, c in pairs]  # each pair counts for both of its items
        new = []
        for i, si in enumerate(s):
            den = sum([term[k] for k in pairs_of[i]]) + 2 * prior / (si + 1.0)
            new.append((w[i] + prior) / den if den > 0 else si)
        # fix the scale: geometric mean 1
        g = math.exp(sum(math.log(v) for v in new) / len(new)) if new else 1.0
        new = [v / g for v in new]
        delta = max((abs(math.log(v) - math.log(old)) for v, old in zip(new, s, strict=True)), default=0.0)
        s = new
        if delta < tol:
            break
    return dict(zip(items, s, strict=True))


def win_probability(s: Mapping[str, float], a: str, b: str) -> float:
    return s[a] / (s[a] + s[b])
