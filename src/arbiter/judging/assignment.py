"""Judge assignment as a min cost flow problem.

Network:
    source -> project        capacity = reviews still needed, cost 0
    project -> judge         capacity 1, cost 0 if the judge lists the
                             project's track as expertise, else
                             ``mismatch_cost``. No edge at all when the judge
                             has a conflict with the team or already holds
                             this project, so those are hard constraints.
    judge -> sink            one unit edge per extra project, the k-th costing
                             ``load_cost * (2 * (existing + k) - 1)``; the sum
                             is load_cost * load^2, which is convex, so the
                             optimum spreads work evenly.

Successive shortest paths with Bellman-Ford gives a provably optimal
assignment for this objective. It is deterministic for a given seed, so an
organizer can re-run it and get the same answer, and every choice can be
explained: "judge X got project Y because X knows track T and had the
lightest load among eligible judges."
"""

from __future__ import annotations

import random
from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field


@dataclass(frozen=True)
class ProjectNeed:
    project: str
    track: str | None
    team: str
    needed: int


@dataclass(frozen=True)
class JudgeInfo:
    judge: str
    tracks: frozenset[str]
    current_load: int = 0
    max_load: int | None = None


@dataclass
class AssignmentPlan:
    pairs: list[tuple[str, str]]  # (judge, project)
    unmet: dict[str, int] = field(default_factory=dict)  # project -> reviews it could not get
    loads: dict[str, int] = field(default_factory=dict)  # judge -> total load after plan
    cost: float = 0.0

    def as_dict(self):
        return {"pairs": self.pairs, "unmet": self.unmet, "loads": self.loads, "cost": self.cost}


class _Graph:
    def __init__(self, n):
        self.n = n
        self.adj: list[list[int]] = [[] for _ in range(n)]
        self.to, self.cap, self.cost = [], [], []

    def add(self, u, v, cap, cost):
        self.adj[u].append(len(self.to))
        self.to.append(v), self.cap.append(cap), self.cost.append(cost)
        self.adj[v].append(len(self.to))
        self.to.append(u), self.cap.append(0), self.cost.append(-cost)
        return len(self.to) - 2

    def min_cost_flow(self, s, t):
        flow, total = 0, 0.0
        while True:
            dist = [float("inf")] * self.n
            in_q = [False] * self.n
            prev_edge = [-1] * self.n
            dist[s] = 0.0
            queue = [s]
            in_q[s] = True
            head = 0
            while head < len(queue):  # SPFA
                u = queue[head]
                head += 1
                in_q[u] = False
                for e in self.adj[u]:
                    if self.cap[e] > 0 and dist[u] + self.cost[e] < dist[self.to[e]] - 1e-12:
                        v = self.to[e]
                        dist[v] = dist[u] + self.cost[e]
                        prev_edge[v] = e
                        if not in_q[v]:
                            queue.append(v)
                            in_q[v] = True
            if dist[t] == float("inf"):
                return flow, total
            # bottleneck
            f, v = float("inf"), t
            while v != s:
                e = prev_edge[v]
                f = min(f, self.cap[e])
                v = self.to[e ^ 1]
            v = t
            while v != s:
                e = prev_edge[v]
                self.cap[e] -= f
                self.cap[e ^ 1] += f
                v = self.to[e ^ 1]
            flow += f
            total += f * dist[t]


def plan_assignments(
    needs: Iterable[ProjectNeed],
    judges: Iterable[JudgeInfo],
    conflicts: Mapping[str, set[str]] | None = None,  # judge -> set of team ids
    existing: set[tuple[str, str]] | None = None,  # (judge, project) already assigned
    mismatch_cost: float = 3.0,
    load_cost: float = 1.0,
    seed: int = 0,
) -> AssignmentPlan:
    needs = [n for n in needs if n.needed > 0]
    judges = list(judges)
    conflicts = conflicts or {}
    existing = existing or set()
    rng = random.Random(seed)
    rng.shuffle(judges)  # seeded, so ties between equal judges rotate fairly but reproducibly
    np_, nj = len(needs), len(judges)
    S, T = 0, 1 + np_ + nj
    g = _Graph(T + 1)
    pj_edges: dict[int, tuple[str, str]] = {}
    for i, need in enumerate(needs):
        g.add(S, 1 + i, need.needed, 0.0)
    for k, jd in enumerate(judges):
        jnode = 1 + np_ + k
        for i, need in enumerate(needs):
            if need.team in conflicts.get(jd.judge, set()):
                continue
            if (jd.judge, need.project) in existing:
                continue
            c = 0.0 if (need.track and need.track in jd.tracks) else mismatch_cost
            e = g.add(1 + i, jnode, 1, c)
            pj_edges[e] = (jd.judge, need.project)
        limit = np_ if jd.max_load is None else max(0, jd.max_load - jd.current_load)
        for extra in range(1, limit + 1):
            load = jd.current_load + extra
            g.add(jnode, T, 1, load_cost * (2 * load - 1))
    g.min_cost_flow(S, T)
    pairs = sorted(pair for e, pair in pj_edges.items() if g.cap[e] == 0)
    got = defaultdict(int)
    loads = {jd.judge: jd.current_load for jd in judges}
    for j, p in pairs:
        got[p] += 1
        loads[j] += 1
    unmet = {n.project: n.needed - got[n.project] for n in needs if got[n.project] < n.needed}
    cost = 0.0
    tracks = {jd.judge: jd.tracks for jd in judges}
    track_of = {n.project: n.track for n in needs}
    for j, p in pairs:
        cost += 0.0 if track_of[p] in tracks[j] else mismatch_cost
    return AssignmentPlan(pairs=pairs, unmet=unmet, loads=loads, cost=cost)
