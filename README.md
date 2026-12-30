# PatchQueue

**简体中文** · [English](README.en.md) · [下载离线回放](https://raw.githubusercontent.com/1766421040-ux/patchqueue/main/reports/replay.html) · [查看各策略结果](reports/summary.csv)

**[在线演示 · 调整验证预算](https://1766421040-ux.github.io/1766421040-ux/replay/patchqueue.html)** · [全部项目](https://1766421040-ux.github.io/1766421040-ux/#projects)

**下一次验证，留给哪份补丁？** 一批代码问题各有多份候选修复。首选失败后，再验一份备选方案，就可能让另一个问题失去首次验证机会。PatchQueue 用本地 SQLite 队列分配验证次数，解释每次选择，记录验收反馈。你负责保管补丁、运行验收程序。

**默认先给每个问题一次机会。** 固定每题的候选顺序后，允许提前重试让 540 道留出题中的通过数从 63 增至 66，但有 102 题一次都没验。换用另一组模型、框架和问题来源，在 498 题上，通过数从 287 降至 274。

![离线回放对比两种策略逐次验证、通过和未尝试的问题](docs/preview.png)

## 运行可恢复的队列

在仓库根目录使用带 SQLite 的 Python 3.9 或更高版本，无需联网或安装第三方依赖。[示例输入](examples/candidates.jsonl)包含 3 题共 6 份人工构造的生成记录，不含验收结果。重新开始时请换一个未占用的数据库文件名。

```sh
python3 -B -m patchqueue init sample.sqlite --budget 4 --input examples/candidates.jsonl
python3 -B -m patchqueue inspect sample.sqlite
python3 -B -m patchqueue explain sample.sqlite
python3 -B -m patchqueue next sample.sqlite
python3 -B -m patchqueue next sample.sqlite
```

两次 `next` 都返回问题 `empty-row` 的候选 `er-a`，票号相同，只扣一次额度。在 macOS 或 Linux 终端中，取回这张未结算的票，**模拟一次验收失败**。

```sh
ticket=$(python3 -B -m patchqueue next sample.sqlite | python3 -c 'import json,sys; print(json.load(sys.stdin)["ticket"])')
python3 -B -m patchqueue feedback sample.sqlite "$ticket" fail
python3 -B -m patchqueue explain sample.sqlite --issue empty-row
python3 -B -m patchqueue status sample.sqlite
python3 -B -m patchqueue events sample.sqlite
```

此时还剩 3 次额度。`explain` 返回 `earlier_round`，下一份是 `axis-label` 的 `ax-b`，因为这题尚未验过。`inspect` 可将输入特征与拟合样本比较，`explain` 预览选择不扣额度，`events` 按请求顺序导出 JSONL。

- **接入验收程序。** 同一题的候选须整组导入，之后可用 `add` 追加新题。反馈 `pass` 后该题退出队列，`fail` 表示明确失败，无法判定时可用 `error`，消耗一次额度但不计入失败次数。
- **中断后继续。** 每个数据库同时只允许一张未结算的票，可以重复提交同一反馈。多个调用者可能拿到同一张票，外部执行器仍需按票号去重。详见[输入字段与恢复规则](docs/interface.md)和[队列实现](patchqueue/live.py)。
- **单独安装队列。** 在已有 setuptools 77+ 和 wheel 的虚拟环境中执行 `python3 -m pip install --no-build-isolation .`。安装后的 `patchqueue` 命令附带权重与参考特征统计。示例、报告和复现实验保留在源码目录。

## 固定候选评分，比较提前重试的代价

[评分器](patchqueue/ranker.py)使用验收前已知的八项记录，包括修改和自检情况。下面四种策略共用同一批候选、同一评分器和相同的题内顺序，只改变下一次选哪道题。每请求一次扣一次额度，某题一旦通过就退出，最终统计至少有一份通过的不同问题数。

| 创建队列时的策略 | 怎样选择下一题 | 首次通过 | 重试通过 | 通过题数 | 未尝试题数 |
| --- | --- | ---: | ---: | ---: | ---: |
| `round-ranked`（默认） | 请求次数少的优先，同轮按种子排序 | 63 | 0 | **63** | **0** |
| `shared` | 假设同题候选可能因共同原因失败，失败后更新其余候选分数 | 59 | 7 | **66** | 102 |
| `static` | 取剩余候选中初始分最高的一份 | 45 | 21 | **66** | 292 |
| `discount` | 同题每失败一次，分数乘 0.9 | 46 | 20 | **66** | 265 |

[留出集回放](reports/summary.csv)固定种子 0，540 题，每题三份候选，共 540 次请求。如要试用更新策略，在 `init` 命令中加上 `--policy shared` 并使用新数据库。[模型与反例](docs/model.md)解释了为什么一次失败可能降低下一份的通过概率，以及候选互补时这一假设为何会失效。

### 沿着两道题看得失

把[单文件回放](https://raw.githubusercontent.com/1766421040-ux/patchqueue/main/reports/replay.html)另存为 `replay.html` 后用浏览器打开，也可以克隆仓库后打开 [reports/replay.html](reports/replay.html)。数据和脚本均已内嵌。

1. 在“仅 A 通过”中找到 `robmarkcole__HASS-data-detective-71`。两种策略的首选都失败了。`shared` 在第 440 次请求验了第二份并通过，轮询在额度用尽前没轮到第二份。
2. 切到“仅 B 通过”。`coverahealth__dataspec-83` 在轮询第 105 次请求时就通过了，提前重试策略没验过这题。整批算下来，提前重试多通过 7 题，同时失去 4 题，净增 3 题。
3. 点“同分的代价”。`shared` 和 `static` 都通过了 66 题，但各有 14 题对方没通过。再切换到“换模型后”或“两轮”，观察数据来源和预算改变后的结果。点“事后对照”可比较校准折扣，在题池中选“加严”可排除两个派生仓库。

### 为什么默认保留轮询

候选池固定、额度不少于题数时，轮询能保证每题至少验一次。现有回放也不足以说明复杂更新能稳定增加通过数。

- **换模型和框架。** `stage1` 只保留已完成记录，498 题、498 次请求。相对题内排序轮询，提前重试多通过 32 题，失去 45 题。首选的平均预测通过率仅 8.60%，实际记录为 57.63%。接入新来源时，可先用 `inspect` 比较特征分布。[外推与异常记录](docs/results.md)
- **换成简单规则。** [事后对照](reports/challenge.json)只在校准集拟合了一个约 0.285 的固定倍率，在留出集通过 67 题。固定顺序、预算等于题数时，五组数据中它均追平或超过 `shared`。该对照与命令行中倍率为 0.9 的 `discount` 分开报告。
- **检查结果稳定性。** [排除两个派生仓库的 10 题](reports/aliases.json)后，530 次额度下仍为 66 对 63。在原留出集上按仓库[重复抽样 500 次](reports/stable_ties.json)，保留同分时的原始顺序，更新减轮询的通过率差在第 2.5 和 97.5 百分位分别为 −0.38 和 +1.65 个百分点，区间跨过零。

[相关工作](docs/related.md)介绍了候选打分、轮询和按后验概率调度的已有研究。这个项目把题内排序固定下来，逐次记录提前重试让哪些题失去机会，再用 SQLite 持久队列逐步核对离线回放，便于判断某项调度规则是否适合自己的验证预算。

## 复核与复算

```sh
python3 -B -m unittest discover -v
python3 -B -m benchmarks verify --all-orders
python3 -B -m benchmarks.disk_check
python3 -B -m benchmarks.stable_ties
python3 -B -m benchmarks reproduce --out ./new-run
python3 -B -m benchmarks render --out ./new-replay.html
```

- [复核程序](benchmarks/verify.py)检查[冻结文件摘要](benchmarks/frozen.json)，复用数据解析和评分器，独立重建排程、核对反馈并复算指标。`--all-orders` 覆盖[原协议](docs/protocol.md)的 32 种顺序和 500 个按仓抽样的队列。
- [SQLite 核对程序](benchmarks/disk_check.py)创建 35 个临时队列，核对 28,347 次选择与反馈，定期模拟重复取票和结算。`stable_ties` 单独复算同分次序的配对抽样。
- `reproduce` 从原表重新拟合、校准，重建五组回放和两项补充分析，与[原协议详表](reports/summary.json)及[逐次轨迹](reports/traces.json.gz)比较。请使用新的输出路径。`render` 根据随包报告重建单文件网页。[网页模板](assets/replay.html)含占位符。

以下命令可分别核对小规模精确计算与反例、事后对照和派生仓库排除结果。

```sh
python3 -B -m benchmarks.finite
python3 -B -m benchmarks challenge --out ./new-challenge.json
python3 -B -m benchmarks aliases --out ./new-aliases.json
```

## 数据来源与适用范围

测量表来自 Serkan Peker 的 [done-claims](https://github.com/speker/done-claims/tree/7513000df8c2c1c105a2e2a91863b5308e1a50ca/projects/done-claims/results)，按 [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) 使用。第一阶段由原作者从 Nebius 的 SWE-agent-trajectories 衍生。文件对应关系、处理步骤和许可范围见[来源与校验值](data/ATTRIBUTION.md)及[授权说明](NOTICE.md)。数据许可不涵盖队列源码。

这里的通过只表示上游验收器记录为通过。回放使用已有结果，未执行第三方补丁，无法据此判断真实节省的机器时间或验收范围以外的修复正确性。
