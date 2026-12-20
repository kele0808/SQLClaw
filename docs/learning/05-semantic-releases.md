# 从业务口径到可复现的候选版本

一个查询用到的表结构、关联路径和业务定义必须来自同一次构建。语义层将 [ticket_demo](../../semantic_definitions/ticket_demo/) 的定义绑定到指定快照和图，验证后存入不可变版本。读者通过 release ID 取回这三个组件。

## 先核对口径

- `completed_work_order_count` 用完成时间。若 1 月创建的工单在 2 月完成，2 月的完成数会包含它。
- `created_completed_work_order_count` 按创建时间统计当前已完成的工单。上例会进入 1 月完成率的分子。把第一个指标直接用作分子会触发 `RATIO_TIME_MISMATCH`。
- `avg_process_duration` 按工单先求处理记录的合计，再在工单粒度上取平均。若两张工单分别处理了 10 秒、20 秒和 30 秒，第一张只有一条记录，工单平均为 30 秒。直接对三条记录取平均会得到 20 秒。
- 部门默认按处理人的部门统计。员工没有默认角色，创建人与处理人必须区分。定义的所有路径都进入依赖集，标记失效的边会让引用它的样例退出检索。

演示定义的 `demo-definer` 和 `demo-reviewer` 是 [Spec 05 §4.5](../specs/05-semantic.md) 指定的合成角色。真实模型需要负责人和独立审核人。修改 VERIFIED 定义后要更新审核日期，CLI 对照基线逐对象检查。

## 本地构建

先按[验收集说明](../../benchmarks/acceptance/README.md)准备合成库、迁移和元数据快照。切换 MySQL 版本时记得一并切换数据源和租户连接。

```bash
uv run python -m text2sql.semantic validate
uv run python -m text2sql.semantic stats
uv run python -m text2sql.semantic show dimension department
uv run python -m text2sql.semantic examples --all
uv run python -m text2sql.semantic check-pr --base origin/main
uv run python -m text2sql.semantic value-index-args
uv run python -m text2sql.release build --by dev --note "ticket demo"
```

同样的输入会复用图和语义版本，每次构建产生独立的 CANDIDATE 记录。失败时回滚整个构建。使用 `release show ID` 查看组件。只有显式执行开发环境的 `release activate ID --by dev --reason TEXT` 才切换指针。生产环境禁用这个入口。

进程最多缓存 8 个不可变组件包。每次读取活动指针和 STALE 标记都查询系统库。只含快照的历史版本无法加载完整的组件包，会返回 `RELEASE_INCOMPLETE`。

## 声明值与隐私

值索引使用当前活动语义版本的字段排除规则。活动版本与最新快照相符时，已声明的公共枚举值无需查询业务列。只在列注解中声明跨租户通用值。系统使用独立的 `is_declared` 标记区分声明和普通采集值，常规租户样本继续按租户隔离，PII、SECRET 和租户键不可声明或强制纳入索引。没有语义版本的旧数据源沿用元数据规则。

## 延伸阅读

- [Uber QueryGPT](https://www.uber.com/blog/query-gpt/) 介绍按业务域缩小检索范围。
- [DAIL-SQL](https://arxiv.org/abs/2308.15363) 研究样例选择对准确率的影响。
- [WrenAI](https://github.com/Canner/WrenAI) 展示共享语义模型与问答样例的工程实现。SQLClaw 的样例保留 IR 引用，执行前依据当前版本检查依赖。
