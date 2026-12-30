# 让队列接收一批候选

调用方负责保管实际候选和运行验收。PatchQueue 只接收短标识、八项验收前记录，以及调用方随后返回的成败或异常。它不读取补丁和命令，不启动验证进程，也不访问任何服务。在线端单独复制 `patchqueue/` 即可运行，`data/`、`benchmarks/` 和 `reports/` 只供离线研究。

## 输入契约

每行一个 UTF-8 JSON 对象。一次导入可以含许多完整问题，行顺序不限，允许空行。候选编号在同一数据库内全局唯一。题号与候选编号请使用不含答案含义的短键，首字符为 ASCII 字母或数字，后续可用字母、数字和 `_.:/@+-`，总长 1 至 128。演示用的人工记录如下。

```json
{"issue":"line-break","candidate":"lb-a","evidence":{"steps":9,"product_files":1,"touched_tests":false,"last_edit":5,"runs_after":1,"tests_after":1,"last_outcome":"pass","claims_success":true}}
```

| `evidence` 字段 | 类型与含义 |
| --- | --- |
| `steps` | 非负整数，生成过程总步数 |
| `product_files` | 非负整数，涉及的产品代码文件数 |
| `touched_tests` | 布尔值，是否触及测试文件 |
| `last_edit` | 最后一次产品代码修改的步号，0 至 `steps`。没有已知修改时填 `null` |
| `runs_after` | 最后修改后的运行次数，非负整数 |
| `tests_after` | 上述运行中属于测试的次数，0 至 `runs_after` |
| `last_outcome` | `none` 仅对应零次运行。其他值为 `pass`、`fail`、`unknown`，分别表示末次运行有明确成功信号、有失败信号、没有明确结果。成功也可能来自普通脚本 |
| `claims_success` | 布尔值，生成者是否陈述成功。没有明确声明时填 `false` |

所有字段必填。整数上限为 2,147,483,647，行长上限为 16,384 个字符。拒收重复键、未知字段、非法值，以及 `target` 或 `reward` 等额外属性。字段校验无法发现调用方主动把答案编码到正常字段中的行为。调用方应在验收前就记录并封存证据，保留原始采集口径。不同工具对步数或成功信号的定义不一定相同。

## 命令与返回

从项目根目录执行 `python3 -B -m patchqueue`，后接下表的子命令。成功通常输出一行 JSON。`events` 输出零行或多行 JSONL。数据或数据库错误写入标准错误并返回 2，参数语法错误由 argparse 处理。

| 操作 | 行为 |
| --- | --- |
| `init q.sqlite --input pool.jsonl --budget 100` | 在已存在且可写的父目录创建新库，不覆盖同名文件。可加 `--policy shared --seed 0`，或以 `--model path.json` 提供同格式权重 |
| `add q.sqlite --input -` | 从标准输入按批次追加新题。`init` 也支持 `-`。整批先进入临时表，失败则回滚，既有题不可补候选 |
| `inspect q.sqlite` | 对库内全部候选的生成步数、自检等做描述，参照随包拟合数据。不会按结果删行或调整策略。自备模型时参照仍是随包数据 |
| `explain q.sqlite` | 不扣额度，预览下一张票与次选。已有未结票时解释重发同一票的原因 |
| `explain q.sqlite --issue line-break` | 将指定题与首选比较，或指出当前正在等待、已有通过、候选耗尽等。指定题本身排首位时仍展示次选 |
| `next q.sqlite` | 按当前规则预留一份候选并收费。返回 `ticket`、`ordinal`、`candidate`、`issue`、`attempt`、`failed_before`、`initial_score`、`priority` 和 `evidence`。无法再预留时返回空票和原因 |
| `feedback q.sqlite TOKEN pass` | 结算指定票，结果须为 `pass`、`fail` 或 `error`。同票相同反馈可重复，冲突反馈会报错 |
| `status q.sqlite` | 返回总额度、已请求、剩余、待结票号、通过题数、失败和异常次数，以及策略、种子、模型摘要等 |
| `events q.sqlite` | 按请求序号导出每张票及其反馈。未结票 `result` 为 `null`。它是状态审计记录，不能替代原始导入文件或防篡改日志 |

例如首次尝试失败后，`explain` 中 `earlier_round` 表示别的题请求次数较少。`higher` 表示优先值更高，`round_tie` 和 `score_tie` 分别表示轮次相同后按种子选择、优先分相等后按种子选择。`one` 表示只剩这一道可验。`pending` 会重发已预留的票，`waiting` 表示要等另一题结算。`retired` 表示已有一份通过，`drained` 表示该题无剩余候选。整批额度为零或无可用候选时，分别给出 `budget_exhausted` 或 `no_candidates`。预览与真正预留是两次独立事务，并发调用时以 `next` 为准。

## 哪种策略会先验谁

| `--policy` | 题内 | 题间 |
| --- | --- | --- |
| `round-ranked`，默认 | 最高初始分优先 | 已请求次数较少的题优先，同轮按种子 |
| `frontier` | 最高初始分优先 | 先按轮次，同轮按初始分 |
| `round-random` | 按种子打乱 | 先按轮次，同轮按种子 |
| `random` | 打乱所有候选 | 沿打乱后的队列跳过已通过题 |
| `static` | 最高初始分优先 | 比较各题剩余的最高分 |
| `discount` | 同上 | 优先值为初始分乘 \(0.9^f\)，\(f\) 是已知失败次数，0.9 来自随包模型 |
| `shared` | 同上 | 按[共同困难模型](model.md)对失败后的条件分数排序 |

`priority` 为题间比较使用的分数，轮询或随机顺序可为空。`initial_score` 始终保留。`shared` 的解释还给出可通过分支的初始与当前概率质量。它与“这题一定能通过”的概率不同。网页的事后折扣只用于研究对照，没有替换随包 `discount`。

## 中断、并发与异常

- 同题的均值特征在入队时计算，权重随配置写入数据库。导入后追加同题候选会改变此前的相对比较，故只允许追加整组新题。若新题持续到达，轮询会优先照顾尚未请求过的题，旧题重试可能推迟。每题至少一次的保证只适用于固定池、额度不少于题数的轮询。
- 调用 `next` 即扣费。未结票存在时，无论重试、进程中断还是从另一个终端再次调用，返回同一票号。调用方可据此查询外部验证器的既有状态。若任务尚未运行，执行器应使用票号作为幂等键。两名执行者拿着同一票各跑一遍仍会消耗两份外部资源，本库只能避免重复记账。
- 明确通过立即退题。明确失败消耗该候选并计入失败次数。超时或验收环境故障若不能判定，可用 `error` 结算，消耗候选和一次额度，轮次前进，失败次数不变。该决定不可事后改写。若结果仍在传输中，应先保持未结票。
- 数据库写入使用 `BEGIN IMMEDIATE` 事务和唯一索引。创建时在同目录建临时库再用硬链接发布，要求本地文件系统支持硬链接和 SQLite 文件锁。无多机共识、分布式租约或自动超时接管。维护备份时应先停写，保留输入、配置、版本和状态库。票号是关联键，不提供访问控制。

集成代码可直接调用 `patchqueue.live.create/add/reserve/feedback/status/events` 和 `patchqueue.inspect_queue.explain/inspect_queue`。测试见 [test_live.py](../tests/test_live.py) 与 [test_checks.py](../tests/test_checks.py)。
