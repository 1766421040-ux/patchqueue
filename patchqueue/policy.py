"""Shared policy primitives. This module has no access to validation results."""
from __future__ import annotations

import hashlib
import heapq
from dataclasses import dataclass
from typing import Iterable, Optional

from .ranker import Model, Option
from .schema import OUTCOMES, integer

POLICIES = ("random", "round-random", "round-ranked", "frontier", "static", "discount", "shared")
ROUNDS = {"round-random", "round-ranked", "frontier"}


def toss(seed: int, kind: str, label: str) -> int:
    """An order-independent tie key that also fits a SQLite signed integer."""
    raw = f"pq-v1|{seed}|{kind}|{label}".encode("utf-8")
    return int.from_bytes(hashlib.sha256(raw).digest()[:8], "big") >> 1


@dataclass(frozen=True)
class Cursor:
    """State before the next attempt. viable is the posterior mass of the viable branch."""
    initial: float
    viable: float
    attempted: int = 0
    failed: int = 0
    solved: bool = False

    @classmethod
    def start(cls, best: float, common: float) -> Cursor:
        prior = 1 - common * (1 - best)
        return cls(prior, prior)

    def predict(self, score: float) -> float:
        return score * (self.viable / self.initial)

    def with_result(self, score: float, result: str) -> Cursor:
        if self.solved:
            raise ValueError("Issue is already solved")
        if result not in OUTCOMES:
            raise ValueError(f"Expected feedback in {OUTCOMES}")
        v = self.viable
        if result == "fail" and 0 < v < 1:
            # If the entire group is blocked, the likelihood of a failure is 1.
            joint = v * (1 - score / self.initial)
            v = joint / (joint + (1 - v))
        return Cursor(self.initial, v, self.attempted+1,
                      self.failed + int(result == "fail"), result == "pass")


@dataclass(frozen=True)
class Choice:
    option: Option
    cursor: Cursor
    priority: Optional[float]
    phase: int
    tie: int

    def key(self) -> tuple:
        return self.phase, -(self.priority or 0.), self.tie, self.option.item.issue

    def describe(self) -> dict:
        return {
            "issue": self.option.item.issue, "candidate": self.option.item.candidate,
            "attempt": self.cursor.attempted + 1, "failed_before": self.cursor.failed,
            "initial_score": self.option.score,
            "priority": None if self.priority is None else round(self.priority, 10),
            "evidence": self.option.item.dump()["evidence"],
        }


@dataclass(frozen=True)
class Rule:
    model: Model
    policy: str
    seed: int = 0

    def __post_init__(self):
        integer(self.seed, "seed")
        if self.policy not in POLICIES:
            raise ValueError(f"Unknown policy {self.policy}")

    def order(self, options: Iterable[Option]) -> tuple[Option, ...]:
        shuffle = self.policy in ("round-random", "random")
        return tuple(sorted(options, key=lambda o: (
            0. if shuffle else -o.score,
            toss(self.seed, "candidate", o.item.candidate), o.item.candidate,
        )))

    def start(self, options: tuple[Option, ...]) -> Cursor:
        return Cursor.start(max(o.score for o in options), self.model.common)

    def head(self, cursor: Cursor, option: Option) -> Choice:
        p = self.policy
        score = option.score
        k = cursor.attempted if p in ROUNDS else 0
        tie = (toss(self.seed, "candidate", option.item.candidate) if p == "random"
               else toss(self.seed, "issue", option.item.issue))
        priority = None
        if p in ("frontier", "static"):
            priority = score
        elif p == "discount":
            priority = score * self.model.discount ** cursor.failed
        elif p == "shared":
            priority = cursor.predict(score)
        return Choice(option, cursor, priority, k, tie)


class Queue:
    """In-memory scheduler. One outstanding choice, exact per-request accounting."""

    def __init__(self, rule: Rule, pools: Iterable[tuple[Option, ...]], budget: int):
        self.rule = rule
        self.limit = integer(budget, "budget")
        self.issued = 0
        self.pending = None
        self._heap = []
        self._options: dict[str, tuple[Option, ...]] = {}
        seen = set()
        for options in pools:
            if not options:
                raise ValueError("Empty candidate pool")
            issue = options[0].item.issue
            if issue in self._options or any(o.item.issue != issue for o in options):
                raise ValueError("One group per issue is required")
            for option in options:
                if option.item.candidate in seen:
                    raise ValueError("Duplicate candidate")
                seen.add(option.item.candidate)
            self._options[issue] = self.rule.order(options)
            self._push(issue, self.rule.start(options))

    def _push(self, issue: str, cursor: Cursor):
        options = self._options[issue]
        if not cursor.solved and cursor.attempted < len(options):
            head = self.rule.head(cursor, options[cursor.attempted])
            heapq.heappush(self._heap, (head.key(), head))

    def next(self) -> Optional[Choice]:
        if self.pending is None and self.issued < self.limit and self._heap:
            self.pending = heapq.heappop(self._heap)[1]
            self.issued += 1
        return self.pending

    def feedback(self, candidate: str, result: str):
        if self.pending is None or self.pending.option.item.candidate != candidate:
            raise ValueError("Feedback does not match the pending candidate")
        choice = self.pending
        cursor = choice.cursor.with_result(choice.option.score, result)
        self.pending = None
        self._push(choice.option.item.issue, cursor)
