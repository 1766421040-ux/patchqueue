"""Check the post hoc presorted calculation against independently cloned online queues."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import replace
import json
import random
import unittest

from benchmarks.build import REPORTS
from benchmarks.challenge import rule
from benchmarks.stable_ties import METHODS, REFERENCE, comparisons, score_sample, prepare
from benchmarks.replay import play
from patchqueue.policy import Rule, toss
from patchqueue.ranker import Model, Option
from tests.test_core import case


class FixedKeys(Rule):
    """A copy has a suffix for state but its original identifiers for tie-breaking."""
    def order(self, options):
        return tuple(sorted(options, key=lambda o: (
            -o.score, toss(self.seed, "candidate", o.item.candidate.split(".")[0]),
            o.item.candidate)))

    def head(self, cursor, option):
        head = super().head(cursor, option)
        return replace(head, tie=toss(self.seed, "issue", option.item.issue.split(".")[0]))


def dynamic(groups, sample, answers, d, fixed):
    pools, labels = [], {}
    for slot, repo in enumerate(sample):
        for source in groups[repo]:
            block = []
            decorate = (lambda value: f"{value}.{slot:05d}") if fixed else (lambda value:f"b{slot}.{value}")
            for old in source:
                copy = replace(old.item, issue=decorate(old.item.issue),
                               candidate=decorate(old.item.candidate))
                block.append(Option(copy, old.score))
                labels[copy.candidate] = answers[old.item.candidate]
            pools.append(tuple(block))
    model = Model.load()
    result = []
    for p in METHODS:
        decision = rule(model, d, p)
        if fixed:
            decision = FixedKeys(decision.model, decision.policy)
        result.append(sum(e.passed for e in play(decision, tuple(pools), labels, len(pools))))
    return result


class PairedDraws(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.info = json.loads(REFERENCE.read_text(encoding="utf-8"))

    def test_independent_retirement_even_with_identical_copies(self):
        a = case("a", .8, .8, .8)
        b = case("b", .4, .3, .2)
        labels = {o.item.candidate: True for pool in (a,b) for o in pool}
        for ok in (True,False):
            labels["a-0"] = ok
            sample = ["x","y","x","x"]
            groups = {"x":[a],"y":[b]}
            lookup = prepare([a,b], Model.load(), .285)
            by_repo = {"x":["a"],"y":["b"]}
            n, stable, rehashed, _, _ = score_sample(lookup,by_repo,sample,labels)
            self.assertEqual(n,4)
            self.assertEqual(stable,dynamic(groups,sample,labels,.285,True))
            self.assertEqual(rehashed,dynamic(groups,sample,labels,.285,False))
            if ok:
                self.assertEqual(stable,[4]*len(METHODS))

    def test_all_quantiles_and_original_draws(self):
        main = json.loads((REPORTS/"summary.json").read_text(encoding="utf-8"))
        strict = json.loads((REPORTS/"aliases.json").read_text(encoding="utf-8"))
        page = (REPORTS/"replay.html").read_text(encoding="utf-8")
        encoded = page.split('<script id="records" type="application/json">')[1].split("</script>")[0]
        screens = json.loads(encoded)["sets"]
        for name, reference in (("holdout",main), ("strict",strict)):
            results = self.info[name]
            self.assertEqual(screens[name]["tieComparison"],results["shared_minus_baseline"])
            rows = results["draws"]
            self.assertEqual([r[0] for r in rows], list(range(1,501)))
            original = reference["tables"]["holdout"]["cluster_bootstrap"]["draws"]
            self.assertEqual([[r[1],r[7],r[8],r[8],r[9],r[10]] for r in rows],original)
            for k, start in (("stable",2),("rehashed",7)):
                reconstructed = comparisons([(row[1],row[start:start+5]) for row in rows])
                self.assertEqual(reconstructed,results["shared_minus_baseline"][k])
            self.assertEqual(results["each_repo_once_sorted"]["changed_top_label"],1)
            self.assertEqual(results["each_repo_once_sorted"]["stable"],[66,63,66,66,67])

    def test_online_replay_of_first_paired_draw(self):
        from benchmarks.data import evaluation
        main = evaluation()[0][0]
        aliases = json.loads((REPORTS/"aliases.json").read_text(encoding="utf-8"))
        groups = defaultdict(list)
        repositories = main.groups
        for block in main.scored(Model.load()):
            groups[repositories[block[0].item.issue]].append(block)
        for name in ("holdout", "strict"):
            removed = set(aliases["removed"]["holdout"]) if name == "strict" else set()
            keys = sorted(set(groups)-removed)
            rng = random.Random(self.info["repository_draw_seed"])
            sample = [rng.choice(keys) for _ in keys]
            for mode,offset in ((True,2),(False,7)):
                row = self.info[name]["draws"][0]
                self.assertEqual(dynamic(groups, sample, main.answers, self.info["calibrated"], mode),
                                 row[offset:offset+5])


if __name__ == "__main__":
    unittest.main()
