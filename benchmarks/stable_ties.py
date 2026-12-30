"""Post hoc paired repository draws with original vs rehashed tie keys.

The reference draw uses b{position}. before hashing. The sensitivity check keeps
the original seed-zero hashes and gives each sampled copy its own retirement state.
No score, cohort, sample or weight is optimized here.
"""
from __future__ import annotations

import argparse
from collections import defaultdict
from hashlib import sha256
import json
from pathlib import Path
import random

from patchqueue.ranker import Model
from patchqueue.schema import canonical
from .aliases import ALIASES, exclusion
from .build import REPORTS, pretty, verify_lock
from .challenge import CHALLENGE, frontier_scores, multiplier
from .data import evaluation, training
from .verify import require, tie, quantile

REFERENCE = REPORTS/"stable_ties.json"
METHODS = ("shared", "round-ranked", "static", "discount", "calibrated")
BOOT_SEED = 737111
REPEATS = 500


def prepare(pools, model, d):
    """Every hypothetical failure path has known priorities before any label is read."""
    ready = {}
    for pool in pools:
        iid = pool[0].item.issue
        base = sorted((-o.score, tie(0,"candidate",o.item.candidate), o.item.candidate)
                      for o in pool)
        prior = 1-model.common*(1+base[0][0])
        miss = 1.
        priorities = []
        for rank, (negative, _, _) in enumerate(base):
            # For a fixed rank, any tie order has the same score and the same posterior.
            shared = negative*miss/(1-prior+prior*miss)
            priorities.append((shared, rank, negative, negative*model.discount**rank,
                               negative*d**rank))
            miss *= 1+negative/prior
        ready[iid] = (tie(0,"issue",iid), base, priorities)
    return ready


def selected(schedule, labels, budget):
    solved, charged = set(), 0
    # Positions distinguish independent copies, never a pseudo-random tie hash.
    for _, _, iid, position, _, cid in sorted(schedule):
        if charged == budget:
            break
        copy = (iid, position)
        if copy in solved:
            continue
        charged += 1
        if labels[cid]:
            solved.add(copy)
    require(charged == budget, "paired budget")
    return len(solved)


def score_sample(lookup, by_repository, sample, labels):
    """Two paired queues on the same draw. Each position receives its own issue copy."""
    stable, original = [[] for _ in METHODS], [[] for _ in METHODS]
    changed_first = []
    n = 0
    for position, repo in enumerate(sample):
        prefix = f"b{position}."
        for iid in by_repository[repo]:
            n += 1
            raw_tie, base, priorities = lookup[iid]
            new_tie = tie(0,"issue",prefix+iid)
            scrambled = sorted((score, tie(0,"candidate",prefix+cid), cid)
                               for score, _, cid in base)
            if base[0][2] != scrambled[0][2]:
                changed_first.append((base[0][2], scrambled[0][2]))
            for rank, priority in enumerate(priorities):
                # Lower sort keys win. For round-ranked the leading key is attempt rank.
                # For other methods it is minus the score. If two identical copies tie,
                # the earlier numeric position is served before the later one.
                for k, value in enumerate(priority):
                    stable[k].append((value, raw_tie, iid, position, rank, base[rank][2]))
                    original[k].append((value, new_tie, iid, position, rank, scrambled[rank][2]))
    fixed = [selected(rows, labels, n) for rows in stable]
    previous = [selected(rows, labels, n) for rows in original]
    # This retrospective diagnostic cannot change any ranking.
    different_labels = sum(labels[u] != labels[v] for u,v in changed_first)
    return n, fixed, previous, len(changed_first), different_labels


def comparisons(values):
    result = {}
    for k, name in enumerate(METHODS[1:],1):
        gaps = [(scores[0]-scores[k])*100/n for n,scores in values]
        result[name] = {
            "pp_025_500_975": [quantile(gaps,q) for q in (.025,.5,.975)],
            "negative": sum(value < 0 for value in gaps),
            "equal": sum(value == 0 for value in gaps),
            "positive": sum(value > 0 for value in gaps),
        }
    return result


def examine(group, model, d, table, challenger):
    bootstrap = table["cluster_bootstrap"]
    require(bootstrap["seed"] == BOOT_SEED and bootstrap["repeats"] == REPEATS
            and len(bootstrap["draws"]) == REPEATS, "reference draw count")
    require(bootstrap["columns"] == ["problems", "shared", "round-ranked",
            "frontier", "static", "discount"], "original strategy columns")
    by_repository = defaultdict(list)
    for iid, repo in sorted(group.groups.items()):
        by_repository[repo].append(iid)
    repos = sorted(by_repository)
    lookup = prepare(group.scored(model), model, d)
    highest = [[cid for value, _, cid in block if value == block[0][0]]
               for _, block, _ in lookup.values()]
    tied = [cids for cids in highest if len(cids) > 1]
    n, fixed, old, changed, flipped = score_sample(lookup, by_repository, repos, group.answers)
    expected = [table["counts"]["1"][p]["solved"] for p in METHODS[:-1]]
    expected.append(challenger["calibrated"]["counts"]["1"]["solved"])
    require(fixed == expected and n == table["problems"], "original keys and unit weights")
    result = {
        "repositories": len(repos), "problems": n,
        "tied_top": len(tied),
        "tied_top_with_different_labels": sum(len({group.answers[c] for c in cids})>1 for cids in tied),
        "each_repo_once_sorted": {
            "stable": fixed, "rehashed": old, "changed_top_id": changed,
            "changed_top_label": flipped,
        },
    }
    rng = random.Random(BOOT_SEED)
    digest = sha256(canonical(repos).encode())
    rows, stable, rehashed = [], [], []
    for draw, prior in enumerate(bootstrap["draws"],1):
        # Generate the same indices as choice(sorted_repositories). Fresh local RNG per cohort.
        indices = [rng.randrange(len(repos)) for _ in repos]
        digest.update(("\n"+canonical(indices)).encode())
        sample = [repos[i] for i in indices]
        n, fixed, old, changed, flipped = score_sample(lookup, by_repository, sample, group.answers)
        require(prior == [n, old[0], old[1], old[1], old[2], old[3]],
                f"rehashed reference, draw {draw}")
        rows.append([draw, n, *fixed, *old, changed, flipped])
        stable.append((n, fixed))
        rehashed.append((n, old))
    result["repository_draws_sha256"] = digest.hexdigest()
    result["shared_minus_baseline"] = {
        "stable": comparisons(stable),
        "rehashed": comparisons(rehashed),
    }
    for p in ("round-ranked", "static", "discount"):
        require(result["shared_minus_baseline"]["rehashed"][p]["pp_025_500_975"]
                == bootstrap["shared_minus_baseline_pp_025_500_975"][p],
                "reference paired percentiles "+p)
    result["draws"] = rows
    return result


def compute():
    verify_lock()
    fit, calibration = training()
    main = evaluation()[0][0]
    strict, removed = exclusion(main, fit, calibration)
    model = Model.load()
    d = multiplier(frontier_scores(calibration, model)[1])
    original = json.loads((REPORTS/"summary.json").read_text(encoding="utf-8"))["tables"]["holdout"]
    challenge = json.loads(CHALLENGE.read_text(encoding="utf-8"))
    aliases = json.loads(ALIASES.read_text(encoding="utf-8"))
    require(removed == aliases["removed"]["holdout"], "normalized name exclusions")
    require(round(d,12) == challenge["multiplier"], "calibration multiplier")
    result = {
        "exploratory": True, "repository_draw_seed": BOOT_SEED, "repeats": REPEATS,
        "tie_seed": 0, "discount": model.discount, "calibrated": round(d,12),
        "methods": list(METHODS),
        "columns": ["draw_id", "problems", *("stable_"+p for p in METHODS),
                    *("rehashed_"+p for p in METHODS), "changed_top_id", "changed_top_label"],
        "holdout": examine(main, model, d, original, challenge["tables"]["holdout"]),
        "strict": examine(strict, model, d, aliases["tables"]["holdout"],
                          aliases["challenge"]["holdout"]),
    }
    verify_lock()
    return result


def main():
    parser = argparse.ArgumentParser(description="配对复算仓库抽样中保留或重算平分顺序的差别")
    parser.add_argument("--out", type=Path, help="可选。额外保存本次结果，拒绝覆盖同名文件")
    args = parser.parse_args()
    if args.out and args.out.exists():
        parser.error("Use a fresh output path")
    result = compute()
    require(result == json.loads(REFERENCE.read_text(encoding="utf-8")), "tie sensitivity report")
    if args.out:
        with args.out.open("x", encoding="utf-8", newline="\n") as f:
            f.write(pretty(result))
    print(pretty({name: {p: s["pp_025_500_975"] for p,s in
                        result[name]["shared_minus_baseline"]["stable"].items()}
                  for name in ("holdout","strict")}), end="")


if __name__ == "__main__":
    main()
