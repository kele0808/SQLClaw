# 已验证关联图 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal** 以列对和角色表示可信关联，并给规划器提供路径及扇出事实。

**Architecture** YAML 是审核输入，构图时对照固定快照验证证据。NetworkX MultiDiGraph 同时保留正反向和多个角色，存储版本不可变，STALE 过滤产生新图。

**Tech Stack** Python 3.12、uv、pytest、SQLGlot、SQLAlchemy、PostgreSQL、MySQL 5.7/8.0。

**Spec** `docs/specs/04-join-graph.md`，优先遵循 `docs/architecture.md` 的已确认修订。

## 计划状态

本文件于 2026-12-21 按当前代码重建，供维护、复核和后续修改执行。代码已存在，以下 checkbox 表示本轮文档复核流程，不能据此声称原实现经过测试先行。当前运行证据集中在 `docs/plans/2026-12-21-documentation-recovery.md`。

## Global Constraints

- Python 3.12，依赖和命令经 uv。代码及注释为英文，工程文档为中文。
- 修改在当前功能分支，提交前运行 ruff、mypy 和完整单元测试。
- 集成验证使用独立 PostgreSQL 测试库和本地 Compose 两版 MySQL。
- seed 会重建合成夹具，仅限允许重建的本地库，必须显式配置测试管理员连接。
- 规格标注为阶段 2 或待确认的建议不自动进入当前实现。

## Review Focus

- 列顺序只交换一侧。回归由下列任务中的对应测试负责，修改时先写最小失败用例。
- 相同物理表的不同角色。回归由下列任务中的对应测试负责，修改时先写最小失败用例。
- 不完整唯一索引误作证明。回归由下列任务中的对应测试负责，修改时先写最小失败用例。
- 候选边进入线上路径。回归由下列任务中的对应测试负责，修改时先写最小失败用例。
- 失效边仍被缓存引用。回归由下列任务中的对应测试负责，修改时先写最小失败用例。

## 文件职责

| 文件 | 责任 |
| --- | --- |
| `semantic_definitions/ticket_demo/joins.yaml` | 演示库 15 条关联与桥表声明 |
| `src/text2sql/graph/models.py` | 端点、边、遍历方向与列对匹配 |
| `src/text2sql/graph/loader.py` | 结构和引用证据校验 |
| `src/text2sql/graph/candidates.py` | 从快照外键生成 CANDIDATE |
| `src/text2sql/graph/path_finder.py` | 有界路径、树合并与角色歧义 |
| `src/text2sql/graph/cardinality.py` | 独立扇出分支判断 |
| `src/text2sql/graph/store.py` | 规范化哈希和不可变版本 |
| `src/text2sql/graph/cli.py` | validate、path、check-acceptance 与发布版本 |

## 模块接口

- `build_join_graph(defs: JoinDefinitions, snapshot: SchemaSnapshot, *, version_id: int | None = None) -> JoinGraph`。VERIFIED 的错误阻止构图，候选的同类问题仅告警。
- `connect_tables(graph: JoinGraph, root: str, targets: Sequence[str], *, role_hints=(), max_steps=6, max_candidates=5) -> PathResult`。Found、Ambiguous、NotFound 显式区分，不用评分替用户选择不同语义。
- `save_join_graph_version(session: Session, *, datasource_id: str, snapshot_id: int, model_name: str, defs: JoinDefinitions, created_by: str) -> int`。事务由调用者提交，相同内容复用版本。

### Task 1 证据与候选边

**Files**

- Modify `src/text2sql/graph/loader.py`，以及本任务对应的测试。
- Test `tests/unit/graph/test_loader.py`。

**Interfaces**

本任务消费上文列出的现有接口。接口签名和返回类别保持一致，行为差异必须在对应测试中体现。交付物为该责任模块与可重跑回归。

- [ ] Step 1 阅读上述测试的断言，确认覆盖 唯一性证据、类型、列对、重复边和桥表错误。
- [ ] Step 2 执行基线命令 `uv run pytest -q tests/unit/graph/test_loader.py`，预期所有适用测试 PASS。失败时先区分测试环境和实现问题。
- [ ] Step 3 对本次需要修改的具体行为先添加最小复现用例，记录测试名、输入、预期错误或返回值。若只维护文档与注释，记录行为未变并跳过新增行为测试。
- [ ] Step 4 运行新用例并观察预期失败，随后仅修改本任务文件，使失败用例 PASS，再运行本任务全部测试。不得将导入错误或测试拼写错误作为有效 RED。
- [ ] Step 5 执行 `uv run pytest -q tests/unit/graph/test_loader.py`，预期 exit 0。集成测试出现环境缺失的 SKIP 时记录为未验证。
- [ ] Step 6 核对 diff 后提交 `src/text2sql/graph/loader.py src/text2sql/graph/candidates.py` 与本任务测试，提交说明 `fix(04-join-graph): <具体行为>`，记录实际 commit ID。

### Task 2 路径与扇出

**Files**

- Modify `src/text2sql/graph/path_finder.py`，以及本任务对应的测试。
- Test `tests/integration/graph/test_ticket_demo.py`。

**Interfaces**

本任务消费上文列出的现有接口。接口签名和返回类别保持一致，行为差异必须在对应测试中体现。交付物为该责任模块与可重跑回归。

- [ ] Step 1 阅读上述测试的断言，确认覆盖 创建人与处理人歧义、方向、chasm 和 SLA 复合键。
- [ ] Step 2 执行基线命令 `set -a && source .env && set +a && uv run pytest -m integration -q tests/integration/graph/test_ticket_demo.py`，预期所有适用测试 PASS。失败时先区分测试环境和实现问题。
- [ ] Step 3 对本次需要修改的具体行为先添加最小复现用例，记录测试名、输入、预期错误或返回值。若只维护文档与注释，记录行为未变并跳过新增行为测试。
- [ ] Step 4 运行新用例并观察预期失败，随后仅修改本任务文件，使失败用例 PASS，再运行本任务全部测试。不得将导入错误或测试拼写错误作为有效 RED。
- [ ] Step 5 执行 `set -a && source .env && set +a && uv run pytest -m integration -q tests/integration/graph/test_ticket_demo.py`，预期 exit 0。集成测试出现环境缺失的 SKIP 时记录为未验证。
- [ ] Step 6 核对 diff 后提交 `src/text2sql/graph/path_finder.py src/text2sql/graph/cardinality.py` 与本任务测试，提交说明 `fix(04-join-graph): <具体行为>`，记录实际 commit ID。

### Task 3 不可变存储与命令

**Files**

- Modify `src/text2sql/graph/store.py`，以及本任务对应的测试。
- Test `tests/integration/graph/test_ticket_demo.py`、`tests/integration/test_migrations.py`。

**Interfaces**

本任务消费上文列出的现有接口。接口签名和返回类别保持一致，行为差异必须在对应测试中体现。交付物为该责任模块与可重跑回归。

- [ ] Step 1 阅读上述测试的断言，确认覆盖 幂等版本、不可更新以及全部题目可连通。
- [ ] Step 2 执行基线命令 `set -a && source .env && set +a && uv run pytest -m integration -q tests/integration/graph/test_ticket_demo.py tests/integration/test_migrations.py`，预期所有适用测试 PASS。失败时先区分测试环境和实现问题。
- [ ] Step 3 对本次需要修改的具体行为先添加最小复现用例，记录测试名、输入、预期错误或返回值。若只维护文档与注释，记录行为未变并跳过新增行为测试。
- [ ] Step 4 运行新用例并观察预期失败，随后仅修改本任务文件，使失败用例 PASS，再运行本任务全部测试。不得将导入错误或测试拼写错误作为有效 RED。
- [ ] Step 5 执行 `set -a && source .env && set +a && uv run pytest -m integration -q tests/integration/graph/test_ticket_demo.py tests/integration/test_migrations.py`，预期 exit 0。集成测试出现环境缺失的 SKIP 时记录为未验证。
- [ ] Step 6 核对 diff 后提交 `src/text2sql/graph/store.py src/text2sql/graph/cli.py` 与本任务测试，提交说明 `fix(04-join-graph): <具体行为>`，记录实际 commit ID。

## 可定位的回归断言

| 测试 | 条件 | 必须断言 |
| --- | --- | --- |
| `test_invalid_relationship` | VERIFIED 边列缺失、类型冲突、缺唯一性或审核信息 | 抛 JoinGraphLoadError，issues 包含对应 code |
| `test_duplicates_and_bridge` | 重复边和不完整桥表 | 同时包含 DUPLICATE_EDGE、DUPLICATE_ID、BRIDGE_INVALID |
| `test_human_only_uniqueness` | NAME_MATCH 加 HUMAN_CONFIRMED | 可构图，并产生 UNIQUENESS_HUMAN_ONLY 告警 |
| `test_case_and_staleness` | 列大小写变化、标记 handler 列或边失效 | 列对匹配遵循快照规则，旧图不变，新图屏蔽失效边 |
| `test_demo_graph` | 两版实际快照、15 条演示边 | 候选外键数 3，角色歧义和 chasm 明确，版本幂等且不可更新 |

路径枚举不重复经过表，单条路径最多 4 步，每个目标取前 3 条候选路径，总树默认最多 6 步。`department_parent` 的自环只有明确角色提示时参与。重新调权重必须对照语义歧义用例，不能用分数压掉需澄清的角色。

## 全局验收

- [ ] `uv run ruff check . && uv run ruff format --check . && uv run mypy` 全部 exit 0。
- [ ] `uv run pytest -q` 全部适用用例 PASS，记录本次实际计数。
- [ ] `set -a && source .env && set +a && uv run pytest -m integration -q` 两版测试均执行，记录跳过原因。
- [ ] `git diff --check` 无问题，计划和代码中的测试名及接口一致。

## 剩余交付与外部依赖

- fixture-ddl-check 标识合成 DDL 核验来源，真实关联仍需业务负责人确认。
- 自动推断名称、数据包含与历史日志关联属于阶段 2。

## 自审记录

已对照本文件列出的规格章节与实际模块、测试路径检查。文件职责、接口和任务分别承担定位、契约和执行记录。尚未完成的业务审核与跨规格联调显式保留，不以测试计数代替验收。
