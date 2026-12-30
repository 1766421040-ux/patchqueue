"""Import measured records, with a label-free projection for each candidate."""
from __future__ import annotations

import csv
import gzip
import hashlib
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Optional

from patchqueue.ranker import Model
from patchqueue.schema import Candidate, Evidence

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
MODELS = ("swe-agent-llama-70b", "swe-agent-llama-8b", "swe-agent-llama-405b")
ROLES = ("fit", "calibration", "holdout")


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def check_inputs():
    files = {}
    for row in (ROOT / "docs/protocol.sha256").read_text(encoding="utf-8").splitlines():
        checksum, path = row.split()
        if digest(ROOT / path) != checksum:
            raise ValueError(f"Changed source: {path}")
        files[path] = checksum
    expected = {"docs/protocol.md", "data/features.csv.gz", "data/stage1.csv", "data/stage2.csv"}
    if set(files) != expected:
        raise ValueError("Incomplete input manifest")
    return files


def tag(group: str, value: str) -> str:
    return hashlib.sha256(f"pq-{group}-v1/{value}".encode("utf-8")).hexdigest()


def repo(issue: str) -> str:
    name, hyphen, number = issue.rpartition("-")
    if not hyphen or not number.isdigit() or "__" not in name:
        raise ValueError(f"Unexpected issue format: {issue}")
    return name.casefold()


def partition(repository: str) -> str:
    value = int(tag("split", repository.casefold()), 16) % 100
    return "fit" if value < 60 else "calibration" if value < 80 else "holdout"


def boolean(raw: str) -> bool:
    if raw not in ("True", "False"):
        raise ValueError(f"Invalid Boolean {raw!r}")
    return raw == "True"


def observed(row: dict, source: str) -> Candidate:
    """Allowlist. The source row can contain labels, but the output cannot."""
    address = f"{row['shard']}/{row['row']}" if source == "swe" else row["trial"]
    return Candidate(
        tag("issue", row["instance_id"].casefold())[:24],
        tag("candidate", f"{source}/{address}")[:24],
        Evidence(
            int(row["n_steps"]), int(row["n_product_files"]), boolean(row["touched_tests"]),
            None if row["last_product_edit"] == "" else int(row["last_product_edit"]),
            int(row["runs_after_edit"]), int(row["tests_after_edit"]),
            row["last_outcome"] or "none", boolean(row["claims_success"]),
        ),
    )


@dataclass(frozen=True)
class Record:
    item: Candidate
    display: str
    model: str
    passed: bool


@dataclass(frozen=True)
class Cohort:
    name: str
    items: tuple[tuple[Candidate, ...], ...]
    names: dict[str, str]
    answers: dict[str, bool]

    @property
    def groups(self) -> dict[str, str]:
        return {k: repo(v) for k, v in self.names.items()}

    def summary(self) -> dict:
        return {
            "problems": len(self.items), "repositories": len(set(self.groups.values())),
            "candidates": len(self.answers),
            "pool_sizes": {str(n): c for n, c in sorted(Counter(map(len, self.items)).items())},
        }

    def scored(self, model: Model) -> tuple:
        return tuple(model.score(block) for block in self.items)


def cohort(name: str, records: Iterable[Record], size: Optional[int]) -> Cohort:
    by_issue = defaultdict(list)
    names, answers = {}, {}
    for record in records:
        by_issue[record.item.issue].append(record)
    groups = []
    for issue in sorted(by_issue):
        block = by_issue[issue]
        if size is not None and len(block) < size:
            continue
        if len({r.display for r in block}) != 1:
            raise ValueError("Issue key collision")
        # Identifiers are deterministic hashes of source keys, independent of labels.
        sample = sorted(block, key=lambda r: r.item.candidate)[:size]
        groups.append(tuple(r.item for r in sample))
        names[issue] = sample[0].display
        for record in sample:
            if record.item.candidate in answers:
                raise ValueError("Candidate key collision")
            answers[record.item.candidate] = record.passed
    return Cohort(name, tuple(groups), names, answers)


def swe_records(roles: set[str]):
    buckets = {k: [] for k in roles}
    if not roles <= set(ROLES):
        raise ValueError("Unknown partition")
    counts = Counter()
    repos, issues = set(), set()
    with gzip.open(DATA / "features.csv.gz", "rt", encoding="utf-8", newline="") as f:
        for row in csv.DictReader(f):
            counts[row["exit_status"]] += 1
            if row["exit_status"] != "submitted":
                continue
            repository = repo(row["instance_id"])
            repos.add(repository)
            issues.add(row["instance_id"].casefold())
            role = partition(repository)
            if role not in roles:
                continue  # training never materializes held-out labels
            if row["model_name"] not in MODELS:
                raise ValueError("Unexpected source model")
            buckets[role].append(Record(observed(row, "swe"), row["instance_id"],
                                        row["model_name"], boolean(row["target"])))
    return buckets, {"statuses": dict(sorted(counts.items())), "issues": len(issues),
                     "repositories": len(repos)}, repos


def external(stage: str) -> tuple[Cohort, dict, set, set]:
    if stage not in ("stage1", "stage2"):
        raise ValueError("Unknown external table")
    accepted, counts = [], Counter()
    attempted, skipped_check = set(), set()
    with (DATA / (stage + ".csv")).open(encoding="utf-8", newline="") as f:
        for row in csv.DictReader(f):
            counts[row["status"]] += 1
            attempted.add(row["instance_id"])
            if row["status"] != "completed":
                continue
            if row["category"] == "unverified":
                skipped_check.add(row["instance_id"])
            accepted.append(Record(observed(row, stage), row["instance_id"],
                                   row["model_name"], boolean(row["target"])))
    result = cohort(stage, accepted, None)
    counts = {"statuses": dict(sorted(counts.items())), "issues": len(attempted),
              "issues_without_label": len(attempted) - len(result.items)}
    return result, counts, attempted, skipped_check


def training():
    check_inputs()
    by_role, _, _ = swe_records({"fit", "calibration"})
    fit, cal = (cohort(role, by_role[role], 3) for role in ("fit", "calibration"))
    if set(fit.groups.values()) & set(cal.groups.values()):
        raise ValueError("Calibration repository leakage")
    return fit, cal


def evaluation():
    check_inputs()
    by_role, counts, repos = swe_records({"holdout"})
    held = by_role["holdout"]
    main = cohort("holdout", held, 3)
    only70 = cohort("only70", (r for r in held if r.model == MODELS[0]), 3)
    eight = cohort("eight", held, 8)
    ext, counts1, starts1, no_checks = external("stage1")
    extra, counts2, starts2, _ = external("stage2")
    if starts2 != no_checks or not starts2 <= starts1:
        raise ValueError("External selection rule changed")
    if {repo(i) for i in starts1} & repos:
        raise ValueError("External trial repositories overlap development source")
    for test in (main, only70, eight):
        if any(partition(group) != "holdout" for group in test.groups.values()):
            raise ValueError("Held-out problem from the wrong repository")
    return (main, ext, extra, only70, eight), {
        "swe": counts, "stage1": counts1, "stage2": counts2,
        "overlap_ext_swe_repositories": 0, "stage2_issues_from_unverified_stage1": len(no_checks),
    }
