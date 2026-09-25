"""Integrity checks an organizer should see before publishing results."""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from statistics import fmean, pstdev
from urllib.parse import urlparse

from .scoring import Observation


@dataclass
class Flag:
    kind: str
    severity: str  # info | warn | block
    subject: str
    message: str

    def as_dict(self):
        return self.__dict__.copy()


def judge_flags(obs: Sequence[Observation], min_n: int = 2) -> list[Flag]:
    by_judge = defaultdict(list)
    for o in obs:
        by_judge[o.judge].append(o.value)
    flags = []
    means = {j: fmean(v) for j, v in by_judge.items()}
    if len(means) >= 3:
        mm, ms = fmean(means.values()), pstdev(list(means.values()))
    else:
        mm, ms = 0.0, 0.0
    for j, vals in sorted(by_judge.items()):
        if len(vals) >= min_n and pstdev(vals) == 0:
            flags.append(Flag("flat_judge", "warn", j,
                              f"gave every one of {len(vals)} projects the same composite ({vals[0]:.2f}); "
                              "they carry ranking information only through their offset"))
        if len(vals) == 1:
            flags.append(Flag("single_review_judge", "info", j,
                              "scored only one project; their bias is barely identifiable, so the offset model shrinks it strongly toward zero"))
        if ms > 0 and abs(means[j] - mm) > 2 * ms:
            direction = "generous" if means[j] > mm else "harsh"
            flags.append(Flag("outlier_judge", "info", j,
                              f"mean {means[j]:.2f} vs panel {mm:.2f}; unusually {direction}"))
    return flags


def coverage_flags(review_counts: dict[str, int], target: int) -> list[Flag]:
    flags = []
    for p, n in sorted(review_counts.items()):
        if n == 0:
            flags.append(Flag("unreviewed", "block", p, "no reviews yet; cannot be ranked"))
        elif n < target:
            flags.append(Flag("under_reviewed", "warn", p, f"{n} of {target} target reviews"))
    return flags


_STOP = re.compile(r"[^a-z0-9]+")


def normalise_title(t: str) -> str:
    return _STOP.sub(" ", t.lower()).strip()


def normalise_repo(url: str) -> str:
    if not url:
        return ""
    u = urlparse(url.strip().lower())
    path = u.path.rstrip("/")
    if path.endswith(".git"):
        path = path[:-4]
    return f"{u.netloc.removeprefix('www.')}{path}"


@dataclass(frozen=True)
class ProjectLite:
    id: str
    team: str
    title: str
    repo_url: str
    submitted_at: str  # ISO, used to decide which copy is the original


def find_duplicates(projects: Iterable[ProjectLite]) -> list[tuple[str, str, str]]:
    """Return (duplicate_id, original_id, reason). Earliest submission is the original."""
    projects = sorted(projects, key=lambda p: (p.submitted_at or "~", p.id))
    seen_repo: dict[str, str] = {}
    seen_title: dict[tuple[str, str], str] = {}
    seen_title_any: dict[str, str] = {}
    out = []
    for p in projects:
        repo = normalise_repo(p.repo_url)
        title = normalise_title(p.title)
        if repo and repo in seen_repo:
            out.append((p.id, seen_repo[repo], "same repository URL"))
        elif (p.team, title) in seen_title:
            out.append((p.id, seen_title[(p.team, title)], "same team and title"))
        elif title and title in seen_title_any:
            out.append((p.id, seen_title_any[title], "same title as another team (review manually)"))
        if repo:
            seen_repo.setdefault(repo, p.id)
        seen_title.setdefault((p.team, title), p.id)
        seen_title_any.setdefault(title, p.id)
    return out


def close_call_flags(ranked: Sequence[tuple[str, float, float | None]], boundaries: int,
                     label: str = "prize") -> list[Flag]:
    """Flag prize boundaries that the data cannot actually separate.

    ``ranked`` is (project, score, stderr) in rank order. For each of the
    first ``boundaries`` boundaries (between place k and k+1) we compare the
    score gap with the standard error of that gap. A gap smaller than one
    standard error means the order could easily flip with one more review,
    so the organizer is told before publishing instead of after.
    """
    flags = []
    for k in range(min(boundaries, len(ranked) - 1)):
        a, b = ranked[k], ranked[k + 1]
        if a[2] is None or b[2] is None:
            continue
        gap = a[1] - b[1]
        se = (a[2] ** 2 + b[2] ** 2) ** 0.5
        if se > 0 and gap < se:
            flags.append(Flag("close_call", "warn", f"{a[0]} vs {b[0]}",
                              f"{label} boundary at place {k + 1}: gap {gap:.3f} is within one standard error "
                              f"({se:.3f}); consider more reviews or a pairwise finalist round"))
    return flags
