# Spec 08 兜底通道的决策依据

2026-12-26，基线 `b78aaec`。**[已核实]** 本地检查题目 YAML、Spec 03 汇总代码和 Spec 08 §4.8。**[未核实]** 模型实际作答、线上流量和业务验收。本文记录现有证据，设计决策仍以 [Spec 08 顶部待定项](../specs/08-agent.md) 为准。

## 能回答的问题

在 50 道 DRAFT 题中，有 44 道要求作答，另有澄清、拒绝、弃答各 2 道。要求作答的子集中，43 道标记 EXPRESSIBLE，1 道标记 FALLBACK_EXPECTED。以这 44 题为分母，当前结构化覆盖标注为 97.73%，表达缺口为 2.27%。同一题在两版数据库重复运行不会增加独立题目数。

唯一缺口 [acc_022](../../benchmarks/acceptance/questions/acc_022.yaml) 问本月有处理记录的工单数。一个工单可能对应多条处理记录。计数时必须按工单去重，且只统计存在处理记录的工单。仅在工单表上按创建时间过滤会多算未处理工单，直接对关联结果计行数又会重复计数。受限单表 DSL 也不能直接跨两表判断存在性。在这个案例中，增加经过业务审核的结构化指标值得优先评估。

从仓库根目录复核分母和缺口编号：

```bash
uv run python - <<'PY'
from collections import Counter
from pathlib import Path

import yaml

questions = [yaml.safe_load(p.read_text())
             for p in Path("benchmarks/acceptance/questions").glob("*.yaml")]
answers = [q for q in questions if q["expected_behavior"] == "ANSWER"]
print(len(questions), Counter(q["expected_behavior"] for q in questions))
print(Counter(q["ir_expressibility"] for q in answers))
print([q["id"] for q in answers if q["ir_expressibility"] == "FALLBACK_EXPECTED"])
PY
```

## 尚不能回答的问题

[评测汇总实现](../../src/text2sql/evaluation/metrics.py) 在过滤 SKIPPED 后按实际行为统计。模型可能在可表达的题上误走兜底，也可能对缺口题弃答。三个量需要独立报告分子和分母。

| 指标 | 分子 | 分母 | 现有证据 |
| --- | --- | --- | --- |
| fallback_ratio | 走 FALLBACK_SQL 的实际回答 | 所有实际回答 | 缺 Agent 运行 |
| fallback_accuracy | 兜底回答中执行结果匹配数 | 实际兜底回答数 | 无样本时保持空值 |
| unsupported_false_answer_rate | 应弃答却作答的题数 | 应弃答题数 | 仅两道草稿，单题会改变 50 个百分点 |

Gold IR 直接读取期望 IR，跳过理解、检索和自然语言歧义。用它验证编译器可以发现执行结果偏差，但无法测量模型选择路由的频率。手写 SQL 也不能充当受控兜底候选。

## 方案取舍

1. **仅在隔离评测启用受控兜底**。产品遇到缺口先弃答。能收集路由、准确率和误答证据，代价是产品暂时无法回答这类问题。此方案需要确认产品行为变更。
2. **按当前正文开放受控兜底**。结果标记非认证，禁止导出为样例，表和边受检索范围约束，并经 Gateway 执行与审计。网关能验证访问安全，仍无法判断“本月”修饰工单还是处理记录。
3. **弃答加单表 DSL**。产品表达能力更容易限定，跨表存在性缺口仍需单独处理。要同步修订架构及 Spec 03、06、07、08 的模式与统计约定。

可比实验应固定模型版本、提示词版本、数据指纹、release、租户和 as_of，保留失败与弃答，逐题比较两版 MySQL 的结果。候选只能访问合成数据并通过 Gateway，预期答案不得进入提示词。正式结论还需要独立业务审核。
