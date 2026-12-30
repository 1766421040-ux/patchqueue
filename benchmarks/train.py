"""Fit on training repositories, select feedback strengths on calibration repositories."""
from __future__ import annotations

from dataclasses import replace
import math

from patchqueue.policy import Queue, Rule
from patchqueue.ranker import FEATURES, Model, sigmoid, vectors
from .data import Cohort, training

PENALTY = 3.0
CALIBRATION_SEEDS = tuple(range(16))


def solve(A, b):
    """Small dense Newton system. Partial row pivoting, no dependencies."""
    n = len(b)
    M = [list(row) + [v] for row, v in zip(A, b)]
    for i in range(n):
        j = max(range(i, n), key=lambda k: abs(M[k][i]))
        M[i], M[j] = M[j], M[i]
        if abs(M[i][i]) < 1e-13:
            raise ArithmeticError("Singular Newton matrix")
        for k in range(i+1, n):
            factor = M[k][i] / M[i][i]
            for t in range(i, n+1):
                M[k][t] -= factor * M[i][t]
    x = [0.] * n
    for i in range(n-1, -1, -1):
        x[i] = (M[i][n] - math.fsum(M[i][j]*x[j] for j in range(i+1, n))) / M[i][i]
    return x


def loss(rows, w):
    total = PENALTY * math.fsum(a*a for a in w[1:]) / 2
    for x, y in rows:
        z = math.fsum(a*b for a, b in zip(w, x))
        total += max(z, 0.) - y*z + math.log1p(math.exp(-abs(z)))
    return total


def fit_w(train: Cohort):
    rows = [(x, float(train.answers[c.candidate]))
            for pool in train.items for c, x in vectors(pool)]
    n = len(FEATURES)
    w = [0.] * n
    history = [loss(rows, w)]
    for _ in range(35):
        H = [[0.] * n for _ in range(n)]
        g = [0.] * n
        for i in range(1, n):
            H[i][i] = PENALTY
            g[i] = PENALTY*w[i]
        for x, y in rows:
            p = sigmoid(math.fsum(a*b for a, b in zip(x, w)))
            var = p * (1-p)
            for i, val in enumerate(x):
                if val == 0.:
                    continue
                g[i] += val * (p-y)
                h = var * val
                row = H[i]
                for j in range(i+1):
                    row[j] += h * x[j]
        for i in range(n):
            for j in range(i):
                H[j][i] = H[i][j]
        delta = solve(H, g)
        if max(map(abs, delta)) < 1e-8:
            break
        scale = 1.
        while True:
            trial = [a-scale*b for a, b in zip(w, delta)]
            value = loss(rows, trial)
            if value <= history[-1] + 1e-10:
                break
            scale *= .5
            if scale < 1e-8:
                raise ArithmeticError("Newton backtracking failed")
        w = trial
        history.append(value)
    else:
        raise ArithmeticError("Iteration limit")
    return tuple(round(v, 9) for v in w), [round(v, 6) for v in history]


def log_mass(scores, passed, common):
    """Log probability of one complete observed outcome vector in a latent mixture."""
    h = common * (1 - max(scores))
    v = 1 - h
    chance = math.prod(p/v if y else 1-p/v for p, y in zip(scores, passed))
    return math.log(v * chance + (0. if any(passed) else h))


def calibrate(model: Model, calibration: Cohort):
    pools = calibration.scored(model)
    refs = calibration.answers
    records = [(tuple(c.score for c in pool), tuple(refs[c.item.candidate] for c in pool))
               for pool in pools]
    profile = {}
    for i in range(20):
        common = i / 20
        profile[common] = round(math.fsum(log_mass(ps, ys, common) for ps, ys in records), 6)
    best_common = max(profile, key=lambda v: (profile[v], -v))
    discounts = {}
    for i in range(1, 21):
        strength = i / 20
        art = replace(model, discount=strength)
        count = 0
        for seed in CALIBRATION_SEEDS:
            sim = Queue(Rule(art, "discount", seed), pools, len(pools))
            while (action := sim.next()) is not None:
                cid = action.option.item.candidate
                result = refs[cid]
                sim.feedback(cid, "pass" if result else "fail")
                count += int(result)
        discounts[strength] = count / len(CALIBRATION_SEEDS)
    best_discount = max(discounts, key=lambda d: (discounts[d], d))
    return replace(model, common=best_common, discount=best_discount), {
        "common_joint_log_likelihood": {f"{k:.2f}": v for k, v in profile.items()},
        "discount_mean_solved": {f"{k:.2f}": v for k, v in discounts.items()},
    }


def train():
    fit, cal = training()
    w, history = fit_w(fit)
    model, calibration = calibrate(Model(w, 0., 1.), cal)
    return model, {
        "fit": fit.summary(), "calibration": cal.summary(),
        "loss_history": history, **calibration,
        "selected": {"common": model.common, "discount": model.discount},
    }
