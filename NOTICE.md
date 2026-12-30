# 授权与来源

## 公开测量表

`data/features.csv.gz`、`data/stage1.csv`、`data/stage2.csv` 来自 Serkan Peker 的 [done-claims](https://github.com/speker/done-claims/tree/7513000df8c2c1c105a2e2a91863b5308e1a50ca/projects/done-claims/results)，按 [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) 使用。第一阶段由原作者从 Nebius 的 [SWE-agent-trajectories](https://huggingface.co/datasets/nebius/SWE-agent-trajectories/tree/68195a1450865274106246d0d0296a1d6807b88e) 衍生。三份表内容保持原样，后两份修改了本地文件名。[来源清单](data/ATTRIBUTION.md)列有固定版本、对应文件和 SHA-256，[LICENSE-results](data/LICENSE-results)保留上游授权文字。

`reports/` 的数据、`patchqueue/weights.json`、`patchqueue/reference.json` 及回放页内嵌数据基于上述表，新增了行筛选、固定候选抽取、标识映射、统计建模、验证顺序、对照与重采样结果。这些处理由本项目完成。再次分发相关数据时请保留原作者、来源、许可证链接及变更说明。上游作者未参与本项目的分析或背书。

## 本项目程序与示例

队列、实验程序、网页模板和文档是本项目的独立实现。未复制上游仓库程序、补丁或对话轨迹。`examples/candidates.jsonl` 及单元测试中的小型案例是演示数据。第三方数据许可和文献引用不替代项目源码的许可。此交付未为项目源码另行指定面向公众的开源许可证。
