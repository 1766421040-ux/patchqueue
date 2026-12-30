from __future__ import annotations

from dataclasses import replace
from html.parser import HTMLParser
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import unittest

from benchmarks.aliases import exclusion, slug
from benchmarks.build import REPORTS
from benchmarks.challenge import charged, multiplier, random_once
from benchmarks.data import Cohort
from benchmarks.verify import snapshot, verify
from patchqueue.policy import Rule
from patchqueue.ranker import Model
from tests.test_core import HERE, case


class Exploratory(unittest.TestCase):
    def test_discount_minimizes_squared_error(self):
        rows = [(.9,0,.4), (.7,1,.15), (.3,0,.1)]
        loss = lambda d: sum((d*x-y)**2 for x,y,_ in rows)
        d = multiplier(rows)
        self.assertAlmostEqual(d, .7/(.81+.49+.09))
        self.assertTrue(all(loss(d) <= loss(k/100) for k in range(101)))
        self.assertEqual(multiplier([(.5,1,0.)]), 1)
        self.assertEqual(multiplier([(.5,0,0.)]), 0)

    def test_uniform_draw_by_exact_distribution(self):
        pools = (case("a", .4, .7),case("b", .6, .5),case("c", .99))
        labels = {"a-0":True,"a-1":False,"b-0":False,"b-1":True,"c-0":True}
        stats = random_once(pools,labels,3)
        self.assertEqual(stats["expected"], 2.)
        self.assertEqual(stats["probability"], .25)

    def test_error_does_not_force_failure(self):
        pools = (case("a", .8,.7),case("b", .6))
        rule = Rule(Model.load(), "shared")
        observed = {"a-0":None,"a-1":True,"b-0":False}
        self.assertEqual(charged(rule,pools,observed,2), {"spent":2,"solved":1,"errors":1})
        observed["a-0"] = False
        self.assertEqual(charged(rule,pools,observed,2), {"spent":2,"solved":0,"errors":0})

    def test_slug_exclusion_is_group_wide(self):
        self.assertEqual(slug("Old__Foo-bar"),slug("new__foo_Bar"))
        def sample(name, names):
            groups = tuple((case(k,.5)[0].item,) for k in names)
            return Cohort(name,groups,names,{k+"-0":False for k in names})
        fit = sample("fit", {"a":"owner__foo-bar-12"})
        cal = sample("calibration", {"b":"owner__other-34"})
        group = sample("holdout", {"c":"new__Foo_Bar-14","d":"new__foo_bar-16","e":"new__ok-17"})
        kept, removed = exclusion(group, fit, cal)
        self.assertEqual(removed["new__foo_bar"]["removed_issues"], 2)
        self.assertEqual(set(kept.names), {"e"})
        self.assertEqual(kept.answers, {"e-0": False})

    def test_mutated_supplementary_metrics_detected(self):
        data = json.loads((REPORTS/"summary.json").read_text(encoding="utf-8"))
        with TemporaryDirectory() as name:
            folder = Path(name)
            data["tables"]["holdout"]["after_first_failure"]["passes"] = 477
            (folder/"summary.json").write_text(json.dumps(data), encoding="utf-8")
            with self.assertRaisesRegex(ValueError,"measured file"):
                verify(folder)


class Links(HTMLParser):
    def __init__(self):
        super().__init__()
        self.dependencies = []
        self.ids = []

    def handle_starttag(self, name, attrs):
        attrs = dict(attrs)
        if "src" in attrs or "srcset" in attrs or ("href" in attrs and name != "a"):
            self.dependencies.append((name,attrs))
        if "id" in attrs:
            self.ids.append(attrs["id"])


class DisplayAndGuide(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = (REPORTS/"replay.html").read_text(encoding="utf-8")
        source = cls.html.split('<script id="records" type="application/json">')[1].split('</script>')[0]
        cls.records = json.loads(source)["sets"]

    def test_no_external_assets_or_repeated_ids(self):
        links = Links()
        links.feed(self.html)
        self.assertFalse(links.dependencies)
        self.assertEqual(len(links.ids),len(set(links.ids)))
        self.assertNotIn("fetch(",self.html)
        self.assertNotIn("__PATCHQUEUE_DATA__",self.html)

    def test_all_display_snapshots(self):
        plain = json.loads((REPORTS/"summary.json").read_text(encoding="utf-8"))["tables"]
        extra = json.loads((REPORTS/"challenge.json").read_text(encoding="utf-8"))["tables"]
        strict = json.loads((REPORTS/"aliases.json").read_text(encoding="utf-8"))
        plain["strict"] = strict["tables"]["holdout"]
        extra["strict"] = strict["challenge"]["holdout"]
        self.assertEqual(set(self.records),set(plain))
        for name, data in self.records.items():
            n = len(data["names"])
            self.assertEqual(len(data["events"]), 8)
            for p, steps in data["events"].items():
                history = [(data["c"][k][0],k,j,r,ok) for k,j,r,ok in steps]
                self.assertEqual(len({k for _,k,_,_,_ in history}), len(steps))
                for ratio in ("0.5","1","1.5","2"):
                    _, actual = snapshot(history,n,int(n*float(ratio)))
                    expected = (plain[name]["counts"][ratio][p] if p != "calibrated"
                                else extra[name]["calibrated"]["counts"][ratio])
                    self.assertEqual(actual,expected,(name,p,ratio))

    def test_documented_local_paths(self):
        for doc in HERE.rglob("*.md"):
            for href in re.findall(r"\]\(([^)]+)\)",doc.read_text(encoding="utf-8")):
                if not href.startswith(("https://","http://","#")):
                    self.assertTrue((doc.parent/href.split("#")[0]).exists(), (doc.name,href))


if __name__ == "__main__":
    unittest.main()
