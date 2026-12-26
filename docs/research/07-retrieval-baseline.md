# 合成工单库的关键词检索基线

2026-12-26，比较 `30b8a41` 和 `6c860e1`。**[已核实]** 本机 Compose MySQL 5.7、8.0 各一份快照，使用测试生成的 PostgreSQL 租户值索引。**[未核实]** 独立测试集、真实模型、真实业务流量和大规模干扰表下的表现。

## 样本与分母

从 50 道 DRAFT 题筛选 expected_behavior 为 ANSWER 且没有 turns 的 41 题。3 道多轮题需要对话历史，另 6 道预期澄清、拒绝或弃答。每次只给 retrieve 传问题原文、当前版本、租户及元数据会话。只在取回结果后看 required_tables。两版使用同一题集，样本量仍为 41。

命中条件为一道题所需的**全部**表都在指定集合中。前八名用 ranked_tables 的前八项，关联扩展后的集合用 tables。分母是问题数。缺一张表也记为未命中。

| 版本 | 变更前前八名 | 变更后前八名 | 变更后关联扩展 |
| --- | ---: | ---: | ---: |
| MySQL 5.7 | 24/41 | 40/41 | 41/41 |
| MySQL 8.0 | 24/41 | 40/41 | 41/41 |

这是开发题集上的诊断结果。词典修改参考了本轮失败题，不能据此估算新业务上的泛化效果。也没有执行候选 SQL 或计量模型准确率。

## 三种容易混淆的命中

1. “创建人”和“处理人”都指向员工维度。声明同义词提高表召回，具体用哪个外键仍由规划和澄清决定。直接把其中一种路径设置成默认值会改变业务口径。
2. [acc_022](../../benchmarks/acceptance/questions/acc_022.yaml) 的“处理记录”关联到表 t_work_process。问题是在问存在处理记录的工单数量，不能自动绑定处理记录总数。实测两张表都已召回，此题仍然超出既有 IR 表达范围。
3. [acc_021](../../benchmarks/acceptance/questions/acc_021.yaml) 的标签和工单之间必须经过 t_work_order_tag。原始排名没有桥表，扩展后命中。将桥表写回 ranked_tables 会掩盖两个阶段的差异。

## 复现

只在可重建的 Compose 夹具上运行。先分别检出上述两个提交，再运行下面命令。测试会重建演示数据并发布测试版本。若其他集成测试已清空测试库，需要重跑该定向用例。下方使用空 StaleSet 仅适用于刚构建的固定夹具。

```bash
set -a
source .env.example
set +a
export T2S_TEST_SEED_DEMO=1
uv run pytest -m integration tests/integration/semantic/test_release.py -q
T2S_SYSTEM_DB_URL="$T2S_TEST_SYSTEM_DB_URL" uv run python - <<'PY'
from pathlib import Path
import yaml
from text2sql.core.config import get_settings
from text2sql.db.system import session_scope
from text2sql.release.bundle import load_active_bundle
from text2sql.metadata.stale import StaleSet
from text2sql.retrieval.keyword import retrieve

rows = [
    yaml.safe_load(p.read_text())
    for p in sorted(Path("benchmarks/acceptance/questions").glob("*.yaml"))
]
with session_scope() as session:
    for target in ("mysql57", "mysql80"):
        source = get_settings().datasource_id = "semantic_" + target
        bundle = load_active_bundle(session, source)
        misses = []
        expanded = []
        n = 0
        for row in rows:
            if row["expected_behavior"] != "ANSWER" or "turns" in row:
                continue
            result = retrieve(
                row["question"],
                bundle,
                StaleSet(frozenset()),
                tenant_key=str(row["tenant_id"]),
                session=session,
            )
            n += 1
            if not set(row["required_tables"]) <= set(result.ranked_tables[:8]):
                misses.append(row["id"])
            if not set(row["required_tables"]) <= set(result.tables):
                expanded.append(row["id"])
        print(source, bundle.release_id, n, len(misses), misses, expanded)
PY
```

方法依据见 [Spec 08 §4.4](../specs/08-agent.md) 和[大 Schema 调研](01-text2sql-sota.md)。可对照 [RSL-SQL](https://arxiv.org/abs/2411.00073) 的严格召回评测、[CHESS](https://arxiv.org/abs/2405.16755) 的值检索与 [Supersonic](https://github.com/tencentmusic/supersonic) 的语义映射。这里采用已有 PostgreSQL 值索引、确定性词典与已验证关联图。
