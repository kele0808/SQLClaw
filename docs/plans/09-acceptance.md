# D7 双版本验收准备

[Spec 09 §4.8](../specs/09-delivery.md)要求分别归档 MySQL 5.7 和 8.0 的正式报告。当前仓库的 50 题均为 DRAFT。题目作者为 Codex，须由其他审核人独立确认。此文件是操作计划，不是验收报告。

## 1. 业务侧逐题复核

使用[题库](../../benchmarks/acceptance/questions/)和[标注说明](../../benchmarks/acceptance/README.md)。建议先独立写出预期口径，再查看 gold_sql，避免把既有 SQL 当作答案依据。遇到分歧时记录题号、业务规则、最小反例、两版执行结果差异和修改理由。只有复核人实际检查后才能填写 reviewed_by 并更新状态。保留原作者信息。

| 题号 | 检查重点 |
| --- | --- |
| 001–007 | 先用日期边界、软删除和空状态构造反例。核对问题中的时间列是否与业务事件对应 |
| 008–016 | 对客户、行业、部门等逐跳检查关联键与缺失行。核对空关联是否应保留 |
| 017–022 | 用一张工单关联两条处理明细检查计数粒度。022 单独检查能力边界，不为提高分数放宽扇出规则 |
| 023–028 | 先分开计算分子和分母，再核对零分母、时间范围与状态筛选 |
| 029–033 | 比较偏移窗口首尾，尤其是跨月、跨年与月末。固定题目 as_of |
| 034–038 | 在最大值并列时确认是否保留并列，避免依赖隐式排序 |
| 039–041 | 检查创建人和处理人等角色使用的连接边，不能只按字段类型选路径 |
| 042–044 | 逐轮复核继承与取消条件，最后一轮结果应包含仍有效的限制 |
| 045–050 | 区分需澄清、禁止请求与能力外弃答。检查实际行为，不能用空结果代替拒绝 |

参考 [IR 表达能力初评](../acceptance/ir-expressibility-2026-12-20.md)，以及 [Semantic Evaluation for Text-to-SQL with Distilled Test Suites](https://aclanthology.org/2020.emnlp-main.29/) 和[配套仓库](https://github.com/taoyds/test-suite-sql-eval)。同一份数据上偶然得到相同结果，并不能证明业务定义等价。

## 2. 两个独立目标

使用隔离演示库。按[操作指南](../learning/11-delivery.md)初始化。分别配置 local_mysql57 和 local_mysql80，检查采集、EXPLAIN、租户执行与评测视图连接均指向同一目标。agent 评测要求租户映射与隔离夹具相符，禁止在生产进程执行。配置经批准的模型，确保两版使用一致的模型、提示词与题集。不要在验收中启用干扰表或题号筛选。

在每个目标的配置下分别执行下列命令，示例为 5.7。8.0 使用 mysql80 和它自己的 release ID。不要把 5.7 的版本号原样复制到 8.0。

```bash
uv run python -m text2sql.metadata sync
uv run python -m text2sql.evaluation validate-dataset
uv run python -m text2sql.release build --by reviewer
uv run python -m text2sql.evaluation run --target mysql57 --predictor agent --release 42
```

检查[阈值](../../benchmarks/acceptance/criteria.yaml)、数据指纹和所有适用题结果。首次运行用于候选门禁。通过后按[发布清单](09-publication.md)执行，发布后对该目标再运行一次完整 agent 评测。检查两个目标各自的运行编号与 verdict，不能用 gold_sql 自比结果替代。

## 3. 归档边界

从 reports/eval/运行编号/report.md 复核指标与失败题，脱敏环境细节，保留必要的 trace_id。正式报告路径为 docs/acceptance/mvp-日期-mysql57.md 与 docs/acceptance/mvp-日期-mysql80.md。两个目标都取得 PASS 才能报告 MVP 验收通过。出现 FAIL 时按错误类别列出待改进题目。遇到 INVALID 或 NOT_EVALUATED 时先解决数据指纹、审核或运行状态问题，不能把这两种状态解释为模型失败。
