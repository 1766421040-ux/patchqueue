from __future__ import annotations

from dataclasses import replace
import io
import json
from math import exp, isclose
from pathlib import Path
import unittest

from benchmarks.data import observed, partition
from benchmarks.replay import Event, SealedResults, play, summarize
from benchmarks.train import log_mass
from patchqueue.policy import POLICIES, Cursor, Queue, Rule
from patchqueue.ranker import Candidate, Model, Option, split_pools
from patchqueue.schema import Evidence, parse, stream

HERE = Path(__file__).resolve().parents[1]
X = Evidence(4, 1, True, 3, 1, 1, "pass", False)


def case(issue, *scores):
    return tuple(Option(Candidate(issue, f"{issue}-{i}", X), p) for i, p in enumerate(scores))


def example():
    with (HERE/"examples/candidates.jsonl").open(encoding="utf-8") as f:
        return list(stream(f))


class EvidenceContract(unittest.TestCase):
    def test_roundtrip(self):
        for candidate in example():
            self.assertEqual(Candidate.read(json.loads(json.dumps(candidate.dump()))), candidate)

    def test_reject_labels_even_if_false(self):
        for k in ("reward", "target", "repo", "instance_id", "trial", "model_name"):
            candidate = example()[0].dump()
            for location in [candidate, candidate["evidence"]]:
                location[k] = False
                with self.assertRaises(ValueError):
                    Candidate.read(candidate)
                del location[k]

    def test_bad_types(self):
        for field, value in [
            ("steps", True), ("steps", -2), ("product_files", 3.5), ("touched_tests", 0),
            ("last_edit", 5), ("last_edit", -1), ("last_edit", True), ("runs_after", 0),
            ("tests_after", 2), ("claims_success", "no"), ("last_outcome", "none"),
            ("last_outcome", "failure"), ("steps", 2**31),
        ]:
            with self.subTest(field=field), self.assertRaises(ValueError):
                replace(X, **{field: value})

    def test_identifiers(self):
        for bad in ("", None, "hello\n", "x " * 80, "bad|field", "a"*129, 11):
            with self.assertRaises(ValueError):
                Candidate(bad, "cid", X)

    def test_strict_json(self):
        for raw in ["", "\n\n", "[]", "{}", '{"issue":"x","issue":"y"}',
                    '{"x":NaN}', " " * 20000, "not-json"]:
            with self.assertRaises(ValueError):
                list(stream(io.StringIO(raw)))
        with self.assertRaises(ValueError):
            parse('{"x":-Infinity}')

    def test_private_source_fields_are_ignored(self):
        candidate = {"trial": "row1", "instance_id": "fo__op-1", "n_steps": "3",
                     "n_product_files": "1", "touched_tests": "False", "claims_success": "False",
                     "last_product_edit": "1", "runs_after_edit": "1", "tests_after_edit": "1",
                     "last_outcome": "fail", "target": "True", "reward": "1.0", "status": "completed"}
        a = observed(candidate, "stage1")
        b = observed({**candidate, "target": "False", "reward": "0.0", "status": "other",
                      "model_name": "model-2", "agent_seconds": "100"}, "stage1")
        self.assertEqual(a, b)

    def test_repo_alias_case(self):
        self.assertEqual(partition("A_1__R"), partition("a_1__r"))

    def test_model_contract(self):
        model = Model.load()
        self.assertEqual(Model.read(model.dump()), model)
        for altered in [{"format": "other"}, {"weights": [1]}, {"common": 1.},
                        {"features": []}, {"discount": 0.}]:
            with self.assertRaises(ValueError):
                Model.read({**model.dump(), **altered})

    def test_scores_independent_of_names_and_order(self):
        model = Model.load()
        left = example()[:2]
        right = [replace(c, issue="renamed", candidate="z"+str(i)) for i, c in enumerate(left)]
        self.assertEqual([o.score for o in model.score(left)], [o.score for o in model.score(right)])
        self.assertEqual(model.score(left), tuple(reversed(model.score(reversed(left)))))
        with self.assertRaises(ValueError):
            model.score(example())


class Mechanics(unittest.TestCase):
    def setUp(self):
        self.model = replace(Model.load(), common=.9)
        self.pools = (case("a", .8, .6), case("b", .4))
        self.labels = {"a-0": False, "a-1": True, "b-0": False}

    def test_belief_update_matches_joint_likelihood(self):
        for s in (.0, .1, .5, .95):
            for ps in [(.9, .8), (.7, .3, .1), (.02, .02, .01), (.95, .94, .94, .92)]:
                c = Cursor.start(max(ps), s)
                for k, p in enumerate(ps):
                    miss = (False,)*(k+1)
                    fail_next = exp(log_mass(ps[:k+1], miss, s))
                    fail_so_far = exp(log_mass(ps[:k], miss[:-1], s)) if k else 1.
                    self.assertTrue(isclose(c.predict(p), 1-fail_next/fail_so_far, abs_tol=1e-12))
                    nxt = c.with_result(p, "fail")
                    self.assertLessEqual(nxt.viable, c.viable)
                    c = nxt

    def test_common_mass_zero_equals_static(self):
        model = replace(self.model, common=0.)
        self.assertEqual(play(Rule(model, "static"), self.pools, self.labels, 5),
                         play(Rule(model, "shared"), self.pools, self.labels, 5))

    def test_after_failure_one_method_can_lose(self):
        left = play(Rule(self.model, "shared"), self.pools, self.labels, 2)
        right = play(Rule(self.model, "static"), self.pools, self.labels, 2)
        self.assertEqual([e.issue for e in left], ["a", "b"])
        self.assertEqual([e.issue for e in right], ["a", "a"])
        self.assertEqual(sum(e.passed for e in left), 0)
        self.assertEqual(sum(e.passed for e in right), 1)

    def test_no_feedback_no_label(self):
        q = Queue(Rule(self.model, "static"), self.pools, 10)
        sealed = SealedResults(self.labels)
        with self.assertRaises(ValueError):
            sealed.reveal(q)
        c = q.next()
        self.assertEqual(q.next(), c)
        self.assertEqual(q.issued, 1)
        with self.assertRaises(ValueError):
            q.feedback("b-0", "fail")
        with self.assertRaises(ValueError):
            q.feedback(c.option.item.candidate, "skip")
        self.assertFalse(sealed.reveal(q))
        with self.assertRaises(ValueError):
            sealed.reveal(q)

    def test_invisible_labels_do_not_change_next(self):
        for p in POLICIES:
            rule = Rule(self.model, p, 10)
            first_two = play(rule, self.pools, self.labels, 2)
            committed = first_two[0].candidate
            altered = {i:(y if i==committed else not y) for i, y in self.labels.items()}
            other_two = play(rule, self.pools, altered, 2)
            self.assertEqual(first_two[0], other_two[0])
            self.assertEqual(first_two[1][:-1], other_two[1][:-1])

    def test_permuting_file_order_has_no_effect(self):
        shuffled = tuple(tuple(reversed(g)) for g in reversed(self.pools))
        for p in POLICIES:
            rule = Rule(self.model, p, 42)
            self.assertEqual(play(rule, self.pools, self.labels, 9), play(rule, shuffled, self.labels, 9))

    def test_error_charged_but_uninformative(self):
        for policy in ("shared", "discount"):
            q = Queue(Rule(self.model, policy), self.pools, 2)
            q.feedback(q.next().option.item.candidate, "error")
            second = q.next()
            self.assertEqual(second.priority, .6)
            self.assertEqual(second.cursor.failed, 0)
            q.feedback(second.option.item.candidate, "pass")
            self.assertIsNone(q.next())
            self.assertEqual(q.issued, 2)

    def test_already_solved_never_charged_again(self):
        for p in POLICIES:
            q = Queue(Rule(self.model, p), self.pools, 9)
            while (choice := q.next()) is not None:
                q.feedback(choice.option.item.candidate, "pass")
            self.assertEqual(q.issued, 2)

    def test_zero_budget(self):
        self.assertEqual(play(Rule(self.model, "shared"), self.pools, self.labels, 0), [])

    def test_duplicates_rejected(self):
        rule = Rule(self.model, "shared")
        for groups in ((self.pools[0], self.pools[0]), ((),), ((self.pools[0][0],)*2,)):
            with self.assertRaises(ValueError):
                Queue(rule, groups, 20)
        with self.assertRaises(ValueError):
            list(split_pools([example()[0]]*2))

    def test_snapshot_identity(self):
        x = [Event("a", "a-0", 1, None, False), Event("a", "a-1", 2, None, True),
             Event("b", "b-0", 1, None, True)]
        r = summarize(x, 3, 3).counts
        self.assertEqual((r["solved"], r["first_pass"], r["later_pass"]), (2, 1, 1))
        self.assertEqual((r["extra_checks"], r["untouched"]), (1, 1))


if __name__ == "__main__":
    unittest.main()
