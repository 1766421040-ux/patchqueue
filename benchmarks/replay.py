"""Replay with one result revealed per issued candidate, plus separate post-hoc scoring."""
from __future__ import annotations

from dataclasses import dataclass
from typing import NamedTuple

from patchqueue.policy import Queue, Rule


class Event(NamedTuple):
    issue: str
    candidate: str
    attempt: int
    priority: float | None
    passed: bool


class SealedResults:
    """A testable data boundary, not a sandbox for running untrusted Python code."""
    def __init__(self, labels: dict[str, bool]):
        self._labels = labels
        self._seen = set()

    def reveal(self, queue: Queue) -> bool:
        if queue.pending is None:
            raise ValueError("Only a reserved candidate can be checked")
        cid = queue.pending.option.item.candidate
        if cid in self._seen:
            raise ValueError("Duplicate verification")
        result = self._labels[cid]
        if type(result) is not bool:
            raise ValueError("Verifier must return a Boolean for a completed record")
        self._seen.add(cid)
        return result


def play(rule: Rule, groups: tuple, labels: dict[str, bool], budget: int) -> list[Event]:
    queue = Queue(rule, groups, budget)
    verifier = SealedResults(labels)
    result = []
    while (decision := queue.next()) is not None:
        answer = verifier.reveal(queue)
        item = decision.option.item
        value = None if decision.priority is None else round(decision.priority, 10)
        result.append(Event(item.issue, item.candidate, decision.cursor.attempted+1, value, answer))
        queue.feedback(item.candidate, "pass" if answer else "fail")
    return result


@dataclass(frozen=True)
class Snapshot:
    counts: dict[str, int]
    solved: frozenset[str]


def summarize(events: list[Event], n: int, budget: int) -> Snapshot:
    prefix = events[:budget]
    solved = frozenset(e.issue for e in prefix if e.passed)
    tried = {e.issue for e in prefix}
    first = sum(e.passed and e.attempt == 1 for e in prefix)
    return Snapshot({
        "budget": budget, "spent": len(prefix), "solved": len(solved),
        "first_pass": first, "later_pass": len(solved)-first,
        "extra_checks": len(prefix)-len(tried), "untouched": n-len(tried),
    }, solved)


def delta(a: Snapshot, b: Snapshot) -> dict:
    return {
        "gained": sorted(a.solved-b.solved),
        "lost": sorted(b.solved-a.solved),
        "net": len(a.solved)-len(b.solved),
    }


def oracle(groups, labels) -> int:
    """Only for retrospective reference. Do not provide this value to a selector."""
    return sum(any(labels[o.item.candidate] for o in g) for g in groups)
