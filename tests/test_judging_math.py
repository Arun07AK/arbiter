"""The judging engine, tested directly on plain data."""

import json
import math
import random
from collections import Counter

import pytest
from conftest import FIXTURES

from arbiter.judging.assignment import JudgeInfo, ProjectNeed, plan_assignments
from arbiter.judging.bradley_terry import bradley_terry, pairs_from_scores
from arbiter.judging.integrity import ProjectLite, find_duplicates, judge_flags
from arbiter.judging.normalization import normalize, offset_model, rank
from arbiter.judging.pairing import next_pair
from arbiter.judging.scoring import Observation, RubricCriterion, composite, validate_values

C3 = [RubricCriterion("functionality", 1, 1, 5), RubricCriterion("quality", 1, 1, 5), RubricCriterion("innovation", 1, 1, 5)]


def test_composite_equal_weights_is_mean():
    assert composite({"functionality": 2, "quality": 4, "innovation": 3}, C3) == pytest.approx(3.0)


def test_composite_respects_weights_and_mixed_scales():
    crit = [RubricCriterion("a", 3, 1, 5), RubricCriterion("b", 1, 0, 10)]
    # a = 5 -> 1.0, b = 0 -> 0.0 ; weighted 0.75 of the 0..10 display range
    assert composite({"a": 5, "b": 0}, crit) == pytest.approx(7.5)


def test_composite_zero_weight_ignored_and_missing_returns_none():
    crit = [RubricCriterion("a", 0, 1, 5), RubricCriterion("b", 1, 1, 5)]
    assert composite({"a": 1, "b": 5}, crit) == pytest.approx(5)
    assert composite({"a": 3}, crit) is None


def test_validate_values_reports_every_problem():
    probs = validate_values({"functionality": 9, "quality": 2.5, "bogus": 1}, C3)
    assert any("between 1 and 5" in p for p in probs)
    assert any("whole number" in p for p in probs)
    assert any("missing value for 'innovation'" in p for p in probs)
    assert any("unknown criterion 'bogus'" in p for p in probs)


def synthetic(n_projects=30, n_judges=12, per_project=3, seed=1, bias_sd=0.6, noise=0.2):
    rng = random.Random(seed)
    quality = {f"p{i}": rng.gauss(0, 1) for i in range(n_projects)}
    bias = {f"j{i}": rng.gauss(0, bias_sd) for i in range(n_judges)}
    judges = list(bias)
    obs = []
    for p in quality:
        for j in rng.sample(judges, per_project):
            obs.append(Observation(j, p, 3 + quality[p] + bias[j] + rng.gauss(0, noise)))
    return quality, bias, obs


def spearman(a, b):
    keys = list(a)
    ra = {k: r for r, k in enumerate(sorted(keys, key=lambda k: a[k]))}
    rb = {k: r for r, k in enumerate(sorted(keys, key=lambda k: b[k]))}
    n = len(keys)
    return 1 - 6 * sum((ra[k] - rb[k]) ** 2 for k in keys) / (n * (n * n - 1))


def test_offset_model_recovers_judge_bias():
    quality, bias, obs = synthetic(seed=3, noise=0.05)
    res = offset_model(obs, quality, judge_ridge=0.0, project_ridge=0.0)
    est = {j: d.bias for j, d in res.judges.items()}
    # biases are identified up to a constant shift
    shift = sum(est[j] - bias[j] for j in est) / len(est)
    for j in est:
        assert est[j] - shift == pytest.approx(bias[j], abs=0.15)


def test_offset_beats_raw_mean_when_judges_are_biased():
    wins = 0
    for seed in range(20):
        quality, _, obs = synthetic(seed=seed, bias_sd=0.8, noise=0.3)
        raw = normalize("raw", obs, quality)
        off = normalize("offset", obs, quality)
        s_raw = spearman(quality, {p: r.score for p, r in raw.projects.items()})
        s_off = spearman(quality, {p: r.score for p, r in off.projects.items()})
        wins += s_off > s_raw
    assert wins >= 16


def test_flat_judge_does_not_break_anything():
    obs = [Observation("flat", f"p{i}", 4.0) for i in range(3)] + [
        Observation("a", "p0", 2.0), Observation("a", "p1", 3.0), Observation("a", "p2", 5.0),
        Observation("single", "p1", 5.0)]
    for method in ("raw", "zscore", "shrunk_z", "offset", "bt_within"):
        res = normalize(method, obs, ["p0", "p1", "p2", "p3"])
        for r in res.projects.values():
            assert r.score is None or math.isfinite(r.score)
        assert res.projects["p3"].score is None  # unreviewed stays unranked, not zero
    z = normalize("zscore", obs, ["p0", "p1", "p2"])
    assert any("zero variance" in n for n in z.notes)
    assert any("one score" in n for n in z.notes)


def test_bt_within_is_invariant_to_a_judges_scale():
    quality, _, obs = synthetic(seed=5)
    stretched = [Observation(o.judge, o.project, (o.value * 3 - 7) if o.judge == "j0" else o.value) for o in obs]
    a = rank(normalize("bt_within", obs, quality))
    b = rank(normalize("bt_within", stretched, quality))
    # identical ordering: the judge's preferences did not change, only their numbers
    assert [r.project for _, r in a] == [r.project for _, r in b]


def test_competition_ranking_with_ties_and_unreviewed_last():
    obs = [Observation("j", "a", 5), Observation("j", "b", 5), Observation("j", "c", 3)]
    ranked = rank(normalize("raw", obs, ["a", "b", "c", "d"]))
    assert [(k, r.project) for k, r in ranked] == [(1, "a"), (1, "b"), (3, "c"), (0, "d")]


def test_bradley_terry_recovers_order_and_stays_finite():
    rng = random.Random(7)
    true = {f"p{i}": math.exp(i / 3) for i in range(10)}
    wins = Counter()
    items = list(true)
    for _ in range(600):
        a, b = rng.sample(items, 2)
        if rng.random() < true[a] / (true[a] + true[b]):
            wins[(a, b)] += 1
        else:
            wins[(b, a)] += 1
    s = bradley_terry(items, wins)
    assert spearman(true, s) > 0.9
    undefeated = bradley_terry(["x", "y"], {("x", "y"): 5})
    assert math.isfinite(undefeated["x"]) and undefeated["x"] > undefeated["y"]


def test_pairs_from_scores_half_wins_for_ties():
    w = pairs_from_scores({"j": {"a": 4, "b": 4, "c": 2}})
    assert w[("a", "b")] == 0.5 and w[("b", "a")] == 0.5 and w[("a", "c")] == 1


def test_assignment_meets_targets_respects_conflicts_and_balances():
    needs = [ProjectNeed(f"p{i}", "t1" if i % 2 else "t2", f"team{i}", 3) for i in range(20)]
    judges = [JudgeInfo(f"j{i}", frozenset({"t1", "t2"})) for i in range(8)]
    conflicts = {"j0": {"team0", "team1"}, "j1": {"team2"}}
    plan = plan_assignments(needs, judges, conflicts=conflicts, seed=1)
    got = Counter(p for _, p in plan.pairs)
    assert all(got[n.project] == 3 for n in needs) and not plan.unmet
    assert len(set(plan.pairs)) == len(plan.pairs)
    assert ("j0", "p0") not in plan.pairs and ("j0", "p1") not in plan.pairs and ("j1", "p2") not in plan.pairs
    loads = Counter(j for j, _ in plan.pairs)
    assert max(loads.values()) - min(loads.values()) <= 1
    assert plan == plan_assignments(needs, judges, conflicts=conflicts, seed=1)  # deterministic


def test_assignment_prefers_expertise_and_keeps_existing():
    needs = [ProjectNeed("p1", "sec", "t1", 1)]
    judges = [JudgeInfo("generalist", frozenset()), JudgeInfo("expert", frozenset({"sec"}))]
    assert plan_assignments(needs, judges).pairs == [("expert", "p1")]
    again = plan_assignments(needs, judges, existing={("expert", "p1")})
    assert again.pairs == [("generalist", "p1")]


def test_assignment_reports_unmet_when_impossible():
    needs = [ProjectNeed("p1", None, "t1", 2)]
    judges = [JudgeInfo("j1", frozenset()), JudgeInfo("j2", frozenset())]
    plan = plan_assignments(needs, judges, conflicts={"j2": {"t1"}})
    assert plan.pairs == [("j1", "p1")] and plan.unmet == {"p1": 1}


def test_fixture_awkward_cases_are_detected():
    d = json.loads(FIXTURES.read_text())
    dups = find_duplicates(ProjectLite(p["id"], p["team"], p["title"], p["repo_url"], p["submitted_at"]) for p in d["projects"])
    assert ("prj_41", "prj_07", "same repository URL") in dups
    obs = [Observation(s["judge"], s["project"], composite(s["criteria"], C3)) for s in d["scores"]]
    flat = [f.subject for f in judge_flags(obs) if f.kind == "flat_judge"]
    assert flat == ["jdg_07"]


def test_next_pair_never_repeats_and_skips_ineligible():
    seen = {frozenset(("a", "b"))}
    for seed in range(20):
        pair = next_pair(["a", "b", "c"], {}, seen, {}, seed=seed)
        assert pair is not None and frozenset(pair) != frozenset(("a", "b"))
    assert next_pair(["a", "b"], {}, {frozenset(("a", "b"))}, {}) is None


def test_close_calls_are_flagged_only_when_the_gap_is_within_noise():
    from arbiter.judging.integrity import close_call_flags

    ranked = [("a", 4.30, 0.10), ("b", 4.28, 0.10), ("c", 3.50, 0.10), ("d", 3.49, 0.10)]
    flags = close_call_flags(ranked, boundaries=2)
    assert [f.subject for f in flags] == ["a vs b"]  # b vs c is a clear gap; c vs d is not a prize boundary
    assert close_call_flags([("a", 4.0, None), ("b", 3.9, None)], 1) == []
