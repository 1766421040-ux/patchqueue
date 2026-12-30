"""Single-flight, SQLite-backed queue. No production command executes a candidate."""
from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
import hashlib
import os
import sqlite3
import tempfile
from typing import Iterable
from uuid import uuid4

from .policy import Cursor, Rule
from .ranker import Model, Option
from .schema import Candidate, Evidence, OUTCOMES, canonical, integer, key, parse

SCHEMA = """
CREATE TABLE config (
    id INTEGER PRIMARY KEY CHECK(id = 1), version INTEGER NOT NULL,
    budget INTEGER NOT NULL, policy TEXT NOT NULL, seed INTEGER NOT NULL,
    model TEXT NOT NULL, issued INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE pools (
    issue TEXT PRIMARY KEY, n INTEGER NOT NULL,
    initial REAL NOT NULL, viable REAL NOT NULL, attempted INTEGER NOT NULL,
    failed INTEGER NOT NULL, solved INTEGER NOT NULL, phase INTEGER,
    negative_priority REAL, tie INTEGER
);
CREATE INDEX ready ON pools(phase, negative_priority, tie, issue) WHERE phase IS NOT NULL;
CREATE TABLE candidates (
    candidate TEXT PRIMARY KEY, issue TEXT NOT NULL REFERENCES pools(issue),
    position INTEGER NOT NULL, score REAL NOT NULL, evidence TEXT NOT NULL,
    UNIQUE(issue, position)
);
CREATE TABLE tickets (
    ordinal INTEGER PRIMARY KEY, token TEXT NOT NULL UNIQUE,
    candidate TEXT NOT NULL UNIQUE REFERENCES candidates(candidate),
    request TEXT NOT NULL, result TEXT CHECK(result IN ('pass', 'fail', 'error'))
);
CREATE UNIQUE INDEX single_flight ON tickets((1)) WHERE result IS NULL;
"""


def _config(db):
    row = db.execute("SELECT * FROM config WHERE id=1").fetchone()
    if row is None or row["version"] != 1:
        raise ValueError("Unknown queue format")
    return row, Rule(Model.read(parse(row["model"])), row["policy"], row["seed"])


@contextmanager
def _transaction(path: Path, *, write=True):
    mode = "rw" if write else "ro"
    with _connect(path, mode) as db:
        db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        yield db
        db.commit()


@contextmanager
def _connect(path: Path, mode: str):
    uri = Path(path).absolute().as_uri() + "?mode=" + mode
    db = sqlite3.connect(uri, uri=True, isolation_level=None, timeout=15)
    try:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA trusted_schema=OFF")
        yield db
    finally:
        db.close()  # rollback any unfinished transaction


def _cursor(row: sqlite3.Row) -> Cursor:
    return Cursor(row["initial"], row["viable"], row["attempted"],
                  row["failed"], bool(row["solved"]))


def _option(row: sqlite3.Row) -> Option:
    item = Candidate(row["issue"], row["candidate"], Evidence.read(parse(row["evidence"])))
    return Option(item, row["score"])


def _set_head(db, rule: Rule, issue: str, cursor: Cursor, n: int):
    sort = (None, None, None)
    if not cursor.solved and cursor.attempted < n:
        row = db.execute("SELECT * FROM candidates WHERE issue=? AND position=?",
                         (issue, cursor.attempted)).fetchone()
        sort = rule.head(cursor, _option(row)).key()[:3]
    db.execute("""
        UPDATE pools SET viable=?, attempted=?, failed=?, solved=?, phase=?,
                         negative_priority=?, tie=? WHERE issue=?
    """, (cursor.viable, cursor.attempted, cursor.failed, int(cursor.solved), *sort, issue))


def _append(db, rule: Rule, values: Iterable[Candidate]):
    # Stream to a temporary table first. Only one issue's evidence needs to fit in RAM.
    db.execute("CREATE TEMP TABLE incoming (issue TEXT, candidate TEXT PRIMARY KEY, evidence TEXT)")
    db.execute("CREATE INDEX by_issue ON incoming(issue, candidate)")
    size = 0
    for item in values:
        if not isinstance(item, Candidate):
            raise ValueError("Expected candidates")
        db.execute("INSERT INTO incoming VALUES(?, ?, ?)",
                   (item.issue, item.candidate, canonical(item.dump()["evidence"])))
        size += 1
    if not size:
        raise ValueError("No candidates")
    if db.execute("SELECT 1 FROM incoming JOIN pools USING(issue) LIMIT 1").fetchone():
        raise ValueError("Issue pools are immutable. Append new issues only.")
    if db.execute("SELECT 1 FROM incoming JOIN candidates USING(candidate) LIMIT 1").fetchone():
        raise ValueError("Candidate identifiers must be globally unique")
    for row in db.execute("SELECT DISTINCT issue FROM incoming ORDER BY issue"):
        issue = row[0]
        group = (Candidate(issue, r["candidate"], Evidence.read(parse(r["evidence"])))
                 for r in db.execute("SELECT * FROM incoming WHERE issue=? ORDER BY candidate", (issue,)))
        options = rule.order(rule.model.score(group))
        cursor = rule.start(options)
        db.execute("""
          INSERT INTO pools(issue,n,initial,viable,attempted,failed,solved)
          VALUES(?,?,?,?,0,0,0)
        """, (issue, len(options), cursor.initial, cursor.viable))
        db.executemany("INSERT INTO candidates VALUES(?,?,?,?,?)", (
            (o.item.candidate, issue, pos, o.score, canonical(o.item.dump()["evidence"]))
            for pos, o in enumerate(options)))
        _set_head(db, rule, issue, cursor, len(options))


def _status(db) -> dict:
    cfg, _ = _config(db)
    pending = db.execute("SELECT token FROM tickets WHERE result IS NULL").fetchone()
    row = db.execute("""
        SELECT COUNT(*) AS issues, SUM(n) AS candidates, SUM(solved) AS passed,
               SUM(attempted) AS completed, SUM(failed) AS failed,
               COUNT(phase) AS ready
        FROM pools
    """).fetchone()
    remaining = cfg["budget"] - cfg["issued"]
    if pending:
        state = "awaiting_feedback"
    elif remaining == 0:
        state = "budget_exhausted"
    elif row["ready"] == 0:
        state = "no_candidates"
    else:
        state = "ready"
    return {
        "state": state, "policy": cfg["policy"], "seed": cfg["seed"],
        "model_sha256": hashlib.sha256(cfg["model"].encode()).hexdigest(),
        "budget": cfg["budget"], "issued": cfg["issued"], "remaining": remaining,
        "pending": pending[0] if pending else None, "issues": row["issues"],
        "candidates": row["candidates"], "passed": row["passed"], "failed": row["failed"],
        "errors": row["completed"] - row["passed"] - row["failed"],
    }


def create(path: Path, items: Iterable[Candidate], budget: int, rule: Rule) -> dict:
    """Build beside the target, then link it into place without overwriting another file."""
    path = Path(path)
    integer(budget, "budget")
    if path.exists():
        raise FileExistsError(f"Queue already exists: {path}")
    with tempfile.TemporaryDirectory(prefix=".patchqueue-", dir=path.parent) as folder:
        temp = Path(folder) / "queue.sqlite"
        with _connect(temp, "rwc") as db:
            db.executescript("BEGIN IMMEDIATE;\n" + SCHEMA)
            db.execute("INSERT INTO config VALUES(1,1,?,?,?,?,0)",
                       (budget, rule.policy, rule.seed, canonical(rule.model.dump())))
            _append(db, rule, items)
            result = _status(db)
            db.commit()
        os.chmod(temp, 0o600)
        os.link(temp, path)
    return result


def add(path: Path, items: Iterable[Candidate]) -> dict:
    with _transaction(path) as db:
        cfg, rule = _config(db)
        if cfg["issued"] >= cfg["budget"]:
            raise ValueError("No remaining budget")
        _append(db, rule, items)
        return _status(db)


def status(path: Path) -> dict:
    with _transaction(path, write=False) as db:
        return _status(db)


def reserve(path: Path) -> dict:
    """Charge once on reservation. Recovery returns the exact outstanding request."""
    with _transaction(path) as db:
        cfg, rule = _config(db)
        pending = db.execute("SELECT request FROM tickets WHERE result IS NULL").fetchone()
        if pending is not None:
            return parse(pending[0])
        if cfg["issued"] >= cfg["budget"]:
            return {"ticket": None, "reason": "budget_exhausted"}
        row = db.execute("""
            SELECT * FROM pools WHERE phase IS NOT NULL
            ORDER BY phase,negative_priority,tie,issue LIMIT 1
        """).fetchone()
        if row is None:
            return {"ticket": None, "reason": "no_candidates"}
        current = db.execute("SELECT * FROM candidates WHERE issue=? AND position=?",
                             (row["issue"], row["attempted"])).fetchone()
        choice = rule.head(_cursor(row), _option(current))
        ordinal, token = cfg["issued"] + 1, uuid4().hex
        request = {"ticket": token, "ordinal": ordinal, **choice.describe()}
        db.execute("INSERT INTO tickets VALUES(?,?,?,?,NULL)",
                   (ordinal, token, request["candidate"], canonical(request)))
        db.execute("UPDATE config SET issued=? WHERE id=1", (ordinal,))
        return request


def feedback(path: Path, token: str, result: str) -> dict:
    key(token, "ticket")
    if result not in OUTCOMES:
        raise ValueError(f"Expected feedback in {OUTCOMES}")
    with _transaction(path) as db:
        _, rule = _config(db)
        row = db.execute("SELECT * FROM tickets WHERE token=?", (token,)).fetchone()
        if row is None:
            raise ValueError("Unknown ticket")
        prior = row["result"]
        if prior is not None and prior != result:
            raise ValueError("Conflicting feedback for a settled ticket")
        receipt = {"ticket": token, "ordinal": row["ordinal"],
                   "candidate": row["candidate"], "result": result}
        if prior is not None:
            return receipt
        current = db.execute("SELECT * FROM candidates WHERE candidate=?", (row["candidate"],)).fetchone()
        state = db.execute("SELECT * FROM pools WHERE issue=?", (current["issue"],)).fetchone()
        if state["solved"] or current["position"] != state["attempted"]:
            raise ValueError("Inconsistent outstanding queue state")
        updated = _cursor(state).with_result(current["score"], result)
        _set_head(db, rule, current["issue"], updated, state["n"])
        db.execute("UPDATE tickets SET result=? WHERE ordinal=?", (result, row["ordinal"]))
        return receipt


def events(path: Path):
    with _transaction(path, write=False) as db:
        _config(db)
        for row in db.execute("SELECT request,result FROM tickets ORDER BY ordinal"):
            yield {**parse(row["request"]), "result": row["result"]}
