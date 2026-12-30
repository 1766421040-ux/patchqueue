from __future__ import annotations

from dataclasses import replace
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from benchmarks.finite import compare_dp, head_probability, F
from benchmarks.replay import play
from benchmarks.verify import METHODS, replay, verify
from patchqueue import live
from patchqueue.inspect_queue import explain, inspect_queue
from patchqueue.policy import Rule
from patchqueue.profile import profile
from patchqueue.ranker import Model
from tests.test_core import case, example


class Explanation(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name)/"queue.db"
        self.items = example()
        self.rule = Rule(Model.load(), "round-ranked")

    def test_all_previews_match_ticket_and_do_not_charge(self):
        for policy in METHODS:
            folder = self.db.with_name(policy+".db")
            live.create(folder, self.items, 6, replace(self.rule, policy=policy))
            for i in range(6):
                preview = explain(folder)
                self.assertEqual(live.status(folder)["issued"], i)
                selected = preview["selected"]
                ticket = live.reserve(folder)
                for k in ("issue", "candidate", "attempt", "initial_score", "priority"):
                    self.assertEqual(selected[k], ticket[k])
                inspect = explain(folder, ticket["issue"])
                self.assertEqual(inspect["reason"], "pending")
                self.assertEqual(inspect["reserved"], ticket)
                if preview["compared_with"]:
                    other = preview["compared_with"]["issue"]
                    self.assertEqual(explain(folder, other)["reason"], "waiting")
                live.feedback(folder, ticket["ticket"], "fail")
            self.assertEqual(explain(folder)["reason"], "budget_exhausted")

    def test_round_reason_and_retirement(self):
        live.create(self.db, self.items, 7, self.rule)
        first = live.reserve(self.db)
        live.feedback(self.db, first["ticket"], "fail")
        result = explain(self.db, first["issue"])
        self.assertEqual(result["reason"], "earlier_round")
        self.assertEqual(result["compared_with"]["failed_before"], 1)
        while (ticket := live.reserve(self.db))["ticket"]:
            live.feedback(self.db, ticket["ticket"], "pass")
            self.assertEqual(explain(self.db, ticket["issue"])["reason"], "retired")
        self.assertEqual(explain(self.db)["reason"], "no_candidates")

    def test_drained_vs_unknown(self):
        live.create(self.db, self.items[:2], 8, self.rule)
        self.assertEqual(explain(self.db)["reason"], "one")
        for _ in range(2):
            req = live.reserve(self.db)
            live.feedback(self.db, req["ticket"], "error")
        self.assertEqual(explain(self.db, "line-break")["reason"], "drained")
        with self.assertRaisesRegex(ValueError, "Unknown issue"):
            explain(self.db, "not-found")

    def test_failure_drops_viable_mass_only_after_labelled_failure(self):
        for result in ("error", "fail"):
            path = self.db.with_name(result + ".db")
            live.create(path, self.items[:2], 5, replace(self.rule, policy="shared"))
            t = live.reserve(path)
            live.feedback(path, t["ticket"], result)
            pick = explain(path)["selected"]
            self.assertEqual(pick["errors_before"], int(result == "error"))
            self.assertEqual(pick["viable_mass_now"] < pick["viable_mass_before_checks"], result == "fail")
            self.assertEqual(pick["priority"] < pick["initial_score"], result == "fail")

    def test_score_tie(self):
        first = self.items[0]
        live.create(self.db, (first, replace(first, issue="other", candidate="new")),
                    3, replace(self.rule, policy="static"))
        self.assertEqual(explain(self.db)["reason"], "score_tie")

    def test_profile_uses_no_labels(self):
        live.create(self.db, self.items, 6, self.rule)
        initial = inspect_queue(self.db)
        self.assertEqual(initial["current"]["rows"], 6)
        self.assertEqual(initial["current"]["ran_tests"], .5)
        self.assertEqual(initial["current"]["median_steps"], 13)
        self.assertEqual(initial["reference"]["rows"], 4962)
        while (req := live.reserve(self.db))["ticket"]:
            live.feedback(self.db, req["ticket"], "pass")
        self.assertEqual(inspect_queue(self.db), initial)
        with self.assertRaises(ValueError):
            profile([])


class IndependentAudit(unittest.TestCase):
    def setUp(self):
        self.model = Model.load()
        self.groups = [case("a", .4, .2), case("b", .39, .1), case("c", .02)]
        self.truth = {"a-0": False, "a-1": True, "b-0": True, "b-1": False, "c-0": False}

    def test_static_merge_matches_all_dynamic_policies(self):
        for policy in METHODS:
            for seed in range(5):
                actual = play(Rule(self.model, policy, seed), self.groups, self.truth, 4)
                events = [list(e) for e in actual]
                count = replay(self.groups, self.model, self.truth, policy, seed, 4, events)
                self.assertEqual(count, sum(row[-1] for row in events))

    def test_reject_tampered_step(self):
        rows = play(Rule(self.model, "shared"), self.groups, self.truth, 3)
        for index, incorrect in enumerate(["bad", "bogus", 5, -1, not rows[0][-1]]):
            changed = [list(e) for e in rows]
            changed[0][index] = incorrect
            with self.assertRaises(ValueError):
                replay(self.groups, self.model, self.truth, "shared", 0, 3, changed)

    def test_rational_solver(self):
        panel = (F(4,5), F(1,2), F(1,5))
        lam = F(9,10)
        self.assertEqual(head_probability(panel, 1, lam), F(5,82))
        self.assertEqual(compare_dp((panel, panel[:2]), lam), 5)

    def test_released_measurements(self):
        checked = verify()
        self.assertEqual((checked["snapshots"], checked["recorded_events"]), (140, 28347))


if __name__ == "__main__":
    unittest.main()
