"""Artifact construction and deterministic source integrity checks."""
from __future__ import annotations

import csv
import gzip
import hashlib
import io
import json
from pathlib import Path
import sys
from .data import ROOT, check_inputs, digest, evaluation
from .evaluate import compare
from .train import train
from patchqueue.ranker import Model
from patchqueue.schema import canonical

LOCK = ROOT / "benchmarks" / "frozen.json"
REPORTS = ROOT / "reports"
FILES = (
    "docs/protocol.sha256", "patchqueue/weights.json", "patchqueue/schema.py",
    "patchqueue/policy.py", "patchqueue/ranker.py", "benchmarks/data.py",
    "benchmarks/train.py", "benchmarks/replay.py", "benchmarks/evaluate.py",
    "reports/calibration.json",
)


def frozen_inputs():
    return {**check_inputs(), **{f: digest(ROOT / f) for f in FILES}}


def verify_lock():
    if frozen_inputs() != json.loads(LOCK.read_text(encoding="utf-8"))["sha256"]:
        raise ValueError("Evaluation core or data no longer match the reference protocol")


def pretty(value):
    return json.dumps(value, indent=2, ensure_ascii=False, sort_keys=True, allow_nan=False) + "\n"


def dump_trace(path: Path, trace):
    raw = canonical(trace).encode("utf-8")
    with path.open("xb") as f:
        with gzip.GzipFile(fileobj=f, mode="wb", filename="", mtime=0) as z:
            z.write(raw)
    return hashlib.sha256(raw).hexdigest()


def read_trace(path: Path):
    return json.loads(gzip.decompress(path.read_bytes()))


def compact_csv(tables):
    buf = io.StringIO(newline="")
    columns = ["cohort", "ratio", "policy", "problems", "budget", "spent", "solved",
               "first_pass", "later_pass", "extra_checks", "untouched", "upper_bound"]
    writer = csv.DictWriter(buf, fieldnames=columns, lineterminator="\n")
    writer.writeheader()
    for name, entry in sorted(tables.items()):
        for ratio, stats in sorted(entry["counts"].items(), key=lambda x: float(x[0])):
            for policy, values in sorted(stats.items()):
                writer.writerow({"cohort": name, "ratio": ratio, "policy": policy,
                                 "problems": entry["problems"], "upper_bound": entry["upper_bound"][ratio],
                                 **values})
    return buf.getvalue()


def run(out: Path, *, refit=False):
    verify_lock()
    reserved = ["summary.csv", "summary.json", "traces.json.gz", "calibration-check.json", "weights-check.json"]
    if any((out / p).exists() for p in reserved):
        raise ValueError("Use an output folder without prior measurements")
    out.mkdir(parents=True, exist_ok=True)
    model = Model.load()
    if refit:
        print("Fitting and calibrating on separate repositories…", file=sys.stderr, flush=True)
        fitted, report = train()
        (out / "weights-check.json").write_text(pretty(fitted.dump()), encoding="utf-8")
        (out / "calibration-check.json").write_text(pretty(report), encoding="utf-8")
        if fitted != model or report != json.loads((REPORTS/"calibration.json").read_text(encoding="utf-8")):
            raise ValueError("Restored training artifacts differ from the reference")
    sets, manifest = evaluation()
    tables, traces = {}, {}
    for group in sets:
        print(f"Replaying {group.name}, {len(group.items)} problems…", file=sys.stderr, flush=True)
        tables[group.name], traces[group.name] = compare(group, model)
    verify_lock()
    trace_hash = dump_trace(out/"traces.json.gz", traces)
    results = {"lock_sha256": digest(LOCK), "trace_content_sha256": trace_hash,
               "source_summary": manifest, "tables": tables}
    (out/"summary.json").write_text(pretty(results), encoding="utf-8")
    (out/"summary.csv").write_bytes(compact_csv(tables).encode("utf-8"))
    return results
