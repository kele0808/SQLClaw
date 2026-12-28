# 工单验收集

50 题按 [Spec 03 §4.4–4.5](../../docs/specs/03-eval.md) 编写，含 44 道作答题（其中 3 道多轮），另有澄清、拒绝、能力外弃答各 2 道。由 Codex 起草，全部保留 DRAFT。审核人应独立核对意图、口径、双版本执行结果和 IR 可表达性后，通过 PR 填写不同于作者的 `reviewed_by` 并改为 REVIEWED。未经独立复核的基线不能用于正式发布。

1. 新题放在 `questions/acc_NNN.yaml`。文件名必须和 ID 一致。题型配额见 `dataset.QUOTAS`，记录最少必要表，以事实表开头。金标准仅使用可信仓库内的 SQL。不要提交生产数据、用户 SQL 或系统库查询。
2. 以租户视图库为默认库，表名不带库名，无需显式租户过滤。默认两版共用 MySQL 5.7 语法，8.0 专用写法放在 `gold_sql_overrides.mysql80`。追问真值针对最后一轮。
3. 以 2026-06-30 为今天。最近 N 天从今天往前 N−1 天零点至明天零点，左闭右开。本月、本季、今年截至今天，上月、上季、去年取完整自然期间。按指标默认时间列过滤，完成数用完成时间，完成率的分子、分母都按创建时间。
4. 时间桶依次用 `YYYY-MM-DD`、ISO 周 `YYYY-Www`、`YYYY-MM`、`YYYY-Qn`、`YYYY`。比率使用 `分子 / NULLIF(分母, 0)`，保留原精度。
5. 事实表的软删除条件写在 WHERE 中，维度表使用 LEFT JOIN 并在 ON 中排除软删除行。保留匹配不到的 NULL 组。重名实体按编号分组，明细先聚合到指标粒度，标签按组去重。
6. Top-N 保留并列名次，NULL 排序值不参评。仅在要求排序且次序唯一时开启 `order_sensitive`。真值须包含全部要求的维度和指标，列顺序与别名允许不同。
7. `semantic_trap` 题在 notes 中注明错用时间、过滤、粒度或计数的后果。断言只使用固定语法。弃答题注明缺失的事实或语义定义。

## 本地运行

在仓库根目录使用独立 Compose 实例和 `.env.example` 的本地参数。默认对接 MySQL 8.0。`seed` 会重建演示表与视图，仅用于可重置的本地库。已有数据可跳过该命令。集成测试另需显式设置 `T2S_TEST_SEED_DEMO=1`。

```bash
uv run alembic upgrade head
uv run python -m text2sql.evaluation seed --target mysql80
uv run python -m text2sql.metadata sync
uv run python -m text2sql.evaluation validate-dataset
uv run python -m text2sql.metadata release create --by dev
# 将下面的 ID 换成上一步输出的 release_id
uv run python -m text2sql.evaluation run --target mysql80 --predictor gold_sql --release 1
uv run python -m text2sql.evaluation report 1
```

切到 5.7 时同时更换 `T2S_DATASOURCE_ID`、`T2S_BUSINESS_DB_URL`、`T2S_EXPLAIN_DB_URL`、`T2S_TENANT_DB_URLS`、`T2S_EVAL_TENANT_DB_URLS` 和 `--target`，再为该数据源创建独立 release。评测只读账号和指纹连接须指向同一实例。使用 `--questions acc_001,acc_002` 定位回归。worker 的 `evaluation.run` 只接受 predictor、target、release_id、requested_by 四个字段。

在 `reports/eval/<run_id>/` 阅读报告。指纹变动记为 INVALID。单题错误计入分母，后续题继续。多轮题使用 agent 或 gold_ir 运行，gold_sql 会跳过这些题。对照只选数据集和指纹一致的历史，规模曲线还会排除部分题目运行。金标准自比可发现视图库、方言、数据或比对器故障，无法衡量模型能力。

### 参考资料

- [RSL-SQL 论文](https://arxiv.org/abs/2411.00073)讨论严格召回。丢失任意一张必需表都可能让后续 SQL 无法正确作答。
- [Uber QueryGPT 工程博客](https://www.uber.com/blog/query-gpt/)将选表与生成效果分开度量。
- [Spider 评测仓库](https://github.com/taoyds/test-suite-sql-eval)提供执行语义评测参考。本项目另处理重复行、数值容差和明确排序要求。

## 规模实验

在已同步演示库快照的环境中依次运行以下命令。每次将输出的候选 ID 用于同一数据源、同一规模的评测，使用正常候选版本测量 N=0。

```bash
uv run python -m text2sql.evaluation distractors build --count 100 --seed 7
uv run python -m text2sql.evaluation distractors build --count 500 --seed 7
```

例如用 `run --predictor gold_sql --target mysql80 --release 5 --distractors 100` 检查派生版本归属。关系和语义保存在独立快照与 `build/distractors/`，只读连接仍指向原始租户视图。金标准自比没有检索过程，报告中的召回率为空。后续 Agent 基线才能反映选表受到的影响。请错开评测与演示库重建，重建期间指纹不完整会中断评测。
