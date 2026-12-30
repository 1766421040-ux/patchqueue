"""Compile a standalone HTML reader from recorded events; no client-side requests."""
from __future__ import annotations

import json
from pathlib import Path
from .build import REPORTS, read_trace
from .data import ROOT, training, evaluation
from .aliases import exclusion
from .challenge import frontier_scores, multiplier, rule
from .evaluate import compare
from .replay import play, summarize
from patchqueue.ranker import Model
from .verify import verify, replay, require
from patchqueue.profile import REFERENCE, profile
from patchqueue.schema import Evidence, canonical

TEMPLATE = ROOT/"assets/replay.html"


def compact(reports=REPORTS):
    tables = json.loads((reports/"summary.json").read_text(encoding="utf-8"))["tables"]
    traces = read_trace(reports/"traces.json.gz")
    secondary = json.loads((reports/"challenge.json").read_text(encoding="utf-8"))
    aliases = json.loads((reports/"aliases.json").read_text(encoding="utf-8"))
    sensitivity = json.loads((reports/"stable_ties.json").read_text(encoding="utf-8"))
    model = Model.load()
    fit, cal = training()
    d = multiplier(frontier_scores(cal, model)[1])
    groups = {group.name: group for group in evaluation()[0]}
    groups["strict"], exclusions = exclusion(groups["holdout"], fit, cal)
    require(exclusions == aliases["removed"]["holdout"], "displayed exclusion audit")
    tables["strict"] = aliases["tables"]["holdout"]
    secondary["tables"]["strict"] = aliases["challenge"]["holdout"]
    table, traces["strict"] = compare(groups["strict"], model, tie_seeds=1, resamples=0)
    require(table["counts"] == tables["strict"]["counts"], "alias replay")
    reference = json.loads(REFERENCE.read_text(encoding="utf-8"))
    result = {}
    for name, trace in traces.items():
        summary = tables[name]
        supplement = secondary["tables"][name]
        group = groups[name]
        pools = group.scored(model)
        n = len(pools)
        challenger = rule(model, d, "calibrated")
        actions = play(challenger, pools, group.answers, 2*n)
        replay(pools, challenger.model, group.answers, "discount", 0, 2*n,
               [list(e) for e in actions])
        for ratio, snap in supplement["calibrated"]["counts"].items():
            require(summarize(actions, n, int(float(ratio)*n)).counts == snap,
                    "displayed post-hoc comparison")
        trace["policies"]["calibrated"] = actions
        summary["tie_sensitivity"]["calibrated"] = supplement["calibrated"]
        iid = {key: i for i, key in enumerate(sorted(trace["names"]))}
        cid = {key: i for i, key in enumerate(sorted(trace["candidates"]))}
        if len({key[:10] for key in cid}) != len(cid):
            raise ValueError("Truncated display key collision")
        candidates, rows = [], []
        for key, info in sorted(trace["candidates"].items()):
            e = Evidence.read(info["evidence"])
            candidates.append([iid[info["issue"]], key[:10], info["score"], e.steps,
                               e.product_files, int(e.touched_tests), e.last_edit, e.runs_after,
                               e.tests_after, e.last_outcome, int(e.claims_success)])
            rows.append(e)
        events = {
            p: [[cid[c], nth, priority, int(passed)] for _, c, nth, priority, passed in sequence]
            for p, sequence in trace["policies"].items()
        }
        ties = None
        if name in ("holdout", "strict"):
            ties = sensitivity[name]["shared_minus_baseline"]
            require(ties["rehashed"]["round-ranked"]["pp_025_500_975"]
                    == summary["cluster_bootstrap"]["shared_minus_baseline_pp_025_500_975"]["round-ranked"],
                    "reference percentile display")
        result[name] = {
            "names": [trace["names"][k] for k in iid], "c": candidates, "events": events,
            "possible": summary["solvable"], "repositories": summary["repositories"],
            "orders": {p: [entry[k] for k in ("mean", "min", "max")]
                       for p, entry in summary["tie_sensitivity"].items()},
            "diag": summary["after_first_failure"], "tieComparison": ties,
            "shift": profile(rows, reference["p95_steps"]),
            "uniform": supplement["random_once"], "first": supplement["first"],
            "interval": summary.get("cluster_bootstrap", {}).get(
                "shared_minus_baseline_pp_025_500_975", {}).get("round-ranked"),
        }
    return {"sets": result, "fit": reference}


def html(reports=REPORTS):
    verify(reports)
    data = canonical(compact(reports)).replace("<", "\\u003c").replace("&", "\\u0026")
    template = TEMPLATE.read_text(encoding="utf-8")
    if template.count("__PATCHQUEUE_DATA__") != 1:
        raise ValueError("Missing HTML data slot")
    return template.replace("__PATCHQUEUE_DATA__", data)


def write(path: Path):
    content = html()
    with path.open("x", encoding="utf-8", newline="\n") as fp:
        fp.write(content)
