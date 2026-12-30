"""Small, strict wire contract shared by the live queue and replay engine."""
from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, fields
from typing import Iterable, Iterator, Optional

SAFE_ID = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.:/@+-]{0,127}")
OUTCOMES = ("pass", "fail", "error")
CHECKS = ("pass", "fail", "unknown", "none")


def key(value: str, what: str) -> str:
    if not isinstance(value, str) or SAFE_ID.fullmatch(value) is None:
        raise ValueError(f"Invalid {what}: expected a short opaque identifier")
    return value


def integer(value: int, what: str, minimum: int = 0) -> int:
    if type(value) is not int or not minimum <= value <= 2_147_483_647:
        raise ValueError(f"{what} must be an integer in [{minimum}, 2147483647]")
    return value


def _object(pairs: list[tuple]) -> dict:
    obj = {}
    for k, v in pairs:
        if k in obj:
            raise ValueError(f"Duplicate JSON key: {k}")
        obj[k] = v
    return obj


def _constant(value: str):
    raise ValueError(f"Non-finite JSON number: {value}")


def parse(data: str):
    return json.loads(data, object_pairs_hook=_object, parse_constant=_constant)


def canonical(data) -> str:
    return json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def exact(obj, expected: set, what: str):
    if not isinstance(obj, dict) or set(obj) != expected:
        raise ValueError(f"{what} requires exactly these fields: {', '.join(sorted(expected))}")


@dataclass(frozen=True)
class Evidence:
    steps: int
    product_files: int
    touched_tests: bool
    last_edit: Optional[int]
    runs_after: int
    tests_after: int
    last_outcome: str
    claims_success: bool

    def __post_init__(self):
        for name in ("steps", "product_files", "runs_after", "tests_after"):
            integer(getattr(self, name), name)
        for name in ("touched_tests", "claims_success"):
            if type(getattr(self, name)) is not bool:
                raise ValueError(f"{name} must be a Boolean")
        if self.last_edit is not None and integer(self.last_edit, "last_edit") > self.steps:
            raise ValueError("last_edit must be at most steps")
        if self.tests_after > self.runs_after:
            raise ValueError("tests_after must be at most runs_after")
        if self.last_outcome not in CHECKS:
            raise ValueError(f"last_outcome must be one of {CHECKS}")
        if (self.runs_after == 0) != (self.last_outcome == "none"):
            raise ValueError("last_outcome must be none exactly when runs_after is zero")

    @classmethod
    def read(cls, obj: dict) -> Evidence:
        exact(obj, {f.name for f in fields(cls)}, "evidence")
        return cls(**obj)


@dataclass(frozen=True)
class Candidate:
    issue: str
    candidate: str
    evidence: Evidence

    def __post_init__(self):
        key(self.issue, "issue")
        key(self.candidate, "candidate")
        if not isinstance(self.evidence, Evidence):
            raise ValueError("Expected evidence")

    def dump(self) -> dict:
        return asdict(self)

    @classmethod
    def read(cls, obj: dict) -> Candidate:
        exact(obj, {"issue", "candidate", "evidence"}, "candidate")
        return cls(obj["issue"], obj["candidate"], Evidence.read(obj["evidence"]))


def stream(lines: Iterable[str]) -> Iterator[Candidate]:
    count = 0
    for no, line in enumerate(lines, 1):
        if len(line) > 16_384:
            raise ValueError(f"Line {no}: record exceeds 16384 characters")
        if not line.strip():
            continue
        try:
            yield Candidate.read(parse(line))
        except (ValueError, RecursionError) as exc:
            raise ValueError(f"Line {no}: {exc}") from exc
        count += 1
    if count == 0:
        raise ValueError("No candidates to import")
