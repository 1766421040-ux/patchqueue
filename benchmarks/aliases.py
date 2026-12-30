"""Secondary exclusion test for repositories that may have changed owners.

Leave fitted weights and calibration unchanged. Remove every held-out repository whose
normalized project *name alone* is present in either development cohort. No labels are
examined by this exclusion. The original signed-off partition is always reported first.
"""
from __future__ import annotations

from collections import Counter, defaultdict
import re
from patchqueue.ranker import Model
from .build import REPORTS, pretty, verify_lock
from .challenge import additional_report, frontier_scores, multiplier
from .data import Cohort, evaluation, training
from .evaluate import compare
from .verify import require

ALIASES = REPORTS/"aliases.json"


def slug(repository):
    return re.sub("[^a-z0-9]", "", repository.split("__", 1)[1].casefold())


def exclusion(group, fit, calibration):
    development = defaultdict(set)
    for source in (fit, calibration):
        for repo in source.groups.values():
            development[slug(repo)].add(repo)
    groups = group.groups
    keep = {k for k, repo in groups.items() if slug(repo) not in development}
    removed = Counter(repo for k,repo in groups.items() if k not in keep)
    reason = {repo: {"removed_issues": count, "possible_match": sorted(development[slug(repo)])}
              for repo,count in removed.items()}
    items = tuple(block for block in group.items if block[0].issue in keep)
    selected = Cohort(group.name, items, {k:group.names[k] for k in keep},
                      {c.candidate:group.answers[c.candidate] for block in items for c in block})
    require(all(slug(repo) not in development for repo in selected.groups.values()),
            "normalized-project overlap")
    return selected, reason


def compute():
    verify_lock()
    fit, calibration = training()
    require(not ({slug(r) for r in fit.groups.values()} & {slug(r) for r in calibration.groups.values()}),
            "normalized name in both fit and calibration")
    model = Model.load()
    d = multiplier(frontier_scores(calibration, model)[1])
    result = {"exploratory": True, "overlap_fit_vs_calibration": [],
              "removed": {}, "retained": {}, "tables": {}, "challenge": {}}
    for group in evaluation()[0]:
        filtered, removed = exclusion(group, fit, calibration)
        result["removed"][group.name] = removed
        result["retained"][group.name] = filtered.summary()
        if not removed:
            continue
        # Keep the original 'holdout' name so compare reruns all 500 repository draws.
        report, _ = compare(filtered, model)
        result["tables"][group.name] = report
        result["challenge"][group.name] = additional_report(filtered, model, d, report)
    verify_lock()
    return result


def write(path):
    if path.exists():
        raise ValueError("Choose a fresh file for the alternate exclusions")
    result = compute()
    with path.open("x", encoding="utf-8", newline="\n") as fp:
        fp.write(pretty(result))
    return result
