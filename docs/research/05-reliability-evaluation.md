# SQLClaw 可靠性评测与研究基线

- 调研日期为 2026-12-15。原评审基于 `3a4a6f3`，文档整理基于 `9706fd7`。
- **[已核实]** 当前仓库测试夹具可构造零列基表，索引键项的空列名会归一为空串。以下金额示例用内存 SQLite 验证。
- **[未核实]** 真实 MySQL 并发 DDL 行为、论文正文细节及外部模型跑分。资料核对范围见 §2。
- 设计建议见[架构 §24.1](../architecture.md)和 [Spec 03 §4.13](../specs/03-eval.md)，尚未生效。

## 1. 为什么需要多实例评测

**本次小实验**。用两笔各 100 的订单询问总金额，固定问题与三条 SQL，只改变一张明细表。结果来自内存 SQLite，用于展示评测方法。未执行 SQLClaw 编译器和网关。

| 数据世界 | 从订单求和 | 连接明细后求和 | 按金额去重后求和 |
| --- | ---: | ---: | ---: |
| 两笔订单各一行明细 | 200 | 200 | 100 |
| 第一笔增加一行明细 | 200 | 300 | 100 |

第一行会放过错误 JOIN，第二行将它暴露。两笔同金额订单还能排除 SUM(DISTINCT amount) 这类错误修复。先固定预测 SQL 在不同数据上重放，单独测语义正确性，再让 Agent 在各版本重新作答，测系统适应能力。两组成绩分开。

## 2. 论文、公开基准和代码入口

**证据范围**。核对了下列作者或机构的 GitHub 资料和 BIRD 官网源文件。网络无法直接读取 arXiv 正文，论文链接用于原文入口。会议标注来自作者仓库，CheckList 另核对了 ACL 官方公告。没有复跑外部模型、独立审计榜单或核准第三方代码再分发许可。

### 2.1 正式奖项与最新榜单分开看

- [CheckList 论文](https://aclanthology.org/2020.acl-main.442/) · [官方获奖公告](https://github.com/acl-org/acl-2020/blob/gh-pages/_posts/2020-07-08-ACL-2020-best-papers.md) · [代码](https://github.com/marcotcr/checklist)。ACL 2020 Best Paper，通用 NLP 测试方法。可迁移最小功能、输入不变性与方向性测试，例如改写问法不改结果，缩小非负计数的时间范围不应增加计数。
- [DBCopilot](https://arxiv.org/abs/2312.03463) · [代码及获奖记录](https://github.com/tshu-w/DBCopilot)。作者标明 EDBT 2025 Best Research Paper Runner-Up。借鉴把大规模 Schema 路由从生成拆开，单测候选表召回。是亚军，不能称为一等奖。
- [BIRD EX 榜单](https://bird-bench.github.io/) · [2026-12-07 固定源文件](https://github.com/bird-bench/bird-bench.github.io/blob/cef5eb347265fcbc602d8d98513507078893f428/index.html#L1065-L1214)。该快照系统首位 [AskData](https://arxiv.org/abs/2505.19988) Test EX **83.40%**，同一表中 Agentar-Scale-SQL **81.67%**，DeepEye-SQL **78.42%**。三者该列均勾选 Oracle Knowledge。AskData 该行未附代码。榜单行和引用论文可能对应不同迭代，不能把新分数归给早期论文实验。不要与私有工单集直接比较。

### 2.2 建议按此顺序阅读与复现

| 优先对象 | 已核实的材料 | 在 SQLClaw 中借鉴什么 |
| --- | --- | --- |
| [DeepEye-SQL，SIGMOD 2026](https://doi.org/10.1145/3802035) | [代码](https://github.com/HKUSTDial/DeepEye-SQL) · [BIRD 复现说明](https://github.com/HKUSTDial/DeepEye-SQL/blob/master/docs/bird.md)。公开 Dev 预测，README 标明 Test 输出未发布 | 先看分阶段检查、动态样例、执行反馈和可恢复实验。迁移到 IR 规划、编译和结果验证。注意与另一个 DeepEye 系统区分 |
| [Pervasive Annotation Errors，VLDB 2026](https://arxiv.org/abs/2601.08778) | [原作者修订数据](https://github.com/uiuc-kang-lab/text_to_sql_benchmarks)。区分只修 SQL 和同时修题意与证据两种版本 | 最先读的评测论文。为金标准 SQL、题意和口径各建修订记录，量化标签变化对排名的影响 |
| [BIRD-Interact，ICLR 2026 Oral](https://arxiv.org/abs/2510.05318) | [作者仓库](https://github.com/bird-bench/BIRD-Interact) · [BIRD 官方消息](https://bird-bench.github.io/)。包含用户模拟器、环境与多轮交互 | 给 Spec 08、09 引入有预算的澄清实验。只选只读任务，标明子集。Oral 是报告形式 |
| [Distilled Test Suites，EMNLP 2020](https://arxiv.org/abs/2010.02840) | [官方实现](https://github.com/taoyds/test-suite-sql-eval) 中的 exec_eval.py | 迁移多数据库实例判分思想，复用 Spec 03 的 Decimal、顺序和版本约定 |
| [BEAVER](https://arxiv.org/abs/2409.02038) | [企业评测代码](https://github.com/beaverbench/beaver)，包含七种方法、细粒度评测与开销统计 | 给业务域、表关联、表达式等失败分组，和耗时、费用一起分析 |
| [Agentar-Scale-SQL](https://arxiv.org/abs/2509.24403) | [仓库及发布计划](https://github.com/antgroup/Agentar-Scale-SQL)。已公开轻量 Schema 引擎和离线预处理等组件，尚有未勾选组件 | 分开看轻量召回和高预算推理收益。未验证完整榜单复现 |
| [ReFoRCE](https://arxiv.org/abs/2502.00675) | [代码](https://github.com/Snowflake-Labs/ReFoRCE)，表压缩、结果格式约束、列探索 | 先用问题预期的结果粒度、列与单位约束做校验。所有探查仍受权限及成本约束 |
| [Spider 2.0](https://arxiv.org/abs/2411.07763) | [官方仓库与更新日志](https://github.com/xlang-ai/Spider2) | 学习跨文档的企业工作流评测，固定数据和打分器版本。单独报告不同方言和任务类型 |

### 2.3 工程仓库与数据集

- [BIRD Mini-Dev](https://github.com/bird-bench/mini_dev) 的 2026 更新覆盖 MySQL、SQLite、PostgreSQL。适合作为第一套外部只读基线。先确认 MySQL 导出版本与 SQLClaw 5.7/8.0 的兼容性，记录不兼容题和排除原因。
- [LiveSQLBench](https://github.com/bird-bench/livesqlbench) 的 Large-v1 含 18 个数据库、480 个任务和业务规则漂移。优先借鉴规则变更设计。原始任务有不同方言和写操作，不直接用于生产网关。
- [dbt 语义层基准](https://github.com/dbt-labs/dbt-llm-sl-bench) 的 benchmark_questions.ttl 和 run_bench.py 展示如何用同题比较 SQL、语义层和 MCP。运行原项目需要 dbt 环境，可先复用实验设计。
- [SuperSonic](https://github.com/tencentmusic/supersonic) 参考 Chat BI 和 Headless BI 共享语义模型。[WrenAI](https://github.com/Canner/WrenAI) 当前主线看 core，旧聊天产品看 legacy/v1。比较指标定义如何进入检索与编译。
- [M-Schema](https://github.com/XGenerationLab/M-Schema) 适合与现有三级 Schema 摘要按相同 token 预算对比。[NL2SQL360](https://github.com/HKUSTDial/NL2SQL360) 适合对照细粒度评测的分组接口。
