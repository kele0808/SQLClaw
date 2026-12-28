# 学习笔记

这里记录实现过程中的重难点讲解

- 这些笔记只用来帮助理解代码，**不是设计依据**。设计以 `docs/architecture.md` 和 `docs/specs/` 为准。
- 每篇对应一个模块或一个概念，文件名用 `NN-主题.md`。
- 代码改了而笔记没跟上时，以代码为准，并顺手更新笔记。

## 目录

| 编号 | 主题 | 对应代码 |
| --- | --- | --- |
| 01 | [基于 PostgreSQL 的任务队列](01-job-queue.md) | `src/text2sql/jobs/queue.py` |
| 02 | [Worker：从队列领任务并执行](02-worker.md) | `src/text2sql/jobs/worker.py` |
| 03 | [从 MySQL 表结构到可查询的元数据目录](03-metadata-catalog.md) | `src/text2sql/metadata/` |
| 04 | [从列对到关联树](04-join-graph.md) | `src/text2sql/graph/` |
| 05 | [从业务口径到可复现的候选版本](05-semantic-releases.md) | `src/text2sql/semantic/`、`src/text2sql/release/` |
| 06 | [查询表示、日历与派生算式](06-query-ir.md) | `src/text2sql/planner/`、`src/text2sql/sql/` |
| 07 | [SQL 网关与执行证据](07-gateway.md) | `src/text2sql/sql/validator/`、`src/text2sql/execution/` |
| 08 | [从问题到澄清](08-agent.md) | `src/text2sql/llm/`、`retrieval/`、`agent/`、`clarify/` |
| 09 | [表改名、重建和权限撤销](09-access-and-evolution.md) | `src/text2sql/security/access.py`、`agent/visibility.py`、`metadata/evolution/` |
| 10 | [多轮修改与追踪](10-conversation.md) | `src/text2sql/conversation/`、`api/routes/` |
| 11 | [从本地环境到第一条可追溯查询](11-delivery.md) | `apps/frontend/`、`deployment/`、`api/routes/releases.py` |
