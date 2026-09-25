"""Evidence that Arbiter's normalization recovers true project quality.

Reproducible, offline, standard library only:

    python tools/normalization_proof.py            # writes docs/NORMALIZATION-PROOF.md
    python tools/normalization_proof.py --sims 50  # quicker

Part 1 simulates judging on the exact review graph of the shared fixture
(41 projects, 30 judges, 126 reviews, 2 to 5 reviews per project), with a
known true quality per project and known judge distortions, then asks each
method to recover the truth. Part 2 applies the methods to the real fixture
scores. Part 3 measures how fast pairwise Bradley-Terry recovers a ranking.
"""

from __future__ import annotations

import argparse
import json
import math
import random
import statistics
import sys
import time
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from arbiter.judging.bradley_terry import bradley_terry  # noqa: E402
from arbiter.judging.normalization import METHODS, normalize, rank  # noqa: E402
from arbiter.judging.pairing import next_pair  # noqa: E402
from arbiter.judging.scoring import Observation  # noqa: E402

CRITERIA = ("functionality", "quality", "innovation")
ORDER = ["raw", "zscore", "shrunk_z", "offset", "bt_within"]


# ---------------------------------------------------------------- statistics
def ranks(values: dict[str, float]) -> dict[str, float]:
    """Average ranks (1 = best), ties share the mean rank."""
    items = sorted(values.items(), key=lambda kv: -kv[1])
    out, i = {}, 0
    while i < len(items):
        j = i
        while j + 1 < len(items) and items[j + 1][1] == items[i][1]:
            j += 1
        for k in range(i, j + 1):
            out[items[k][0]] = (i + j) / 2 + 1
        i = j + 1
    return out


def spearman(a: dict[str, float], b: dict[str, float]) -> float:
    keys = sorted(set(a) & set(b))
    ra, rb = ranks({k: a[k] for k in keys}), ranks({k: b[k] for k in keys})
    xa, xb = [ra[k] for k in keys], [rb[k] for k in keys]
    ma, mb = statistics.fmean(xa), statistics.fmean(xb)
    num = sum((x - ma) * (y - mb) for x, y in zip(xa, xb, strict=True))
    den = math.sqrt(sum((x - ma) ** 2 for x in xa) * sum((y - mb) ** 2 for y in xb))
    return num / den if den else 0.0


def kendall(a: dict[str, float], b: dict[str, float]) -> float:
    keys = sorted(set(a) & set(b))
    conc = disc = 0
    for i in range(len(keys)):
        for j in range(i + 1, len(keys)):
            s = (a[keys[i]] - a[keys[j]]) * (b[keys[i]] - b[keys[j]])
            if s > 0:
                conc += 1
            elif s < 0:
                disc += 1
    n = len(keys) * (len(keys) - 1) / 2
    return (conc - disc) / n if n else 0.0


def top_overlap(truth: dict[str, float], est: dict[str, float], k: int) -> float:
    t = set(sorted(truth, key=lambda p: -truth[p])[:k])
    e = set(sorted(est, key=lambda p: (-est[p], p))[:k])
    return len(t & e) / k


def mean_ci(xs: list[float]) -> str:
    m = statistics.fmean(xs)
    se = statistics.stdev(xs) / math.sqrt(len(xs)) if len(xs) > 1 else 0.0
    return f"{m:.3f} ± {1.96 * se:.3f}"


# ---------------------------------------------------------------- fixture
def load_fixture():
    data = json.loads((ROOT / "data" / "fixtures.json").read_text())
    projects = [p["id"] for p in data["projects"]]
    edges = [(s["judge"], s["project"]) for s in data["scores"]]
    obs = [Observation(s["judge"], s["project"], statistics.fmean(s["criteria"][c] for c in CRITERIA))
           for s in data["scores"]]
    titles = {p["id"]: p["title"] for p in data["projects"]}
    return data, projects, edges, obs, titles


def scores_of(method: str, obs, projects) -> dict[str, float]:
    res = normalize(method, obs, projects)
    return {p: r.score for p, r in res.projects.items() if r.score is not None}


# ---------------------------------------------------------------- simulation
SCENARIOS = {
    "control: no judge distortion": dict(bias=0.0, scale=0.0, flat=0, harsh=0),
    "leniency bias only": dict(bias=0.45, scale=0.0, flat=0, harsh=0),
    "bias + scale use": dict(bias=0.45, scale=0.35, flat=0, harsh=0),
    "bias + scale + flat and harsh judges (fixture-like)": dict(bias=0.45, scale=0.35, flat=2, harsh=2),
}


def simulate(edges, projects, rng: random.Random, bias, scale, flat, harsh, noise=0.45):
    """One synthetic event on a fixed review graph.

    true quality q_p ~ N(0, 0.6); judge j reports, per criterion,
    round(clip(3.4 + s_j * q_p + b_j + e, 1, 5)) with b_j ~ N(0, bias),
    log s_j ~ N(0, scale), e ~ N(0, noise). "flat" judges answer 4 for every
    criterion (like jdg_07) and "harsh" judges get an extra -1.2 offset.
    Composite = mean of the three integer criteria, like the real rubric.
    """
    q = {p: rng.gauss(0, 0.6) for p in projects}
    judges = sorted({j for j, _ in edges})
    b = {j: rng.gauss(0, bias) if bias else 0.0 for j in judges}
    s = {j: math.exp(rng.gauss(0, scale)) if scale else 1.0 for j in judges}
    special = rng.sample(judges, flat + harsh)
    flat_j, harsh_j = set(special[:flat]), set(special[flat:])
    for j in harsh_j:
        b[j] -= 1.2
    obs = []
    for j, p in edges:
        if j in flat_j:
            vals = [4, 4, 4]
        else:
            vals = [min(5, max(1, round(3.4 + s[j] * q[p] + b[j] + rng.gauss(0, noise)))) for _ in CRITERIA]
        obs.append(Observation(j, p, statistics.fmean(vals)))
    return q, obs


def part1(edges, projects, sims: int, seed: int):
    out = {}
    for name, params in SCENARIOS.items():
        rng = random.Random(f"{seed}:{name}")
        metr = {m: defaultdict(list) for m in ORDER}
        for _ in range(sims):
            q, obs = simulate(edges, projects, rng, **params)
            for m in ORDER:
                est = scores_of(m, obs, projects)
                metr[m]["spearman"].append(spearman(q, est))
                metr[m]["kendall"].append(kendall(q, est))
                metr[m]["top5"].append(top_overlap(q, est, 5))
                metr[m]["top1"].append(1.0 if top_overlap(q, est, 1) == 1.0 else 0.0)
        out[name] = metr
    return out


def part1_dense(projects, sims: int, seed: int, reviews: int = 5, n_judges: int = 30):
    """Same model, but on a denser synthetic graph (5 reviews each) to show how
    the gap between methods changes when every project gets more eyes."""
    rng = random.Random(f"{seed}:dense")
    judges = [f"j{i:02d}" for i in range(n_judges)]
    metr = {m: defaultdict(list) for m in ORDER}
    for _ in range(sims):
        edges = []
        for p in projects:
            for j in rng.sample(judges, reviews):
                edges.append((j, p))
        q, obs = simulate(edges, projects, rng, **SCENARIOS["bias + scale + flat and harsh judges (fixture-like)"])
        for m in ORDER:
            est = scores_of(m, obs, projects)
            metr[m]["spearman"].append(spearman(q, est))
            metr[m]["top5"].append(top_overlap(q, est, 5))
    return metr


# ---------------------------------------------------------------- BT curve
def part3(sims: int, seed: int, n: int = 41):
    """Random pairs versus Arbiter's active pair selection (judging/pairing.py)."""
    rng = random.Random(f"{seed}:bt")
    rows = []
    for per_project in (2, 4, 8, 12, 16):
        res = {"random": ([], []), "active": ([], [])}
        for sim in range(sims):
            items = [f"p{i:02d}" for i in range(n)]
            true = {i: rng.gauss(0, 1.0) for i in items}
            games = n * per_project // 2
            for mode in ("random", "active"):
                wins: dict = defaultdict(float)
                count: dict = defaultdict(int)
                seen: set = set()
                strength = {i: 1.0 for i in items}
                for g in range(games):
                    if mode == "random":
                        a, b2 = rng.sample(items, 2)
                    else:
                        if g % 20 == 0 and g:
                            strength = bradley_terry(items, wins)
                        pair = next_pair(items, count, seen, strength, seed=sim * 7919 + g)
                        if pair is None:
                            break
                        a, b2 = pair
                    seen.add(frozenset((a, b2)))
                    count[a] += 1
                    count[b2] += 1
                    pa = 1 / (1 + math.exp(-(true[a] - true[b2])))
                    if rng.random() < pa:
                        wins[(a, b2)] += 1
                    else:
                        wins[(b2, a)] += 1
                est = bradley_terry(items, wins)
                res[mode][0].append(spearman(true, est))
                res[mode][1].append(top_overlap(true, est, 5))
        rows.append((per_project, *(statistics.fmean(x) for m in ("random", "active") for x in res[m])))
    return rows


# ---------------------------------------------------------------- report
def build(sims: int, seed: int) -> str:
    t0 = time.time()
    data, projects, edges, obs, titles = load_fixture()
    counts = defaultdict(int)
    for _, p in edges:
        counts[p] += 1
    sim = part1(edges, projects, sims, seed)
    dense = part1_dense(projects, max(20, sims // 2), seed)
    bt = part3(max(20, sims // 2), seed)

    L = []
    w = L.append
    w("# Normalization proof")
    w("")
    w("Generated by `python tools/normalization_proof.py` "
      f"(seed {seed}, {sims} simulated events per scenario, {time.time() - t0:.0f} s on one core). "
      "Standard library only; rerun it to reproduce every number below.")
    w("")
    w("## Question")
    w("")
    w("Judges differ. Some are generous, some harsh, some use the whole 1 to 5 range and some "
      "give everything a 4. With 2 to 5 reviews per project, a project's raw average depends on "
      "who happened to review it. Does Arbiter's default method (judge offset model) actually "
      "recover the true order better than a raw mean, and does it avoid making things worse when "
      "judges are fair?")
    w("")
    w("## Part 1: simulation on the fixture's own review graph")
    w("")
    w(f"The graph is exactly the one in `data/fixtures.json`: {len(projects)} projects, "
      f"{len({j for j, _ in edges})} judges, {len(edges)} reviews, "
      f"{min(counts.values())} to {max(counts.values())} reviews per project. For each simulated event "
      "we draw a true quality per project and a distortion per judge, generate integer 1 to 5 criterion "
      "scores, average them into the composite exactly like the real rubric, and ask each method to "
      "rank the projects. Metrics compare the method's order with the true order; ± is a 95% interval "
      "over simulated events.")
    w("")
    w("Model: criterion score = round(clip(3.4 + s_j * q_p + b_j + e, 1, 5)), q_p ~ N(0, 0.6), "
      "b_j ~ N(0, 0.45), log s_j ~ N(0, 0.35), e ~ N(0, 0.45). Flat judges answer 4/4/4 for everything "
      "(like `jdg_07`); harsh judges get an extra -1.2 (like `jdg_01`).")
    w("")
    for name, metr in sim.items():
        w(f"### {name}")
        w("")
        w("| method | Spearman vs truth | Kendall tau | top 5 overlap | true winner ranked 1st |")
        w("|---|---|---|---|---|")
        best = max(ORDER, key=lambda m: statistics.fmean(metr[m]["spearman"]))
        for m in ORDER:
            label = f"**{m}**" if m == best else m
            w(f"| {label} ({METHODS[m]}) | {mean_ci(metr[m]['spearman'])} | {mean_ci(metr[m]['kendall'])} | "
              f"{mean_ci(metr[m]['top5'])} | {statistics.fmean(metr[m]['top1']):.0%} |")
        w("")
    names = list(SCENARIOS)

    def m_(scn, m, k="spearman"):
        return statistics.fmean(sim[names[scn]][m][k])

    w("### Reading the tables")
    w("")
    w(f"* Fixture-like scenario: offset {m_(3, 'offset'):.3f}, shrunken z {m_(3, 'shrunk_z'):.3f}, "
      f"raw mean {m_(3, 'raw'):.3f}, per judge z {m_(3, 'zscore'):.3f} (Spearman). Top 5 overlap: offset "
      f"{m_(3, 'offset', 'top5'):.2f} vs raw {m_(3, 'raw', 'top5'):.2f}.")
    w(f"* Control scenario (fair judges): offset {m_(0, 'offset'):.3f} vs raw {m_(0, 'raw'):.3f}, while per judge "
      f"z drops to {m_(0, 'zscore'):.3f}. The offset model costs little when normalization is not needed, "
      "which is the property that makes it safe as a default. Plain z-scores do not have it.")
    w("* Why z-scores struggle here: most judges score only 2 to 6 projects, so their mean and standard "
      "deviation are mostly noise, and a flat judge has a standard deviation of zero. The shrunken "
      "z-score and the offset model both pull small sample judges back toward zero bias.")
    w("* The offset model and the shrunken z-score are close; where their intervals overlap we do not "
      "claim a winner. We default to the offset model because it degrades least in the control case, "
      "it produces a per judge offset in score units that an organizer can read (Part 2), and it gives "
      "each project a standard error.")
    w("* Within judge Bradley-Terry is immune to any monotone distortion of a judge's scale, but it "
      "throws away the size of score gaps, so on a sparse graph it pays in noise what it gains in "
      "robustness.")
    w("")
    w("### Denser graph: 5 reviews per project, same fixture-like judges")
    w("")
    w("| method | Spearman vs truth | top 5 overlap |")
    w("|---|---|---|")
    for m in ORDER:
        w(f"| {m} | {mean_ci(dense[m]['spearman'])} | {mean_ci(dense[m]['top5'])} |")
    w("")
    w("More reviews help every method, and once each judge has more data even per judge z-scores beat "
      "the raw mean. Reviews per project matter more than the choice of method, which is why the "
      "assignment planner fills coverage before anything else and the Results tab flags under "
      "reviewed projects.")
    w("")

    # ---------------- part 2: the real fixture
    w("## Part 2: the real fixture scores")
    w("")
    res = {m: normalize(m, obs, projects) for m in ORDER}
    off = res["offset"]
    w("### Estimated judge offsets (offset model)")
    w("")
    w("Positive means generous. The shrinkage is visible: a judge with one review cannot be called "
      "biased on the strength of one score.")
    w("")
    w("| judge | reviews | raw mean | raw stdev | estimated offset |")
    w("|---|---|---|---|---|")
    diag = sorted(off.judges.values(), key=lambda d: d.bias)
    for d in diag[:6] + [None] + diag[-6:]:
        if d is None:
            w("| ... | | | | |")
            continue
        w(f"| `{d.judge}` | {d.n} | {d.mean:.2f} | {d.stdev:.2f} | {d.bias:+.2f} |")
    flat = off.judges.get("jdg_07")
    if flat:
        w("")
        w(f"`jdg_07` (the flat judge, stdev {flat.stdev:.2f}) gets offset {flat.bias:+.2f}: the model "
          "compares their constant 4.00 with what other judges thought of the same three projects, "
          "instead of dividing by a zero standard deviation.")
    w("")
    w("### How much the method changes the podium")
    w("")
    rk = {m: {r.project: k for k, r in rank(res[m]) if k} for m in ORDER}
    top_off = [r.project for k, r in rank(off)][:10]
    w("| project | reviews | raw mean | raw rank | offset score | offset rank | bt_within rank |")
    w("|---|---|---|---|---|---|---|")
    for p in top_off:
        r = off.projects[p]
        w(f"| {titles[p]} `{p}` | {r.n_reviews} | {r.raw_mean:.3f} | {rk['raw'][p]} | {r.score:.3f} | "
          f"{rk['offset'][p]} | {rk['bt_within'][p]} |")
    w("")
    moved = sorted(projects, key=lambda p: -abs(rk["raw"][p] - rk["offset"][p]))[:5]
    w("Largest rank moves between raw mean and offset model: " + ", ".join(
        f"{titles[p]} ({rk['raw'][p]} to {rk['offset'][p]})" for p in moved) + ".")
    w("")
    w("### Agreement between methods on the real data (Spearman)")
    w("")
    sc = {m: {p: r.score for p, r in res[m].projects.items() if r.score is not None} for m in ORDER}
    w("| | " + " | ".join(ORDER) + " |")
    w("|---" * (len(ORDER) + 1) + "|")
    for a in ORDER:
        w(f"| {a} | " + " | ".join(f"{spearman(sc[a], sc[b]):.2f}" for b in ORDER) + " |")
    w("")
    w("The organizer sees this comparison live on the Results tab (`/api/v1/events/{id}/compare`) "
      "before choosing which method to publish, and the choice is written to the audit log and into "
      "the signed results snapshot.")
    w("")

    # ---------------- part 3
    w("## Part 3: pairwise judging (Bradley-Terry) recovery curve")
    w("")
    w("41 projects with true strengths on a logit scale (sd 1). Each comparison is won with the "
      "Bradley-Terry probability. We fit Arbiter's MM solver (with its weak prior, which keeps "
      "undefeated projects finite) and compare with the truth.")
    w("")
    w("| comparisons per project | Spearman, random pairs | top 5, random pairs | Spearman, active pairs | top 5, active pairs |")
    w("|---|---|---|---|---|")
    for per, s1, t1, s2, t2 in bt:
        w(f"| {per} | {s1:.3f} | {t1:.3f} | {s2:.3f} | {t2:.3f} |")
    w("")
    w("\"Active pairs\" is the selector judges actually get in pairwise mode (`judging/pairing.py`): "
      "coverage first, then the closest current strength, never the same pair twice. "
      "Pairwise judging needs many comparisons before it matches a rubric score's accuracy, so Arbiter "
      "treats it as a complement to rubric scoring (`judging_mode = both`, used for tie breaks "
      "and for finalist rounds) rather than a replacement.")
    w("")
    w("## Limits of this evidence")
    w("")
    w("* The simulation model is ours; real judges may distort scores in ways it does not capture "
      "(for example, being harsh only on one track). The offset model has one offset per judge, "
      "not per judge and track.")
    w("* All numbers are for the fixture's sparse graph. The dense graph section shows the trend "
      "with more reviews.")
    w("* Normalization cannot fix a project that only one careless judge saw. Arbiter flags "
      "under reviewed projects and single review judges on the Results tab so an organizer can "
      "assign more reviews before publishing.")
    return "\n".join(L) + "\n"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--sims", type=int, default=200)
    ap.add_argument("--seed", type=int, default=2026)
    ap.add_argument("--out", default=str(ROOT / "docs" / "NORMALIZATION-PROOF.md"))
    a = ap.parse_args()
    text = build(a.sims, a.seed)
    Path(a.out).write_text(text)
    print(f"wrote {a.out}")


if __name__ == "__main__":
    main()
