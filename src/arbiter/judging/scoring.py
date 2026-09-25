"""Rubric scoring: turn raw per criterion values into one composite number."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass


@dataclass(frozen=True)
class RubricCriterion:
    key: str
    weight: float
    min_score: int
    max_score: int


@dataclass(frozen=True)
class Observation:
    """One judge's composite score for one project, on the display scale."""

    judge: str
    project: str
    value: float


def display_scale(criteria: Sequence[RubricCriterion]) -> tuple[float, float]:
    lo = min(c.min_score for c in criteria)
    hi = max(c.max_score for c in criteria)
    return float(lo), float(hi)


def composite(values: Mapping[str, float], criteria: Sequence[RubricCriterion]) -> float | None:
    """Weighted mean of criteria, each first rescaled to [0, 1].

    Rescaling first means a 1..10 criterion and a 1..5 criterion can share a
    rubric without the wider one silently dominating. The result is mapped
    back onto the rubric's overall display range so judges and organizers
    read the same units they scored in. Criteria with weight zero are
    recorded but do not count. Returns None if no weighted criterion has a
    value, so a partial score never masquerades as a low one.
    """
    total_w = 0.0
    acc = 0.0
    for c in criteria:
        if c.weight <= 0 or c.key not in values:
            continue
        span = c.max_score - c.min_score
        frac = (float(values[c.key]) - c.min_score) / span
        acc += c.weight * frac
        total_w += c.weight
    if total_w == 0:
        return None
    lo, hi = display_scale(criteria)
    return lo + (acc / total_w) * (hi - lo)


def validate_values(values: Mapping[str, float], criteria: Sequence[RubricCriterion]) -> list[str]:
    """Return a list of human readable problems, empty when valid."""
    problems = []
    keys = {c.key for c in criteria}
    for c in criteria:
        if c.key not in values:
            problems.append(f"missing value for '{c.key}'")
            continue
        v = values[c.key]
        if not isinstance(v, (int, float)) or isinstance(v, bool) or int(v) != v:
            problems.append(f"'{c.key}' must be a whole number")
        elif not c.min_score <= v <= c.max_score:
            problems.append(f"'{c.key}' must be between {c.min_score} and {c.max_score}")
    for k in values:
        if k not in keys:
            problems.append(f"unknown criterion '{k}'")
    return problems
