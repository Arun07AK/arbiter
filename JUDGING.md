# Judging

How Arbiter turns judges' scores into a ranking, why it does it that way, and how to check that
it did. Everything here is implemented in `src/arbiter/judging/` (pure functions, unit tested) and
measured in [docs/NORMALIZATION-PROOF.md](docs/NORMALIZATION-PROOF.md).

## The pipeline

```
judge scores (integers per criterion)
  -> composite per (judge, project)            scoring.py
  -> normalization across judges               normalization.py   (method chosen per event)
  -> ranking with honest ties                  normalization.rank
  -> integrity flags                           integrity.py       (shown before publishing)
  -> prizes                                    services/results.award_prizes
  -> publish: frozen snapshot + signatures     services/results.publish, records.py
```

## 1. Rubric and composite

Each event has criteria with a key, a weight (0 or more) and a scale (for example 1 to 5). The
fixture event uses functionality, quality and innovation at equal weight on 1 to 5.

A judge's composite for a project is a weighted mean of each criterion first rescaled to [0, 1],
then mapped back onto the rubric's display range:

```
composite = lo + (hi - lo) * sum_c w_c * (x_c - min_c) / (max_c - min_c) / sum_c w_c
```

Rescaling first means a 1 to 10 criterion cannot silently outweigh a 1 to 5 criterion. Criteria
with weight 0 are recorded but do not count. A score missing a weighted criterion is rejected
(422), so a partial score never looks like a low one. The composite is computed on read, never
stored, so changing weights re-ranks consistently. Criterion keys lock once scores exist (a judge's
"4 for innovation" must keep meaning that); weights stay editable and every change is audited.

## 2. Normalization: the problem

Judges differ in level (generous or harsh) and in spread (some use 1 to 5, some only 3 and 4), and
each project is seen by only a few of them: in the fixture, 2 to 5 reviews per project from 30
judges who each score 1 to 11 projects. A project's raw mean therefore depends partly on which
judges it drew. Normalization tries to remove the judge effect while keeping the project effect.

## 3. The methods

All five take the same input (composite observations) and return the same output, so the
organizer can compare them side by side (`GET /api/v1/events/{id}/methods`, Results tab) and pick
one at publish time. The choice is recorded in the audit log and in the signed snapshot.

**raw**: mean composite per project. The baseline, and what most hackathon tools do.

**zscore**: each judge's scores are standardised with that judge's own mean and standard deviation,
averaged per project, then mapped back to the panel's scale. Textbook, but it fails on sparse data:
a judge with 2 scores has a meaningless standard deviation, one score gives no standard deviation
at all, and the flat judge (`jdg_07`, 4/4/4) has zero, so their scores are discarded.

**shrunk_z**: the same, but each judge's mean and variance are pulled toward the panel's with a
prior worth k = 3 pseudo scores (empirical Bayes):

```
m_j = (n_j * mean_j + k * mean_all) / (n_j + k)
v_j = (n_j * var_j  + k * var_all ) / (n_j + k)
```

**offset** (default): a two way additive model fitted by ridge regression.

```
x[j,p] = mu + q_p + b_j + e        minimise  sum (x - mu - q_p - b_j)^2
                                             + lambda_j * sum b_j^2 + lambda_p * sum q_p^2
```

`q_p` is project quality, `b_j` is judge offset (positive = generous), `lambda_j = 2`,
`lambda_p = 0.3`. The problem is strictly convex, and we solve it by exact block coordinate descent:
each update is the closed form minimiser for that block, for example

```
b_j = sum_{p in P_j} (x[j,p] - mu - q_p) / (n_j + lambda_j)
```

so the objective never increases and converges to the unique optimum. The judge ridge is the key
design choice: it acts like `lambda_j` pseudo reviews at zero bias, so a judge's raw deviation is
multiplied by `n_j / (n_j + 2)` before it is called bias. One generous score is not enough to brand
someone generous; ten are. Unlike z-scores, a flat judge is not divided by zero: their constant 4
is compared with what other judges thought of the same projects, which yields an offset. Each
project also gets a standard error, `sigma / sqrt(n_p + lambda_p)`, from the residuals.

**bt_within**: each judge's scores are turned into the pairwise preferences they imply (A above B,
ties count half), and a Bradley-Terry model is fitted to all of them. Any monotone distortion of a
judge's scale produces the same preferences, so level and spread cancel exactly. The price is that
score gaps are thrown away.

**pairwise** (a separate judging mode, not a normalization of rubric scores): judges answer "which
of these two is better?". The server picks each pair (`pairing.py`: least compared projects first,
then the closest current strength, never a repeated or conflicted pair) and fits Bradley-Terry by
the MM algorithm with a weak prior (one virtual win and loss against an average opponent) so an
undefeated project still gets a finite score. Events can run rubric, pairwise, or both; "both" is
useful for a finalist round.

## 4. Why the offset model is the default

From [docs/NORMALIZATION-PROOF.md](docs/NORMALIZATION-PROOF.md), 400 simulated events on the
fixture's exact review graph, with integer criterion scores, judge bias, judge scale, two flat
judges and two harsh judges (Spearman correlation with the true order, 95% intervals about ±0.005):

| method | fixture-like judges | fair judges (control) |
|---|---|---|
| raw | 0.818 | **0.943** |
| zscore | 0.830 | 0.848 |
| shrunk_z | **0.875** | 0.920 |
| offset | **0.875** | 0.939 |
| bt_within | 0.840 | 0.872 |

* With realistic judge distortion the offset model and shrunken z-scores recover the true order
  best; they are statistically tied, and both clearly beat the raw mean and plain z-scores.
* When judges are fair, the offset model loses almost nothing against the raw mean (0.939 vs
  0.943), while z-scores lose a lot. A default has to be safe when it is not needed. That, plus a
  readable per judge offset in score units and a standard error per project, is why we chose it.
* The largest single improvement is not the method but more reviews per project (see the dense
  graph section of the proof), which is why the assignment planner fills coverage first and the
  integrity checks flag under reviewed projects.

To reproduce: `python tools/normalization_proof.py` (standard library only, about 2 minutes).

## 5. Worked example on the fixture

| judge | reviews | raw mean | estimated offset |
|---|---|---|---|
| `jdg_02` | 6 | 4.22 | +0.42 (generous) |
| `jdg_15` | 6 | 4.06 | +0.37 |
| `jdg_07` (flat) | 3 | 4.00 | +0.26 |
| `jdg_20` | 6 | 3.11 | -0.24 (harsh) |
| `jdg_01` | 1 | 2.00 | -0.46 (one review, shrunk hard) |

Iron Switch (`prj_34`) and Salt Ledger (`prj_11`) tie on raw mean at 4.333. Salt Ledger's four
reviewers include the most generous judge on the panel (`jdg_02`, +0.42) and another generous one
(`jdg_30`, +0.16); Iron Switch's three include a harsh one (`jdg_20`, -0.24). The offset model
therefore puts Iron Switch first, 4.229 against 4.202.

And then it tells you not to trust that too much: the gap (0.027) is far inside its standard error
(0.51), so the Results tab raises a **close call** flag on that prize boundary and suggests more
reviews or a pairwise finalist round before publishing. We would rather show an organizer that the
top two are statistically indistinguishable than hand out first prize on a coin flip dressed up as
precision.

## 6. Integrity checks (shown before publishing)

| flag | rule | fixture hits |
|---|---|---|
| flat judge | 2 or more reviews, all with the same composite | `jdg_07` |
| single review judge | exactly one review; offset shrunk toward 0 | `jdg_01`, `jdg_23` |
| outlier judge | judge mean more than 2 standard deviations from the panel of judge means | `jdg_01` |
| under reviewed / unreviewed | fewer reviews than the event's target; zero reviews cannot be ranked | 8 projects with 2 of 3 |
| duplicate | same normalised repository URL, same team and title, or same title as another team | `prj_41` duplicates `prj_07` |
| close call | a prize boundary where the score gap is within one standard error | top 4 on the fixture |

Flags do not change scores on their own. The organizer acts on them (exclude the duplicate with a
recorded reason, run the planner to top up coverage, add a pairwise round), and every action is
audited.

## 7. Assignment

`assignment.py` solves judge assignment as a min cost flow (successive shortest paths):

```
source -> project   capacity = reviews still needed
project -> judge    capacity 1; cost 0 if the judge lists the project's track, else 3;
                    no edge at all if the judge is conflicted or already has the project
judge -> sink       unit edges costing (2k - 1) for the judge's k-th project overall,
                    so total load cost is load^2 (convex: work is spread evenly)
```

The result is optimal for that objective, respects conflicts as hard constraints, reports any
project it could not cover (`unmet`), and is deterministic for a given seed, so rerunning it gives
the same plan and only tops up what is missing. A dry run previews the plan. Organizers can also
assign manually.

## 8. Isolation: who can see what, when

| data | judge (own) | other judges | participants | organizer | public |
|---|---|---|---|---|---|
| a judge's scores and comments | yes | **no (403)** | no | yes | no |
| live leaderboard | no | no | no | yes | no |
| published results | yes | yes | yes | yes | yes |
| community vote counts | no | no | no | only after voting closes | only after voting closes |

Every row is enforced in `authz.py` on the server; templates only reflect it. A denied attempt is
written to the audit log as `access.denied`, so an organizer can see who went looking.

## 9. Ranking and ties

Competition ranking (1, 2, 2, 4) on the score rounded to 4 decimals. We do not invent a tie break
the organizer did not choose. Prizes go down the ranking (overall prizes first, then track prizes
to the best remaining project in that track; one prize per project), and a tie at a prize boundary
is reported on the prize row.

## 10. Publishing and verification

Publishing computes the leaderboard with the chosen method and writes a canonical JSON snapshot
(sorted keys, no whitespace) with its SHA-256, which is shown on the public results page. Public
results are served from the snapshot, so nothing that happens later can change them. Scores are
frozen (409 on any further write). Each judge and participant receives an Ed25519 signed record
(role, event, reviews completed or project, rank and prize), verifiable offline:

```
python tools/verify_record.py http://localhost:8080/api/v1/records/<id> --key <public key>
```

The audit log is hash chained (`hash = sha256(prev_hash + canonical row)`); the Audit tab verifies
the chain and names the first broken row if anyone edits a hashed column directly in the database.
[DATA-MODEL.md](DATA-MODEL.md) lists what the hash covers.
