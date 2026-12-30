"""Locked comparison, matched budgets, paired cluster resampling, external stress tests."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import replace
import math
import random
from statistics import mean
from typing import Optional

from patchqueue.policy import POLICIES, Rule
from patchqueue.ranker import Model, Option
from .data import Cohort
from .replay import delta, oracle, play, summarize

TIES = 32
RESAMPLES = 500
BOOT_SEED = 737111
METHOD = "shared"
BASELINES = ("round-ranked", "frontier", "static", "discount")
COMPARISONS = (("round-ranked", "round-random"), ("static", "round-ranked"),
               ("shared", "round-ranked"), ("shared", "static"), ("shared", "discount"),
               ("shared", "frontier"))


def budgets(n):
    return {"0.5": n//2, "1": n, "1.5": 3*n//2, "2": 2*n}


def percentiles(values: list[float]):
    s = sorted(values)

    def p(a):
        x = (len(s) - 1) * a
        i = math.floor(x)
        return round(s[i] + (x-i)*(s[min(i+1, len(s)-1)]-s[i]), 6)

    return [p(.025), p(.5), p(.975)]


def by_repository(data, groups):
    projects = defaultdict(list)
    repositories = data.groups
    for pool in groups:
        projects[repositories[pool[0].item.issue]].append(pool)
    return projects


def solved_at_n(pools, model, labels):
    n = len(pools)
    return {p: sum(e.passed for e in play(Rule(model, p), pools, labels, n))
            for p in (METHOD, *BASELINES)}


def cluster_draw(projects, labels, rng):
    """Clone whole repository clusters. A sampled copy gets new opaque tie keys."""
    keys = sorted(projects)
    groups, answers = [], {}
    for copy in range(len(keys)):
        key = rng.choice(keys)
        prefix = f"b{copy}."
        for pool in projects[key]:
            block = []
            for old in pool:
                item = old.item
                new = replace(item, issue=prefix+item.issue, candidate=prefix+item.candidate)
                block.append(Option(new, old.score))
                answers[new.candidate] = labels[item.candidate]
            groups.append(tuple(block))
    return tuple(groups), answers


def cluster_intervals(data, groups, model, repeats=RESAMPLES):
    projects = by_repository(data, groups)
    rng = random.Random(BOOT_SEED)
    diffs = {p: [] for p in BASELINES}
    draws = []
    for _ in range(repeats):
        sub, refs = cluster_draw(projects, data.answers, rng)
        scores = solved_at_n(sub, model, refs)
        for p in BASELINES:
            diffs[p].append((scores[METHOD]-scores[p])*100/len(sub))
        draws.append([len(sub), *scores.values()])
    return {
        "repeats": repeats, "seed": BOOT_SEED, "paired_unit": "repository",
        "columns": ["problems", METHOD, *BASELINES], "draws": draws,
        "shared_minus_baseline_pp_025_500_975": {p: percentiles(d) for p, d in diffs.items()},
    }


def leave_one_out(data, groups, model):
    clusters = by_repository(data, groups)
    omission = {}
    for repo in sorted(clusters):
        rest = tuple(pool for r, block in clusters.items() if r != repo for pool in block)
        if rest:
            omission[repo] = {"problems": len(rest), **solved_at_n(rest, model, data.answers)}
    return omission


def conditional_scores(events, lookup, first, model):
    """A diagnostic on common histories: companion score after ONE failed top candidate."""
    observed = []
    for event in events:
        if event.attempt != 2:
            continue
        m = first[event.issue]
        q = lookup[event.candidate].score
        # q'=q*(1-lambda)/(1-lambda+lambda*m), assuming the first choice was highest.
        revised = q*(1-model.common)/(1-model.common+model.common*m)
        observed.append((int(event.passed), q, revised))
    if not observed:
        return None
    return {
        "n": len(observed), "passes": sum(row[0] for row in observed),
        "observed": round(mean(row[0] for row in observed), 6),
        **{name: {
            "mean": round(mean(row[i] for row in observed), 6),
            "brier": round(mean((row[i]-row[0])**2 for row in observed), 6),
        } for i, name in ((1, "static"), (2, "shared"))},
    }


def compare(data: Cohort, model: Model, *, tie_seeds=TIES, resamples=RESAMPLES):
    groups = data.scored(model)
    n = len(groups)
    limits = budgets(n)
    all_events = {p: play(Rule(model, p), groups, data.answers, 2*n) for p in POLICIES}
    summaries = {b: {p: summarize(events, n, lim) for p, events in all_events.items()}
                 for b, lim in limits.items()}
    shots = summaries["1"]
    ties = {}
    for p in POLICIES:
        series = [shots[p].counts["solved"]]
        for seed in range(1, tie_seeds):
            series.append(sum(e.passed for e in play(Rule(model, p, seed), groups, data.answers, n)))
        ties[p] = {"values": series, "mean": round(mean(series), 5), "min": min(series), "max": max(series)}
    lookup = {o.item.candidate: o for group in groups for o in group}
    first = {group[0].item.issue: max(o.score for o in group) for group in groups}
    counts = {b: {p: s.counts for p, s in point.items()} for b, point in summaries.items()}
    paired = {f"{p}_vs_{q}": delta(shots[p], shots[q]) for p, q in COMPARISONS}
    report = {
        **data.summary(), "counts": counts, "paired": paired, "tie_sensitivity": ties,
        "after_first_failure": conditional_scores(all_events["frontier"], lookup, first, model),
    }
    if data.name == "holdout" and resamples:
        report["cluster_bootstrap"] = cluster_intervals(data, groups, model, resamples)
    if data.name in ("stage1", "stage2"):
        report["leave_one_repository_out"] = leave_one_out(data, groups, model)
    # Retrospective, oracle computations take place after all policies have finished.
    report["solvable"] = oracle(groups, data.answers)
    report["upper_bound"] = {b: min(lim, report["solvable"]) for b, lim in limits.items()}
    trace = {
        "names": data.names,
        "candidates": {cid: {**o.item.dump(), "score": o.score} for cid, o in lookup.items()},
        "policies": all_events,
    }
    return report, trace
