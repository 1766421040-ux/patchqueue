"""Independent schedule and metric reconstruction for the recorded completed-only queues.

The checker reuses data parsing and the scorer, not the scheduler, replay or metric code.
For an issue which is still active at its jth check, all previous j-1 trials failed.
We can therefore enumerate ALL hypothetical checks up front, sort once and skip retired
issues. This is deliberately different from the incremental priority queue.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import replace
import random
from hashlib import sha256
import json
import math
from pathlib import Path
from statistics import mean

from patchqueue.profile import REFERENCE, profile
from patchqueue.ranker import Model
from patchqueue.schema import canonical
from .build import LOCK, REPORTS, compact_csv, read_trace, verify_lock
from .data import ROOT, digest, evaluation, training

METHODS = ("random", "round-random", "round-ranked", "frontier", "static", "discount", "shared")
RATIOS = ("0.5", "1", "1.5", "2")
COMPARED = ("shared", "round-ranked", "frontier", "static", "discount")
PAIRS = {"round-ranked_vs_round-random", "static_vs_round-ranked", "shared_vs_round-ranked",
         "shared_vs_static", "shared_vs_discount", "shared_vs_frontier"}


def require(condition, check):
    if not condition:
        raise ValueError("Verification failed: " + check)


def tie(seed, kind, identifier):
    value = sha256(f"pq-v1|{seed}|{kind}|{identifier}".encode()).hexdigest()
    return int(value[:16], 16)//2


def plan(pools, model, policy, seed=0):
    """No labels. Emit the hypothetical schedule if every check were to fail."""
    events = []
    for group in pools:
        iid = group[0].item.issue
        issue_order = tie(seed, "issue", iid)
        rank = []
        for option in group:
            cid = option.item.candidate
            sort_score = 0 if policy in {"random", "round-random"} else -option.score
            rank.append((sort_score, tie(seed, "candidate", cid), cid, option.score))
        viable = 1-model.common*(1-max(row[3] for row in rank))
        misses = 1.
        for index, (_, toss, cid, score) in enumerate(sorted(rank)):
            probability = None
            if policy == "shared":
                probability = score*misses/(1-viable+viable*misses)
            if policy == "discount":
                probability = score*model.discount**index
            if policy in {"static", "frontier"}:
                probability = score
            phase = index if policy in {"round-ranked", "round-random", "frontier"} else 0
            draw = toss if policy == "random" else issue_order
            order = (phase, -(probability or 0), draw, iid, index)
            events.append((order, iid, cid, index+1, probability))
            misses *= 1-score/viable
    return sorted(events)


def replay(pools, model, answers, policy, seed, budget, recorded=None):
    schedule = plan(pools, model, policy, seed)
    solved, count = set(), 0
    for _, iid, cid, attempt, priority in schedule:
        if iid in solved:
            continue
        if count == budget:
            break
        if recorded is not None:
            require(count < len(recorded), "truncated event file")
            row = recorded[count]
            require(row[:3] == [iid, cid, attempt], f"{policy}, action {count+1}")
            require((row[3] is None if priority is None else
                     row[3] is not None and abs(priority-row[3]) <= 5.01e-11),
                    f"{policy}, priority {count+1}")
        # This result is looked up only after reconstructing the chosen ID.
        passed = answers[cid]
        if recorded is not None:
            require(row[4] is passed and len(row) == 5, f"{policy}, feedback {count+1}")
        if passed:
            solved.add(iid)
        count += 1
    if recorded is not None:
        require(count == len(recorded), "extra recorded events")
    return len(solved)


def snapshot(events, n, budget):
    rows = events[:budget]
    tried = sum(attempt == 1 for _, _, attempt, _, _ in rows)
    later = sum(bool(ok) and attempt > 1 for _, _, attempt, _, ok in rows)
    solved = {iid for iid, *_, ok in rows if ok}
    return solved, {
        "budget": budget, "spent": len(rows), "solved": len(solved),
        "first_pass": len(solved)-later, "later_pass": later,
        "extra_checks": len(rows)-tried, "untouched": n-tried,
    }


def quantile(values, fraction):
    points = sorted(values)
    x = fraction*(len(points)-1)
    u = x-int(x)
    return round(points[int(x)]*(1-u)+points[math.ceil(x)]*u, 6)


def by_repo(group, pools):
    repos = group.groups
    result = defaultdict(list)
    for pool in pools:
        result[repos[pool[0].item.issue]].append(pool)
    return result


def check_diagnostics(table, trace, model):
    rows, priors = [], {}
    for iid,cid,attempt,_,ok in trace["policies"]["frontier"]:
        p = trace["candidates"][cid]["score"]
        if attempt == 1:
            priors[iid] = p
        elif attempt == 2:
            top = priors[iid]
            v = 1-model.common*(1-top)
            revised = p*(1-top/v)/(1-top)
            rows.append((int(ok), p, revised))
    expect = {"n": len(rows), "passes": sum(x[0] for x in rows),
              "observed": round(mean(x[0] for x in rows), 6)}
    for k,method in enumerate(("static", "shared"), 1):
        expect[method] = {"brier": round(mean((x[k]-x[0])**2 for x in rows), 6),
                          "mean": round(mean(x[k] for x in rows), 6)}
    require(table["after_first_failure"] == expect, "common-history diagnostics")


def check_omissions(table, group, pools, model):
    repos = by_repo(group, pools)
    result = {}
    for removed in repos:
        kept = [pool for repo in repos if repo != removed for pool in repos[repo]]
        result[removed] = {"problems": len(kept), **{
            p: replay(kept, model, group.answers, p, 0, len(kept)) for p in COMPARED}}
    require(table["leave_one_repository_out"] == result, "repository omissions")


def check_bootstrap(block, group, pools, model, all_orders):
    rows = block["draws"]
    require(block["columns"] == ["problems", *COMPARED] and block["seed"] == 737111
            and block["paired_unit"] == "repository", "bootstrap protocol")
    rng, repos = random.Random(737111), by_repo(group, pools)
    keys = sorted(repos)
    for row in rows:
        sample = [rng.choice(keys) for key in keys]
        n = sum(len(repos[k]) for k in sample)
        require(n == row[0], "bootstrap cluster size and order")
        if all_orders:
            kept, answers = [], {}
            for j,key in enumerate(sample):
                prefix = f"b{j}."
                for pool in repos[key]:
                    kept.append(tuple(replace(o, item=replace(o.item,
                              issue=prefix+o.item.issue, candidate=prefix+o.item.candidate))
                              for o in pool))
                    for o in pool:
                        answers[prefix+o.item.candidate] = group.answers[o.item.candidate]
            scores = [replay(kept, model, answers, p, 0, n) for p in COMPARED]
            require(scores == row[1:], "independent cluster replay")
    require(block["repeats"] == len(rows) == 500, "bootstrap size")
    for pos, baseline in enumerate(block["columns"][2:], 2):
        gaps = [(row[1]-row[pos])*100/row[0] for row in rows]
        expected = [quantile(gaps, q) for q in (.025, .5, .975)]
        require(expected == block["shared_minus_baseline_pp_025_500_975"][baseline],
                "bootstrap quantiles " + baseline)


def check_report(cohort, table, trace, model, all_orders):
    pools = cohort.scored(model)
    summary = cohort.summary()
    require(all(summary[k] == table[k] for k in summary), "cohort counts")
    require(cohort.names == trace["names"], "issue map")
    candidates = {o.item.candidate: {**o.item.dump(), "score": o.score} for g in pools for o in g}
    require(candidates == trace["candidates"], "evidence, identifiers and scores")
    require(set(trace["policies"]) == set(METHODS), "strategy names")
    require(set(table["counts"]) == set(RATIOS), "budget grid")
    n = len(pools)
    total = 0
    passed = {}
    for p in METHODS:
        rows = trace["policies"][p]
        replay(pools, model, cohort.answers, p, 0, 2*n, rows)
        total += len(rows)
        for ratio in RATIOS:
            solved, stats = snapshot(rows, n, int(n*float(ratio)))
            require(stats == table["counts"][ratio][p], "snapshot " + p)
            if ratio == "1":
                passed[p] = solved
        sensitive = table["tie_sensitivity"][p]
        values = sensitive["values"]
        require(len(values) == 32 and values[0] == len(passed[p]), "order count")
        if all_orders:
            for seed in range(1, 32):
                value = replay(pools, model, cohort.answers, p, seed, n)
                require(value == values[seed], f"order {seed} of {p}")
        require(sensitive["mean"] == round(mean(values), 5)
                and sensitive["min"] == min(values) and sensitive["max"] == max(values),
                "order statistics")
    possible = len({candidates[c]["issue"] for c, ok in cohort.answers.items() if ok})
    require(table["solvable"] == possible, "possible coverage")
    for ratio in RATIOS:
        require(table["upper_bound"][ratio] == min(possible, int(n*float(ratio))), "upper bound")
    require(set(table["paired"]) == PAIRS, "paired comparisons")
    check_diagnostics(table, trace, model)
    for comparison, pair in table["paired"].items():
        a, b = (passed[p] for p in comparison.split("_vs_"))
        require(pair == {"gained": sorted(a-b), "lost": sorted(b-a), "net": len(a)-len(b)},
                "paired counts " + comparison)
    if cohort.name == "holdout":
        check_bootstrap(table["cluster_bootstrap"], cohort, pools, model, all_orders)
    if cohort.name in ("stage1", "stage2"):
        check_omissions(table, cohort, pools, model)
    return total


def verify(folder=REPORTS, *, all_orders=False):
    verify_lock()
    for line in (ROOT/"benchmarks/measurements.sha256").read_text(encoding="utf-8").splitlines():
        checksum, name = line.split()
        target = folder/name
        if name in {"challenge.json", "aliases.json"} and folder != REPORTS and not target.exists():
            continue  # A separately supplied directory may contain primary-only output.
        require(digest(target) == checksum, "measured file " + name)
    model = Model.load()
    report = json.loads((folder/"summary.json").read_text(encoding="utf-8"))
    trace = read_trace(folder/"traces.json.gz")
    require(report["lock_sha256"] == digest(LOCK), "lock")
    require(report["trace_content_sha256"] == sha256(canonical(trace).encode()).hexdigest(),
            "trace checksum")
    require(compact_csv(report["tables"]).encode() == (folder/"summary.csv").read_bytes(), "CSV")
    fit, cal = training()
    calibration = json.loads((REPORTS/"calibration.json").read_text(encoding="utf-8"))
    require(calibration["fit"] == fit.summary() and calibration["calibration"] == cal.summary(),
            "development sizes")
    fit_profile = profile(c.evidence for g in fit.items for c in g)
    require(json.loads(REFERENCE.read_text(encoding="utf-8")) == fit_profile, "fit profile")
    cohorts, manifest = evaluation()
    require(manifest == report["source_summary"], "source counts")
    require({c.name for c in cohorts} == set(report["tables"]) == set(trace), "cohort names")
    pools = (fit, cal, cohorts[0], cohorts[1])
    for idx, a in enumerate(pools):
        for b in pools[:idx]:
            require(not (set(a.groups.values()) & set(b.groups.values())), "repo overlap")
            require(not (set(a.names) & set(b.names)), "issue overlap")
            require(not (set(a.answers) & set(b.answers)), "candidate overlap")
    events = {c.name: check_report(c, report["tables"][c.name], trace[c.name], model, all_orders)
              for c in cohorts}
    return {"verified": True, "cluster_schedules_rebuilt": 500 if all_orders else 0, "cohorts": len(cohorts), "methods": len(METHODS),
            "orders_per_method": 32 if all_orders else 1, "recorded_events": sum(events.values()),
            "events_by_cohort": events, "snapshots": len(cohorts)*len(METHODS)*len(RATIOS)}
