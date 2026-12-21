# 确定性查询规划与 MySQL 编译 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal** 将结构化 IR 解析成显式逻辑块，生成可验证的 MySQL 5.7 和 8.0 查询。

**Architecture** 业务定义决定指标与维度路径，规划器解析默认口径和失效依赖。每个锚表和时间口径独立聚合，预聚合控制扇出，生成器合并分组并提供血缘。

**Tech Stack** Python 3.12、uv、pytest、SQLGlot、SQLAlchemy、PostgreSQL、MySQL 5.7/8.0。

**Spec** `docs/specs/06-ir-compiler.md`，优先遵循 `docs/architecture.md` 的已确认修订。

## 计划状态

本文件于 2026-12-21 按当前代码重建，供维护、复核和后续修改执行。代码已存在，以下 checkbox 表示本轮文档复核流程，不能据此声称原实现经过测试先行。当前运行证据集中在 `docs/plans/2026-12-21-documentation-recovery.md`。

## Global Constraints

- Python 3.12，依赖和命令经 uv。代码及注释为英文，工程文档为中文。
- 修改在当前功能分支，提交前运行 ruff、mypy 和完整单元测试。
- 集成验证使用独立 PostgreSQL 测试库和本地 Compose 两版 MySQL。
- seed 会重建合成夹具，仅限允许重建的本地库，必须显式配置测试管理员连接。
- 规格标注为阶段 2 或待确认的建议不自动进入当前实现。

## Review Focus

- SUM 和 AVG 被明细 JOIN 放大。回归由下列任务中的对应测试负责，修改时先写最小失败用例。
- 窗口并列和 NULL 排名差异。回归由下列任务中的对应测试负责，修改时先写最小失败用例。
- 5.7 不支持的 ROW_NUMBER。回归由下列任务中的对应测试负责，修改时先写最小失败用例。
- 缓存跨日期或权限复用。回归由下列任务中的对应测试负责，修改时先写最小失败用例。
- 多个角色别名组合的歧义。回归由下列任务中的对应测试负责，修改时先写最小失败用例。

## 文件职责

| 文件 | 责任 |
| --- | --- |
| `src/text2sql/planner/query_ir.py` | 完整 IR 与结构化哈希 |
| `src/text2sql/planner/ir_edit.py` | 纯函数多轮修改 |
| `src/text2sql/planner/resolution.py` | 路径、过滤、枚举与字段绑定 |
| `src/text2sql/planner/planner.py` | 逻辑块、默认值和错误聚合 |
| `src/text2sql/planner/time_planner.py` | 半开日历窗口及偏移 |
| `src/text2sql/sql/generator/blocks.py` | 锚表聚合和预聚合 |
| `src/text2sql/sql/generator/composition.py` | 空值安全粒度对齐 |
| `src/text2sql/sql/generator/compiler.py` | SQL、血缘、能力自检与缓存 |
| `src/text2sql/evaluation/predictors/gold_ir.py` | 可信 expected_ir 的编译评测 |

## 模块接口

- `plan_query(ir: QueryIR, ctx: CompileContext) -> PlanOutcome`。Planned、PlanFailed 和 Unsupported 区分错误与能力缺口。
- `compile_ir(ir: QueryIR, ctx: CompileContext) -> CompileOutcome`。缓存包含固定版本、完整 IR、日期、限制和 STALE，返回副本。
- `apply_edits(ir: QueryIR, ops: Sequence[IREditOp], *, default_time_range: TimeRange | None = None) -> QueryIR`。不修改旧 IR，清空旧 assumptions 与 clarification。

### Task 1 表示与日期

**Files**

- Modify `src/text2sql/planner/query_ir.py`，以及本任务对应的测试。
- Test `tests/unit/planner/test_query_ir.py`、`tests/unit/planner/test_time.py`。

**Interfaces**

本任务消费上文列出的现有接口。接口签名和返回类别保持一致，行为差异必须在对应测试中体现。交付物为该责任模块与可重跑回归。

- [ ] Step 1 阅读上述测试的断言，确认覆盖 架构示例、未知字段、哈希、月末闰年及半开区间。
- [ ] Step 2 执行基线命令 `uv run pytest -q tests/unit/planner/test_query_ir.py tests/unit/planner/test_time.py`，预期所有适用测试 PASS。失败时先区分测试环境和实现问题。
- [ ] Step 3 对本次需要修改的具体行为先添加最小复现用例，记录测试名、输入、预期错误或返回值。若只维护文档与注释，记录行为未变并跳过新增行为测试。
- [ ] Step 4 运行新用例并观察预期失败，随后仅修改本任务文件，使失败用例 PASS，再运行本任务全部测试。不得将导入错误或测试拼写错误作为有效 RED。
- [ ] Step 5 执行 `uv run pytest -q tests/unit/planner/test_query_ir.py tests/unit/planner/test_time.py`，预期 exit 0。集成测试出现环境缺失的 SKIP 时记录为未验证。
- [ ] Step 6 核对 diff 后提交 `src/text2sql/planner/query_ir.py src/text2sql/planner/time_planner.py` 与本任务测试，提交说明 `fix(06-ir-compiler): <具体行为>`，记录实际 commit ID。

### Task 2 规划与快照

**Files**

- Modify `src/text2sql/planner`，以及本任务对应的测试。
- Test `tests/unit/planner/test_planner.py`、`tests/unit/sql/test_derived.py`。

**Interfaces**

本任务消费上文列出的现有接口。接口签名和返回类别保持一致，行为差异必须在对应测试中体现。交付物为该责任模块与可重跑回归。

- [ ] Step 1 阅读上述测试的断言，确认覆盖 角色歧义、枚举、预聚合、扇出拒绝、结构化算式及双版本快照。
- [ ] Step 2 执行基线命令 `uv run pytest -q tests/unit/planner/test_planner.py tests/unit/sql/test_derived.py`，预期所有适用测试 PASS。失败时先区分测试环境和实现问题。
- [ ] Step 3 对本次需要修改的具体行为先添加最小复现用例，记录测试名、输入、预期错误或返回值。若只维护文档与注释，记录行为未变并跳过新增行为测试。
- [ ] Step 4 运行新用例并观察预期失败，随后仅修改本任务文件，使失败用例 PASS，再运行本任务全部测试。不得将导入错误或测试拼写错误作为有效 RED。
- [ ] Step 5 执行 `uv run pytest -q tests/unit/planner/test_planner.py tests/unit/sql/test_derived.py`，预期 exit 0。集成测试出现环境缺失的 SKIP 时记录为未验证。
- [ ] Step 6 核对 diff 后提交 `src/text2sql/planner src/text2sql/sql/generator` 与本任务测试，提交说明 `fix(06-ir-compiler): <具体行为>`，记录实际 commit ID。

### Task 3 独立执行真值

**Files**

- Modify `src/text2sql/evaluation/predictors/gold_ir.py`，以及本任务对应的测试。
- Test `tests/integration/evaluation/test_runner.py`。

**Interfaces**

本任务消费上文列出的现有接口。接口签名和返回类别保持一致，行为差异必须在对应测试中体现。交付物为该责任模块与可重跑回归。

- [ ] Step 1 阅读上述测试的断言，确认覆盖 43 道可表达题与手写真值一致，高级窗口和嵌套另作独立结果对照。
- [ ] Step 2 执行基线命令 `set -a && source .env && set +a && uv run pytest -m integration -q tests/integration/evaluation/test_runner.py`，预期所有适用测试 PASS。失败时先区分测试环境和实现问题。
- [ ] Step 3 对本次需要修改的具体行为先添加最小复现用例，记录测试名、输入、预期错误或返回值。若只维护文档与注释，记录行为未变并跳过新增行为测试。
- [ ] Step 4 运行新用例并观察预期失败，随后仅修改本任务文件，使失败用例 PASS，再运行本任务全部测试。不得将导入错误或测试拼写错误作为有效 RED。
- [ ] Step 5 执行 `set -a && source .env && set +a && uv run pytest -m integration -q tests/integration/evaluation/test_runner.py`，预期 exit 0。集成测试出现环境缺失的 SKIP 时记录为未验证。
- [ ] Step 6 核对 diff 后提交 `src/text2sql/evaluation/predictors/gold_ir.py tests/integration/evaluation/compiler_checks.py` 与本任务测试，提交说明 `fix(06-ir-compiler): <具体行为>`，记录实际 commit ID。

## 可定位的回归断言

| 测试 | 条件 | 必须断言 |
| --- | --- | --- |
| `test_architecture_samples` | industry 和 industry_yoy JSON | QueryIR 解析并往返序列化，未知字段拒绝 |
| `test_hash_is_structural_and_recursive` | 指标、维度重排，labels 变化，sort 变化 | 前者哈希相同，改变语义顺序或过滤值后哈希不同 |
| `test_calendar` | 闰年、跨年、季度与月末 | 本地 DATETIME 零点、半开区间，2024-03-30 最近一月从 2024-02-29 到 2024-03-31 |
| `test_department_and_status` | 部门未指定角色，状态“已解决” | HANDLER_DEPARTMENT、code 3、DEFAULT_JOIN_ROLE，不修改原始 IR |
| `test_compiler_caches_without_sharing_mutable_ir` | 改动一次返回的 IR | 后续缓存命中仍保留原指标，血缘包含所用字段和边 |
| `test_sql_snapshot` | 8、17、23、29、34 题，两版 MySQL | 快照一致，同时通过 AST、对象、边与扇出校验 |
| `verify_windows_and_nested` | 窗口、分组 Top-N 和嵌套 | 实际结果与独立 Python 分组计算一致 |

快照更新命令为 `uv run pytest tests/unit/planner/test_planner.py --update-snapshots`。更新后必须先检查 diff，再执行结果对照，不能仅因新快照与生成器相同就关闭回归。

## 全局验收

- [ ] `uv run ruff check . && uv run ruff format --check . && uv run mypy` 全部 exit 0。
- [ ] `uv run pytest -q` 全部适用用例 PASS，记录本次实际计数。
- [ ] `set -a && source .env && set +a && uv run pytest -m integration -q` 两版测试均执行，记录跳过原因。
- [ ] `git diff --check` 无问题，计划和代码中的测试名及接口一致。

## 剩余交付与外部依赖

- 第 22 题仍为 FALLBACK_EXPECTED，不能用新增隐式口径伪造 IR 覆盖。
- 快照通过语法与对象检查，安全网关完整正向验证仍应随 Spec 07 扩展。
- 可表达性由开发侧标注，独立评测审核待完成。

## 自审记录

已对照本文件列出的规格章节与实际模块、测试路径检查。文件职责、接口和任务分别承担定位、契约和执行记录。尚未完成的业务审核与跨规格联调显式保留，不以测试计数代替验收。
