# 从列对到关联树

工单关联员工有两种含义。创建人和处理人的目标都是 `t_employee.id`，只保留表名会丢失区别。每条边固定列对、角色和唯一侧。加载器聚合所有错误，只有通过验证的 VERIFIED 边才能用于选路。

## 复现

先运行[演示库与快照准备步骤](../../benchmarks/acceptance/README.md)。下列命令都使用当前数据源的最新快照。

```bash
uv run python -m text2sql.graph validate
uv run python -m text2sql.graph candidates
uv run python -m text2sql.graph path t_work_order t_employee
uv run python -m text2sql.graph path t_work_order t_employee --role WORK_ORDER_HANDLER
uv run python -m text2sql.graph check-acceptance
uv run python -m text2sql.graph publish-version --by dev
```

- 第一条路径应返回 `Ambiguous`，明确处理人后首选 `work_order_handler`。自关联默认不参与遍历。
- 复合键按列对匹配。整对等式可以调整顺序，交换等式一侧的列会改变关联条件。
- 从工单到处理记录与状态日志是两支独立扇出。若一张工单有三条处理记录、两条日志，直接拼接会产生六行，单独求和也会重复。沿同一条链的扇出仍有放大风险，`chasm=false` 只表示没有独立分支相乘。
- 一次构建绑定一个快照。相同快照与定义复用版本，`publish-version` 不切换活动 release。STALE 屏蔽返回新图，历史版本保持原样。

演示定义来自 [Spec 04](../specs/04-join-graph.md) 的 15 条合成关系。`fixture-ddl-check` 记录合成库自动核验，依据是实际主键、唯一键和外键。演示定义未声明人工确认。生产关系仍由关联负责人审核，`joins.candidates.yaml` 不会自动合并。

## 延伸阅读

- [NetworkX MultiDiGraph](https://networkx.org/documentation/stable/reference/classes/multidigraph.html) 介绍多重有向边的键和遍历。
- [LinkedIn SQL Bot](https://arxiv.org/abs/2507.14372) 与 [Uber QueryGPT](https://www.uber.com/blog/query-gpt/) 展示业务元数据与历史查询在选表中的作用。此处只从外键生成候选。
