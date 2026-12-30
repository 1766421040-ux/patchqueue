from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import io
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest

from patchqueue import live
from patchqueue.policy import POLICIES, Queue, Rule
from patchqueue.ranker import Model, split_pools
from patchqueue.schema import stream
from tests.test_core import HERE, example


class DiskProtocol(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.db = Path(folder.name) / "待验 收.sqlite"
        self.rule = Rule(Model.load(), "shared", seed=101)
        self.items = example()

    def create(self, budget=4):
        return live.create(self.db, iter(self.items), budget, self.rule)

    def test_no_overwrite_or_implicit_create(self):
        with self.assertRaises(sqlite3.OperationalError):
            live.status(self.db)
        self.assertFalse(self.db.exists())
        self.db.write_text("preexisting", encoding="utf-8")
        with self.assertRaises(FileExistsError):
            self.create()
        self.assertEqual(self.db.read_text(encoding="utf-8"), "preexisting")

    def test_partial_import_rollback(self):
        with self.assertRaises(sqlite3.IntegrityError):
            live.create(self.db, self.items + [self.items[0]], 3, self.rule)
        self.assertFalse(self.db.exists())
        self.create()
        before = live.status(self.db)
        bad = json.dumps(replace(self.items[0], issue="ok", candidate="abc").dump()) + '\n{"target":false}'
        with self.assertRaises(ValueError):
            live.add(self.db, stream(io.StringIO(bad)))
        self.assertEqual(live.status(self.db), before)
        with self.assertRaises(ValueError):
            live.add(self.db, [replace(self.items[0], candidate="cx")])
        with self.assertRaises(ValueError):
            live.add(self.db, [replace(self.items[0], issue="new-issue")])
        self.assertEqual(live.status(self.db), before)

    def test_queue_limit_and_recovery(self):
        self.create(1)
        first = live.reserve(self.db)
        self.assertEqual(live.status(self.db)["state"], "awaiting_feedback")
        self.assertEqual(live.reserve(self.db), first)
        self.assertEqual(live.status(self.db)["issued"], 1)
        with self.assertRaises(ValueError):
            live.feedback(self.db, "wrong-ticket", "pass")
        with self.assertRaises(ValueError):
            live.feedback(self.db, first["ticket"], "ok")
        receipt = live.feedback(self.db, first["ticket"], "pass")
        self.assertEqual(live.feedback(self.db, first["ticket"], "pass"), receipt)
        with self.assertRaises(ValueError):
            live.feedback(self.db, first["ticket"], "fail")
        self.assertEqual(live.reserve(self.db), {"ticket": None, "reason": "budget_exhausted"})
        self.assertEqual(live.status(self.db)["passed"], 1)
        self.assertEqual(list(live.events(self.db)), [{**first, "result": "pass"}])

    def test_zero_live_limit(self):
        self.create(0)
        self.assertIsNone(live.reserve(self.db)["ticket"])
        self.assertEqual(live.status(self.db)["issued"], 0)

    def test_all_solved_and_new_issues(self):
        self.create(10)
        for _ in range(3):
            pending = live.reserve(self.db)
            live.feedback(self.db, pending["ticket"], "pass")
        self.assertEqual(live.reserve(self.db)["reason"], "no_candidates")
        live.add(self.db, [replace(self.items[0], candidate="new", issue="future")])
        self.assertEqual(live.reserve(self.db)["candidate"], "new")
        self.assertEqual(live.status(self.db)["remaining"], 6)

    def test_add_does_not_mutate_pending(self):
        self.create(10)
        a = live.reserve(self.db)
        live.add(self.db, [replace(self.items[0], candidate="new", issue="fresh")])
        self.assertEqual(live.reserve(self.db), a)

    def test_error_ends_a_ticket_not_an_issue(self):
        self.create(12)
        while (item := live.reserve(self.db))["ticket"]:
            live.feedback(self.db, item["ticket"], "error")
        end = live.status(self.db)
        self.assertEqual(end["errors"], len(self.items))
        self.assertEqual((end["passed"],end["failed"],end["issued"]),(0,0,6))
        self.assertTrue(all(x["failed_before"] == 0 for x in live.events(self.db)))

    def test_race_one_pending_and_one_charge(self):
        self.create()
        with ThreadPoolExecutor(max_workers=8) as workers:
            receipts = list(workers.map(lambda _: live.reserve(self.db), range(20)))
            self.assertTrue(all(r == receipts[0] for r in receipts))
            token = receipts[0]["ticket"]
            reports = list(workers.map(lambda _: live.feedback(self.db, token, "pass"), range(16)))
        self.assertTrue(all(r == reports[0] for r in reports))
        state = live.status(self.db)
        self.assertEqual((state["issued"], state["passed"], state["pending"]), (1,1,None))

    def test_disagreement_same_ticket(self):
        self.create()
        token = live.reserve(self.db)["ticket"]
        def write(outcome):
            try:
                return live.feedback(self.db, token, outcome)["result"]
            except ValueError:
                return "conflict"
        with ThreadPoolExecutor(max_workers=2) as workers:
            results = list(workers.map(write, ["fail","pass"]))
        self.assertEqual(results.count("conflict"), 1)
        self.assertIn(list(live.events(self.db))[0]["result"], results)
        self.assertIsNone(live.status(self.db)["pending"])

    def test_parity_with_in_memory_including_errors(self):
        for name in POLICIES:
            path = self.db.with_name(f"{name}.db")
            rule = replace(self.rule, policy=name)
            pools = tuple(rule.model.score(g) for _, g in split_pools(self.items))
            memo = Queue(rule, pools, 12)
            live.create(path, list(reversed(self.items)), 12, rule)
            for result in ("fail", "error", "pass", "fail", "pass", "error", "fail"):
                expected = memo.next()
                actual = live.reserve(path)
                if expected is None:
                    self.assertEqual(actual["reason"], "no_candidates")
                    break
                description = {k:v for k,v in actual.items() if k not in ("ticket", "ordinal")}
                self.assertEqual(description, expected.describe())
                memo.feedback(actual["candidate"], result)
                live.feedback(path, actual["ticket"], result)
            self.assertEqual(live.status(path)["issued"], memo.issued)

    def test_process_exit_before_ack(self):
        self.create()
        script = ("from patchqueue.live import reserve; import os,sys,json; "
                  "print(json.dumps(reserve(sys.argv[1])),flush=True); os._exit(39)")
        killed = subprocess.run([sys.executable, "-B", "-c", script, str(self.db)],
                                cwd=HERE, capture_output=True, text=True, timeout=15)
        self.assertEqual(killed.returncode, 39, killed.stderr)
        self.assertEqual(json.loads(killed.stdout), live.reserve(self.db))
        self.assertEqual(live.status(self.db)["issued"], 1)

    def test_cli_stdin_and_exit_codes(self):
        def cli(*args, stdin=""):
            return subprocess.run([sys.executable, "-B", "-m", "patchqueue", *map(str,args)],
                                  cwd=HERE, text=True, input=stdin, capture_output=True, timeout=15)
        line = json.dumps(self.items[0].dump())
        create = cli("init", self.db, "--input", "-", "--budget", 1, stdin=line)
        self.assertEqual(create.returncode, 0, create.stderr)
        record = json.loads(cli("next", self.db).stdout)
        receipt = cli("feedback", self.db, record["ticket"], "pass")
        self.assertEqual(json.loads(receipt.stdout)["result"], "pass")
        conflict = cli("feedback", self.db, record["ticket"], "fail")
        self.assertEqual(conflict.returncode, 2)
        self.assertIn("error", json.loads(conflict.stderr))
        self.assertEqual(json.loads(cli("events", self.db).stdout)["result"], "pass")


if __name__ == "__main__":
    unittest.main()
