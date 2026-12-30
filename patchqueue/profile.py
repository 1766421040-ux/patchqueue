"""Descriptive shift diagnostics. These statistics do not change any decision."""
from __future__ import annotations

import math
from pathlib import Path
from statistics import median
from typing import Iterable, Optional

from .schema import Evidence, parse

REFERENCE = Path(__file__).with_name("reference.json")


def profile(evidence: Iterable[Evidence], threshold: Optional[int] = None):
    rows = list(evidence)
    if not rows:
        raise ValueError("No evidence")
    steps = sorted(r.steps for r in rows)
    n = len(steps)
    train_cut = steps[math.ceil(.95*n)-1] if threshold is None else threshold

    def rate(predicate):
        return round(sum(predicate(x) for x in rows)/n, 6)

    return {
        "rows": n,
        "median_steps": median(steps),
        "p95_steps": steps[math.ceil(.95*n)-1],
        "above_fit_p95": rate(lambda r: r.steps > train_cut),
        "ran_tests": rate(lambda r: r.tests_after > 0),
        "explicit_pass": rate(lambda r: r.last_outcome == "pass"),
        "no_run": rate(lambda r: r.runs_after == 0),
        "multi_file": rate(lambda r: r.product_files >= 2),
    }


def contrast(evidence: Iterable[Evidence], reference=REFERENCE):
    fit = parse(reference.read_text(encoding="utf-8"))
    return {
        "reference": fit, "current": profile(evidence, fit["p95_steps"]),
        "note": "参考为随包模型的拟合样本。只比较生成记录，不使用验收标签。分布差异不能直接推出准确率。",
    }
