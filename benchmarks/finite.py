"""Exact toy calculations under a specified model, separate from measured results."""
from __future__ import annotations

from functools import lru_cache
from fractions import Fraction as F
from itertools import combinations_with_replacement, product
from math import prod


def head_probability(scores, failures, strength):
    v = 1-strength*(1-scores[0])
    misses = prod(1-p/v for p in scores[:failures])
    return scores[failures]*misses/(1-v+v*misses)


def compare_dp(groups, strength):
    """Within each issue the trial order is fixed. Optimize the choice of issue."""
    probs = tuple(tuple(head_probability(g, j, strength) for j in range(len(g))) for g in groups)

    @lru_cache(None)
    def value(positions, budget, greedy):
        actions = [(probs[i][k], i) for i, k in enumerate(positions) if k < len(probs[i])]
        if budget == 0 or not actions:
            return F(0)
        if greedy:
            actions = [max(actions)]
        def advance(i, k):
            return value(positions[:i]+(k,)+positions[i+1:], budget-1, greedy)
        return max(p*(1+advance(i, len(probs[i])))+(1-p)*advance(i, positions[i]+1)
                   for p, i in actions)

    pos = (0,)*len(groups)
    checked = 0
    for b in range(1, 1+sum(map(len, groups))):
        if value(pos, b, True) != value(pos, b, False):
            raise ValueError(f"Unequal expected values {groups} {strength} {b}")
        checked += 1
    return checked


def enumerate_small():
    choices = (F(4,5), F(1,2), F(1,5))
    panels = [s for n in (1,2,3) for s in combinations_with_replacement(choices, n)]
    points = 0
    for lam in (F(0), F(1,2), F(9,10)):
        for a,b in product(panels, repeat=2):
            points += compare_dp((a,b), lam)
    a, b = F(1,2), F(3,5)
    return {
        "problems_per_queue": 2, "panels": len(panels), "strengths": 3,
        "queue_budget_triples": points, "mismatches": 0,
        "complementary_counterexample": {
            "greedy": str(b+a), "try_A_first": str(a*(1+b)+(1-a)),
        },
    }


if __name__ == "__main__":
    from .build import pretty
    print(pretty(enumerate_small()), end="")
