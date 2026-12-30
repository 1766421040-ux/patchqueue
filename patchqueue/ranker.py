"""Candidate scores use visible evidence only, never issue names or recorded results."""
from __future__ import annotations

from dataclasses import dataclass
from itertools import groupby
import math
from pathlib import Path
from typing import Iterable, Iterator

from .schema import Candidate, Evidence, exact, parse

FEATURES = (
    "intercept", "log_steps", "no_product", "multi_file", "file_count",
    "touched_tests", "missing_edit", "work_after_edit", "checks", "tested",
    "explicit_pass", "last_failed", "silent_run", "claimed_success",
    "pool_log_steps", "pool_no_product", "pool_multi_file",
    "pool_checks", "pool_pass", "pool_failed", "pool_silent",
)
MEAN_FEATURES = (1, 2, 3, 8, 10, 11, 12)
FORMAT = "patchqueue-rank-v1"
WEIGHTS = Path(__file__).with_name("weights.json")


def basis(x: Evidence) -> tuple[float, ...]:
    return (
        1., math.log1p(min(x.steps, 256)), float(x.product_files == 0),
        float(x.product_files >= 2), math.log1p(min(x.product_files, 10)),
        float(x.touched_tests), float(x.last_edit is None),
        math.log1p(min(64, x.steps - x.last_edit)) if x.last_edit is not None else 0.,
        math.log1p(min(x.runs_after, 12)), float(x.tests_after > 0),
        float(x.last_outcome == "pass"), float(x.last_outcome == "fail"),
        float(x.last_outcome == "unknown"), float(x.claims_success),
    )


def vectors(pool: Iterable[Candidate]) -> Iterator[tuple[Candidate, tuple[float, ...]]]:
    items = [(c, basis(c.evidence)) for c in pool]
    if not items or len({c.issue for c, _ in items}) != 1:
        raise ValueError("One non-empty issue pool is required")
    means = tuple(math.fsum(row[i] for _, row in items) / len(items) for i in MEAN_FEATURES)
    for c, row in items:
        yield c, row + means


def split_pools(items: Iterable[Candidate]) -> Iterator[tuple[str, tuple[Candidate, ...]]]:
    ordered = sorted(items, key=lambda c: (c.issue, c.candidate))
    if len({c.candidate for c in ordered}) != len(ordered):
        raise ValueError("Candidate identifiers must be globally unique")
    for issue, block in groupby(ordered, key=lambda c: c.issue):
        yield issue, tuple(block)


def sigmoid(logit: float) -> float:
    z = math.exp(-abs(logit))
    return 1 / (1 + z) if logit >= 0 else z / (1 + z)


def finite(value, low: float, high: float) -> bool:
    return type(value) in (float, int) and low <= value <= high and math.isfinite(value)


@dataclass(frozen=True)
class Option:
    item: Candidate
    score: float

    def __post_init__(self):
        if not isinstance(self.item, Candidate) or not finite(self.score, 1e-8, 1 - 1e-8):
            raise ValueError("Invalid scored candidate")


@dataclass(frozen=True)
class Model:
    weights: tuple[float, ...]
    common: float
    discount: float

    def __post_init__(self):
        if not isinstance(self.weights, tuple) or len(self.weights) != len(FEATURES):
            raise ValueError("Unexpected coefficient count")
        if not all(finite(x, -100, 100) for x in self.weights):
            raise ValueError("Invalid coefficient")
        if not finite(self.common, 0, .999) or not finite(self.discount, .001, 1):
            raise ValueError("Invalid common weight or discount")

    def estimate(self, row: tuple[float, ...]) -> float:
        if len(row) != len(self.weights):
            raise ValueError("Unexpected number of features")
        p = sigmoid(math.fsum(a*b for a, b in zip(self.weights, row)))
        return max(1e-8, min(1-1e-8, round(p, 10)))

    def score(self, pool: Iterable[Candidate]) -> tuple[Option, ...]:
        return tuple(Option(c, self.estimate(x)) for c, x in vectors(pool))

    def dump(self) -> dict:
        return {"format": FORMAT, "features": list(FEATURES), "weights": list(self.weights),
                "common": self.common, "discount": self.discount}

    @classmethod
    def read(cls, obj: dict) -> Model:
        exact(obj, {"format", "features", "weights", "common", "discount"}, "model")
        if obj["format"] != FORMAT or obj["features"] != list(FEATURES):
            raise ValueError("Model format or feature order differs")
        if not isinstance(obj["weights"], list):
            raise ValueError("Invalid model")
        return cls(tuple(obj["weights"]), obj["common"], obj["discount"])

    @classmethod
    def load(cls, path: Path = WEIGHTS) -> Model:
        return cls.read(parse(path.read_text(encoding="utf-8")))
