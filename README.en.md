# PatchQueue

[简体中文](README.md) · **English** · [Download the offline replay](https://raw.githubusercontent.com/1766421040-ux/patchqueue/main/reports/replay.html) · [Results by policy](reports/summary.csv)

**[Change the check budget (Chinese demo)](https://1766421040-ux.github.io/1766421040-ux/replay/patchqueue.html)** · [All projects](https://1766421040-ux.github.io/1766421040-ux/?lang=en#projects)

**Which patch gets the next verification slot?** When several issues each have candidate fixes, a second attempt on one issue can displace the first attempt on another. PatchQueue keeps a local SQLite queue, explains each choice and records the verifier's response. You supply the candidates and run the verifier.

**The default gives each issue a first turn.** With identical candidate rankings, early retries raised the number of issues with a recorded pass from 63 to 66 on a 540-issue holdout. They also left 102 issues untouched. On 498 issues from a different model, framework and issue mix, the count fell from 287 to 274.

![Offline replay comparing the issues each policy attempted, passed or skipped](docs/preview.png)

## Try the persistent queue

Run these commands from the repository root with Python 3.9+ and SQLite. No third-party runtime dependencies or network access are needed. The [sample input](examples/candidates.jsonl) contains six synthetic records for three issues, with no verification labels. Use a new database filename for each run.

```sh
python3 -B -m patchqueue init sample.sqlite --budget 4 --input examples/candidates.jsonl
python3 -B -m patchqueue inspect sample.sqlite
python3 -B -m patchqueue explain sample.sqlite
python3 -B -m patchqueue next sample.sqlite
python3 -B -m patchqueue next sample.sqlite
```

Both calls to `next` return the same ticket for `er-a` on `empty-row`. Only the first call spends a slot. In a macOS or Linux shell, recover the pending ticket and **simulate a failed check**.

```sh
ticket=$(python3 -B -m patchqueue next sample.sqlite | python3 -c 'import json,sys; print(json.load(sys.stdin)["ticket"])')
python3 -B -m patchqueue feedback sample.sqlite "$ticket" fail
python3 -B -m patchqueue explain sample.sqlite --issue empty-row
python3 -B -m patchqueue status sample.sqlite
python3 -B -m patchqueue events sample.sqlite
```

Look for `reason: earlier_round`. The next candidate is `ax-b` on `axis-label`, which has had no attempts yet. The queue has three slots left. `inspect` compares input features with the training sample, `explain` previews a choice at no cost and `events` exports the request history as JSONL.

- **Bring your own verifier.** Import each issue's full candidate set together. Use `add` for new issues. Return `pass` to retire an issue, `fail` for a rejected patch or `error` for an inconclusive check. An error uses a slot without counting as a rejection.
- **Recover after an interruption.** One ticket can be pending per database. Repeating the same feedback is safe. Concurrent callers can receive the same ticket, so the external runner must deduplicate by ticket ID. See the [input schema and recovery rules](docs/interface.md) and [implementation](patchqueue/live.py).
- **Install just the queue.** In a virtual environment with setuptools 77+ and wheel, run `python3 -m pip install --no-build-isolation .`. The `patchqueue` command includes the weights and reference statistics. Use the source tree for examples, reports and benchmarks.

## Compare retry policies on the same candidates

[Candidate ranking](patchqueue/ranker.py) uses eight fields available before verification, including edit and self-check history. The policies below share the same scores and the same ordering **within each issue**. Only the choice **between issues** changes. Each request costs one slot, a pass retires the issue, and the objective counts distinct issues with a pass.

| Policy at queue creation | How it selects the next issue | Passes on first try | Passes on retry | Total issues passed | Never attempted |
| --- | --- | ---: | ---: | ---: | ---: |
| `round-ranked` (default) | Fewest attempts so far, seeded order within a round | 63 | 0 | **63** | **0** |
| `shared` | Update remaining scores after a failure, assuming candidates can share a cause of failure | 59 | 7 | **66** | 102 |
| `static` | Highest remaining initial score | 45 | 21 | **66** | 292 |
| `discount` | Multiply scores by 0.9 for each failure on that issue | 46 | 20 | **66** | 265 |

The [holdout replay](reports/summary.csv) uses seed 0, 540 issues, three candidates per issue and 540 requests. To try a different policy, add `--policy shared` to `init` with a fresh database. The [model and counterexample](docs/model.md) explain why a rejection can lower the next score and when complementary fixes break that assumption.

### Follow one gain and one loss

Save the [single HTML file](https://raw.githubusercontent.com/1766421040-ux/patchqueue/main/reports/replay.html) as `replay.html` and open it locally, or open [the bundled copy](reports/replay.html) after cloning. The replay and detailed notes are in Chinese. The HTML embeds the data and scripts.

1. Under **仅 A 通过** (only A passed), find `robmarkcole__HASS-data-detective-71`. The first choice failed under both policies. The second passed on request 440 under `shared`. Round-robin never reached it.
2. Under **仅 B 通过** (only B passed), `coverahealth__dataspec-83` passed on request 105 under round-robin. The retry policy never attempted it. Across the full batch, seven gains and four losses explain the net gain of three.
3. Select **同分的代价** (same total, different coverage). Of the 66 issues passed by each of `shared` and `static`, 14 were unique to each. Switch to **换模型后** (transfer) or **两轮** (two rounds) to change the setting. Use **事后对照** for the calibrated discount or select **加严** to exclude two forks.

### Why keep round-robin as the default?

With a fixed batch and at least one slot per issue, round-robin gives every issue a chance. The replay provides little evidence that more elaborate updating reliably increases passes.

- **Transfer.** `stage1` retained completed records for 498 issues. In 498 requests, `shared` gained 32 passes and lost 45 against ranked round-robin. The top choices averaged 8.60% predicted success and 57.63% recorded passes. Check feature shifts with `inspect` before trusting a new source. [Transfer and exceptions](docs/results.md)
- **Simpler baseline.** A [post hoc comparison](reports/challenge.json) fitted a constant multiplier of about 0.285 on calibration data. It passed 67 holdout issues and matched or beat `shared` across all five fixed-order cohorts when the budget equaled the issue count. This comparison is separate from the CLI's `discount` policy.
- **Sensitivity.** [Excluding ten issues from two forks](reports/aliases.json) left 66 versus 63 with 530 slots. On the original holdout, [500 repository-level resamples](reports/stable_ties.json) preserving the original tie breaks put the 2.5th and 97.5th percentiles of the pass-rate difference at −0.38 and +1.65 percentage points. The range includes zero.

The [related work](docs/related.md) covers prior research on ranking, round-robin allocation and posterior priorities. PatchQueue makes the trade-off inspectable by holding candidate order fixed, tracking which issues went untested under each policy and checking that the persistent queue makes the same choices as the offline replay.

## Reproduce the results

```sh
python3 -B -m unittest discover -v
python3 -B -m benchmarks verify --all-orders
python3 -B -m benchmarks.disk_check
python3 -B -m benchmarks.stable_ties
python3 -B -m benchmarks reproduce --out ./new-run
python3 -B -m benchmarks render --out ./new-replay.html
```

- [Verification](benchmarks/verify.py) checks the [frozen files](benchmarks/frozen.json) and reconstructs schedules, feedback and metrics using the same data parser and scorer. `--all-orders` covers all 32 orders and 500 repository resamples in the [protocol](docs/protocol.md).
- [The SQLite check](benchmarks/disk_check.py) compares 35 temporary queues against 28,347 recorded decisions, including repeated reservations and acknowledgments. `stable_ties` checks the paired resamples separately.
- `reproduce` refits, calibrates and compares the five cohorts and two supplementary analyses with the [reference results](reports/summary.json) and [traces](reports/traces.json.gz). Use fresh output paths. `render` rebuilds the page from the bundled reports. [The template](assets/replay.html) contains placeholders.

For the small exact examples, the post hoc baseline and the fork exclusion, run these independently.

```sh
python3 -B -m benchmarks.finite
python3 -B -m benchmarks challenge --out ./new-challenge.json
python3 -B -m benchmarks aliases --out ./new-aliases.json
```

## Data and scope

The measurement tables come from Serkan Peker's [done-claims](https://github.com/speker/done-claims/tree/7513000df8c2c1c105a2e2a91863b5308e1a50ca/projects/done-claims/results) under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). Phase 1 derives from Nebius SWE-agent-trajectories. See [attribution and checksums](data/ATTRIBUTION.md) and [licensing notes](NOTICE.md) for transformations and scope. The data license does not grant rights to the queue source code.

A pass means the upstream verifier recorded a pass. The replay uses recorded outcomes, runs no third-party patches and measures neither wall-clock savings nor correctness beyond those checks.
