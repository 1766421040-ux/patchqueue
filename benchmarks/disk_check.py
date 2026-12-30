"""Optional end-to-end check against the actual SQLite implementation, in scratch space."""
from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory
import sys

from patchqueue import live
from patchqueue.inspect_queue import explain
from patchqueue.policy import Rule
from patchqueue.ranker import Model
from patchqueue.schema import canonical, stream
from .build import REPORTS, pretty, read_trace
from .data import evaluation
from .verify import require, verify


def check():
    expected = verify()
    trace = read_trace(REPORTS/"traces.json.gz")
    model = Model.load()
    events = requests = queues = 0
    for group in evaluation()[0]:
        print(f"Testing persistent queues for {group.name}…", file=sys.stderr, flush=True)
        # Serialize and permute the exact visible records. No labels enter the database.
        records = [canonical(c.dump()) for block in group.items for c in reversed(block)]
        for policy, schedule in trace[group.name]["policies"].items():
            with TemporaryDirectory(prefix="patchqueue-check-") as tmp:
                path = Path(tmp)/"demo.sqlite"
                rule = Rule(model, policy, 0)
                live.create(path, stream(reversed(records)), 2*len(group.items), rule)
                for num, (issue, cid, attempt, priority, passed) in enumerate(schedule, 1):
                    checkpoint = num % 100 == 1
                    if checkpoint:
                        require(explain(path)["selected"]["candidate"] == cid, "ticket preview")
                    ticket = live.reserve(path)
                    actual = tuple(ticket[k] for k in ("issue","candidate","attempt","priority","ordinal"))
                    require(actual == (issue,cid,attempt,priority,num), "persistent queue selection")
                    if checkpoint:
                        require(live.reserve(path) == ticket, "recovered reservation")
                        requests += 1
                    label = group.answers[ticket["candidate"]]
                    require(label is passed, "recorded result")
                    result = "pass" if label else "fail"
                    receipt = live.feedback(path, ticket["ticket"], result)
                    if checkpoint:
                        require(live.feedback(path, ticket["ticket"], result) == receipt,
                                "idempotent settlement")
                status = live.status(path)
                require(status["issued"] == len(schedule), "persistent queue budget")
                require(status["passed"] == sum(e[-1] for e in schedule), "persistent queue coverage")
                require(live.reserve(path)["ticket"] is None, "stopped queue")
                require(sum(1 for _ in live.events(path)) == len(schedule), "event log length")
                queues += 1
                events += len(schedule)
    require(events == expected["recorded_events"], "event total")
    return {"persistent_queues": queues, "verified_events": events,
            "preview_reserve_and_ack_repeats": requests}


if __name__ == "__main__":
    print(pretty(check()), end="")
