"""Cross judge score normalization.

Every method takes the same input (a list of composite observations) and
returns the same output shape, so they can be compared side by side on the
organizer's results page and in the normalization proof. JUDGING.md derives
each method and explains why ``offset`` is the default.
"""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from statistics import fmean, pstdev

from .bradley_terry import bradley_terry, pairs_from_scores
from .scoring import Observation


@dataclass
class ProjectResult:
    project: str
    score: float | None
    n_reviews: int
    raw_mean: float | None
    stderr: float | None = None


@dataclass
class JudgeDiagnostic:
    judge: str
    n: int
    mean: float
    stdev: float
    bias: float = 0.0  # estimated offset in display units (positive = generous)


@dataclass
class NormalizationResult:
    method: str
    projects: dict[str, ProjectResult]
    judges: dict[str, JudgeDiagnostic]
    notes: list[str] = field(default_factory=list)


METHODS: dict[str, str] = {
    "raw": "Raw mean of composite scores",
    "zscore": "Per judge z-score",
    "shrunk_z": "Empirical Bayes shrunken z-score",
    "offset": "Judge offset model (ridge regression)",
    "bt_within": "Bradley-Terry on within judge rankings",
}
DEFAULT_METHOD = "offset"


def _index(obs: Sequence[Observation]):
    by_judge: dict[str, list[Observation]] = defaultdict(list)
    by_project: dict[str, list[Observation]] = defaultdict(list)
    for o in obs:
        by_judge[o.judge].append(o)
        by_project[o.project].append(o)
    return by_judge, by_project


def _judge_diagnostics(by_judge) -> dict[str, JudgeDiagnostic]:
    out = {}
    for j, rows in by_judge.items():
        vals = [r.value for r in rows]
        out[j] = JudgeDiagnostic(j, len(vals), fmean(vals), pstdev(vals) if len(vals) > 1 else 0.0)
    return out


def _empty(projects: Iterable[str], by_project) -> dict[str, ProjectResult]:
    res = {}
    for p in projects:
        rows = by_project.get(p, [])
        raw = fmean(r.value for r in rows) if rows else None
        res[p] = ProjectResult(p, None, len(rows), raw)
    return res


def raw_mean(obs: Sequence[Observation], projects: Iterable[str], **_) -> NormalizationResult:
    by_judge, by_project = _index(obs)
    res = _empty(projects, by_project)
    for p, r in res.items():
        rows = by_project.get(p, [])
        r.score = r.raw_mean
        if len(rows) > 1:
            r.stderr = pstdev([x.value for x in rows]) / math.sqrt(len(rows))
    return NormalizationResult("raw", res, _judge_diagnostics(by_judge))


def _z_generic(obs, projects, shrink_k: float, name: str) -> NormalizationResult:
    by_judge, by_project = _index(obs)
    diags = _judge_diagnostics(by_judge)
    res = _empty(projects, by_project)
    if not obs:
        return NormalizationResult(name, res, diags)
    g_mean = fmean(o.value for o in obs)
    g_sd = pstdev([o.value for o in obs]) or 1.0
    params = {}
    notes = []
    for j, d in diags.items():
        if shrink_k > 0:
            m = (d.n * d.mean + shrink_k * g_mean) / (d.n + shrink_k)
            var = (d.n * d.stdev**2 + shrink_k * g_sd**2) / (d.n + shrink_k)
            s = math.sqrt(var)
        else:
            m, s = d.mean, d.stdev
            if d.n < 2 or s == 0:
                notes.append(
                    f"{j}: {'one score' if d.n < 2 else 'zero variance'}, z-score undefined; "
                    "their scores carry no information under this method"
                )
        params[j] = (m, s)
        d.bias = m - g_mean
    zs: dict[str, list[float]] = defaultdict(list)
    for o in obs:
        m, s = params[o.judge]
        zs[o.project].append((o.value - m) / s if s > 0 else 0.0)
    for p, r in res.items():
        if zs.get(p):
            z = fmean(zs[p])
            r.score = g_mean + z * g_sd
            if len(zs[p]) > 1:
                r.stderr = pstdev(zs[p]) * g_sd / math.sqrt(len(zs[p]))
    return NormalizationResult(name, res, diags, notes)


def zscore(obs, projects, **_) -> NormalizationResult:
    return _z_generic(obs, projects, 0.0, "zscore")


def shrunk_z(obs, projects, prior_strength: float = 3.0, **_) -> NormalizationResult:
    return _z_generic(obs, projects, prior_strength, "shrunk_z")


def offset_model(
    obs: Sequence[Observation],
    projects: Iterable[str],
    judge_ridge: float = 2.0,
    project_ridge: float = 0.3,
    iterations: int = 500,
    tol: float = 1e-10,
    **_,
) -> NormalizationResult:
    """Fit x[j,p] = mu + q[p] + b[j] + noise with ridge penalties.

    Minimises  sum (x - mu - q_p - b_j)^2 + judge_ridge * sum b_j^2
                                        + project_ridge * sum q_p^2
    by exact coordinate descent (each update is the closed form minimiser
    for that block, so the objective never increases and converges to the
    unique optimum of this strictly convex problem).

    judge_ridge acts like "pseudo reviews at zero bias": a judge with n
    scores has their raw deviation multiplied by n / (n + judge_ridge)
    before it is called bias, so one generous score is not enough to
    brand someone generous, and a judge who gave everything 4 is compared
    with what other judges thought of the same projects instead of being
    divided by a zero standard deviation.
    """
    by_judge, by_project = _index(obs)
    diags = _judge_diagnostics(by_judge)
    res = _empty(projects, by_project)
    if not obs:
        return NormalizationResult("offset", res, diags)
    mu = fmean(o.value for o in obs)
    b = {j: 0.0 for j in by_judge}
    q = {p: 0.0 for p in by_project}
    prev = None
    for _ in range(iterations):
        mu = fmean(o.value - q[o.project] - b[o.judge] for o in obs)
        for j, rows in by_judge.items():
            b[j] = sum(r.value - mu - q[r.project] for r in rows) / (len(rows) + judge_ridge)
        for p, rows in by_project.items():
            q[p] = sum(r.value - mu - b[r.judge] for r in rows) / (len(rows) + project_ridge)
        obj = sum((o.value - mu - q[o.project] - b[o.judge]) ** 2 for o in obs)
        obj += judge_ridge * sum(v * v for v in b.values()) + project_ridge * sum(v * v for v in q.values())
        if prev is not None and abs(prev - obj) < tol:
            break
        prev = obj
    resid = [o.value - mu - q[o.project] - b[o.judge] for o in obs]
    dof = max(1, len(obs) - len(by_project) - len(by_judge))
    sigma = math.sqrt(sum(r * r for r in resid) / dof)
    for j, d in diags.items():
        d.bias = b[j]
    for p, r in res.items():
        if p in q:
            r.score = mu + q[p]
            r.stderr = sigma / math.sqrt(len(by_project[p]) + project_ridge)
    return NormalizationResult(
        "offset", res, diags, [f"mu={mu:.3f}, residual sigma={sigma:.3f}, judge_ridge={judge_ridge}"]
    )


def bt_within(obs: Sequence[Observation], projects: Iterable[str], **_) -> NormalizationResult:
    """Rank aggregation that ignores each judge's absolute level and spread.

    Each judge's scores are turned into the pairwise preferences they imply
    (A beat B because this judge scored A higher; equal scores are half a
    win each), then a Bradley-Terry model is fitted to all preferences.
    Any monotone distortion of a judge's scale, generous, harsh, compressed
    or stretched, produces the same preferences, so it cancels exactly.
    """
    by_judge, by_project = _index(obs)
    diags = _judge_diagnostics(by_judge)
    projects = list(projects)
    res = _empty(projects, by_project)
    wins = pairs_from_scores({j: {r.project: r.value for r in rows} for j, rows in by_judge.items()})
    reviewed = [p for p in projects if p in by_project]
    if not reviewed or not obs:
        return NormalizationResult("bt_within", res, diags)
    strength = bradley_terry(reviewed, wins)
    logs = {p: math.log(strength[p]) for p in reviewed}
    lm, ls = fmean(logs.values()), (pstdev(list(logs.values())) or 1.0)
    g_mean = fmean(o.value for o in obs)
    g_sd = pstdev([o.value for o in obs]) or 1.0
    for p in reviewed:
        res[p].score = g_mean + (logs[p] - lm) / ls * g_sd
    notes = [f"{sum(wins.values()):.1f} implied comparisons from {len(by_judge)} judges"]
    return NormalizationResult("bt_within", res, diags, notes)


REGISTRY: dict[str, Callable[..., NormalizationResult]] = {
    "raw": raw_mean,
    "zscore": zscore,
    "shrunk_z": shrunk_z,
    "offset": offset_model,
    "bt_within": bt_within,
}


def normalize(method: str, obs: Sequence[Observation], projects: Iterable[str], **kw) -> NormalizationResult:
    if method not in REGISTRY:
        raise ValueError(f"unknown normalization method '{method}'")
    return REGISTRY[method](list(obs), list(projects), **kw)


def rank(result: NormalizationResult) -> list[tuple[int, ProjectResult]]:
    """Competition ranking (1, 2, 2, 4). Unreviewed projects go last, unranked.

    Ties are decided by score rounded to 4 decimals; we do not invent a
    tie break an organizer did not choose.
    """
    scored = [r for r in result.projects.values() if r.score is not None]
    scored.sort(key=lambda r: (-round(r.score, 4), -r.n_reviews, r.project))
    out = []
    last, last_rank = None, 0
    for i, r in enumerate(scored, start=1):
        key = round(r.score, 4)
        if key != last:
            last_rank, last = i, key
        out.append((last_rank, r))
    for r in sorted((r for r in result.projects.values() if r.score is None), key=lambda r: r.project):
        out.append((0, r))
    return out
