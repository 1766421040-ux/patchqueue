"""Exploratory checks added *after* opening the primary results.

They cannot overwrite frozen artifacts. No external labels enter the new coefficient.
The 128 alternative candidate samples reuse the same held-out repositories and weights.
"""
from __future__ import annotations

from collections import Counter, defaultdict
import csv
from dataclasses import replace
from hashlib import sha256
import json
from math import fsum, sqrt
from statistics import mean

from patchqueue.policy import Queue, Rule
from patchqueue.ranker import Model
from .build import REPORTS, pretty, verify_lock
from .data import DATA, cohort, evaluation, observed, swe_records
from .replay import play, summarize
from .verify import require, replay

CHALLENGE = REPORTS/"challenge.json"
METHODS = ("shared", "round-ranked", "frontier", "static", "discount", "calibrated")
MODES = ("completed", "charge_verifier", "all")
VERIFIER_STATUSES = ("exception:VerifierTimeoutError", "exception:RewardFileNotFoundError")


def frontier_scores(group, model):
    """Use a common first and second attempt policy, never a selected subset of retries."""
    pools = group.scored(model)
    scores = {o.item.candidate: o.score for pool in pools for o in pool}
    first, second = {}, []
    for e in play(Rule(model, "frontier"), pools, group.answers, 2*len(pools)):
        p = scores[e.candidate]
        if e.attempt == 1:
            first[e.issue] = (p, int(e.passed))
        elif e.attempt == 2:
            m = first[e.issue][0]
            revised = p*(1-model.common)/(1-model.common+model.common*m)
            second.append((p, int(e.passed), revised))
    return list(first.values()), second


def multiplier(rows):
    # d minimizes sum (y - d*p)^2 for 0 <= d <= 1; this sample has an interior solution.
    if not rows:
        raise ValueError("No second attempts available")
    return min(1., max(0., fsum(p*y for p, y, _ in rows)/fsum(p*p for p, _, _ in rows)))


def random_once(pools, labels, threshold):
    """Poisson binomial recursion, conditional on this pool and independent uniform choices."""
    dist = [1.]
    prob = []
    for group in pools:
        p = sum(int(labels[o.item.candidate]) for o in group)/len(group)
        prob.append(p)
        dist = [(1-p)*a+p*b for a, b in zip([*dist, 0.], [0., *dist])]
    require(abs(fsum(dist)-1) < 1e-10, "probability conservation")
    return {"expected": round(fsum(prob), 6), "sd": round(sqrt(fsum(p*(1-p) for p in prob)), 6),
            "at_least": threshold, "probability": round(fsum(dist[threshold:]), 6)}


def rule(model, d, method, seed=0):
    if method == "calibrated":
        return Rule(replace(model, discount=d), "discount", seed)
    return Rule(model, method, seed)


def additional_report(group, model, d, reference):
    pools = group.scored(model)
    n = len(pools)
    challenger = rule(model, d, "calibrated")
    trace = play(challenger, pools, group.answers, 2*n)
    replay(pools, challenger.model, group.answers, "discount", 0, 2*n, [list(e) for e in trace])
    counts = {r: summarize(trace, n, int(float(r)*n)).counts for r in ("0.5","1","1.5","2")}
    orders = [sum(e.passed for e in play(rule(model, d, "calibrated", seed), pools, group.answers, n))
              for seed in range(32)]
    first, second = frontier_scores(group, model)
    require(sum(y for p,y in first) == reference["counts"]["1"]["round-ranked"]["solved"],
            "shared comparison histories")
    require(len(second) == reference["after_first_failure"]["n"], "second attempts")
    bs = lambda predict: round(mean((predict(p,r)-y)**2 for p,y,r in second), 7)
    stats = {
        "first": {"n": n, "observed": round(mean(y for p,y in first), 7),
                  "predicted": round(mean(p for p,y in first), 7)},
        "second": {"n": len(second), "observed": round(mean(y for p,y,r in second), 7),
                   "brier_static": bs(lambda p,r:p), "brier_shared": bs(lambda p,r:r),
                   "brier_calibrated": bs(lambda p,r:d*p)},
        "calibrated": {"counts": counts, "orders": orders,
                       "mean": round(mean(orders), 5), "min": min(orders), "max": max(orders)},
        "random_once": random_once(pools, group.answers, reference["counts"]["1"]["shared"]["solved"]),
    }
    return stats


def charged(rule, groups, answers, budget):
    """An unobserved reward incurs a charge and does not update the viable mass."""
    queue = Queue(rule, groups, budget)
    passed = errors = 0
    while (choice := queue.next()) is not None:
        cid = choice.option.item.candidate
        y = answers[cid]
        result = "error" if y is None else ("pass" if y else "fail")
        queue.feedback(cid, result)
        passed += int(result == "pass")
        errors += int(result == "error")
    return {"spent": queue.issued, "solved": passed, "errors": errors}


def stress(stage, model, d, reference):
    with (DATA/(stage+".csv")).open(encoding="utf-8", newline="") as source:
        rows = list(csv.DictReader(source))
    completed = {r["instance_id"] for r in rows if r["status"] == "completed"}
    stats = {"issues_without_completed_record": len({r["instance_id"] for r in rows}-completed)}
    counts = defaultdict(Counter)
    for r in rows:
        reward = r["reward"]
        require(reward in ("", "1.0", "0.0"), "unexpected reward")
        if reward:
            require((r["target"] == "True") == (reward == "1.0"), "reward and target differ")
        counts[r["status"]][reward or "missing"] += 1
    stats["rows_by_status_and_reward"] = {k: dict(v) for k,v in counts.items()}
    for mode in MODES:
        by_issue = defaultdict(list)
        answers = {}
        for r in rows:
            if (r["status"] != "completed" and mode != "all" and
                    (mode != "charge_verifier" or r["status"] not in VERIFIER_STATUSES)):
                continue
            candidate = observed(r, stage)
            by_issue[candidate.issue].append(candidate)
            require(candidate.candidate not in answers, "duplicate error row")
            answers[candidate.candidate] = None if r["reward"] == "" else r["reward"] == "1.0"
        groups = tuple(model.score(block) for block in by_issue.values())
        budgets = sorted({len(completed),len(groups),2*len(groups)})
        values = {str(b): {p: charged(rule(model,d,p), groups, answers, b) for p in METHODS}
                  for b in budgets}
        stats[mode] = {
            "problems": len(groups), "candidates": len(answers),
            "unavailable_reward": sum(y is None for y in answers.values()), "counts": values,
        }
        if mode == "completed":
            for p in METHODS[:-1]:
                for ratio in (1,2):
                    old = reference["counts"][str(ratio)][p]
                    actual = values[str(len(completed)*ratio)][p]
                    require(old["solved"] == actual["solved"] and old["spent"] == actual["spent"]
                            and actual["errors"] == 0, "completed replay disagreement")
    return stats


def sample_again(held, model, d, repeats=128):
    by_issue = defaultdict(list)
    answers = {}
    for record in held:
        by_issue[record.item.issue].append(record.item)
        answers[record.item.candidate] = record.passed
    source = [pool for pool in by_issue.values() if len(pool) >= 3]
    trials = []
    for seed in range(repeats):
        def order(candidate):
            return sha256(f"independent-draw/{seed}/{candidate.candidate}".encode()).hexdigest()
        groups = tuple(model.score(sorted(pool, key=order)[:3]) for pool in source)
        trials.append([charged(rule(model, d, p), groups, answers, len(groups))["solved"]
                       for p in METHODS])
    output = {"repeats": repeats, "problems": len(source), "methods": list(METHODS), "values": trials}
    output["mean"] = {method: round(mean(row[i] for row in trials), 6)
                      for i,method in enumerate(METHODS)}
    output["shared_minus_other"] = {}
    for i, method in enumerate(METHODS[1:], 1):
        diff = [row[0]-row[i] for row in trials]
        output["shared_minus_other"][method] = {
            "mean": round(mean(diff), 6), "negative": sum(x<0 for x in diff),
            "zero": sum(x==0 for x in diff), "positive": sum(x>0 for x in diff),
        }
    return output


def compute():
    verify_lock()
    model = Model.load()
    rows, _, _ = swe_records({"calibration","holdout"})
    cal = cohort("calibration", rows["calibration"], 3)
    _, second = frontier_scores(cal, model)
    d = multiplier(second)
    result = {"exploratory": True, "calibration_pairs": len(second),
              "multiplier": round(d, 12), "tables": {}, "external": {}}
    reference = json.loads((REPORTS/"summary.json").read_text(encoding="utf-8"))["tables"]
    for group in evaluation()[0]:
        result["tables"][group.name] = additional_report(group, model, d, reference[group.name])
    for stage in ("stage1", "stage2"):
        result["external"][stage] = stress(stage, model, d, reference[stage])
    result["resampled_candidates"] = sample_again(rows["holdout"], model, d)
    verify_lock()
    return result


def write(path):
    if path.exists():
        raise ValueError("Choose a new output path for the exploratory checks")
    result = compute()
    with path.open("x", encoding="utf-8", newline="\n") as stream:
        stream.write(pretty(result))
    return result
