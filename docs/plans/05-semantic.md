# 语义模型与候选版本 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal** 用显式指标、维度和字段策略固定口径，并组成可复现的候选 release。

**Architecture** 定义经结构与跨引用校验，绑定同一快照和 Join Graph，再作为不可变版本保存。运行时缓存固定版本，活动指针和失效标记保持实时读取。

**Tech Stack** Python 3.12、uv、pytest、SQLGlot、SQLAlchemy、PostgreSQL、MySQL 5.7/8.0。

**Spec** `docs/specs/05-semantic.md`，优先遵循 `docs/architecture.md` 的已确认修订。

## 计划状态

本文件于 2026-12-21 按当前代码重建，供维护、复核和后续修改执行。代码已存在，以下 checkbox 表示本轮文档复核流程，不能据此声称原实现经过测试先行。当前运行证据集中在 `docs/plans/2026-12-21-documentation-recovery.md`。

## Global Constraints

- Python 3.12，依赖和命令经 uv。代码及注释为英文，工程文档为中文。
- 修改在当前功能分支，提交前运行 ruff、mypy 和完整单元测试。
- 集成验证使用独立 PostgreSQL 测试库和本地 Compose 两版 MySQL。
- seed 会重建合成夹具，仅限允许重建的本地库，必须显式配置测试管理员连接。
- 规格标注为阶段 2 或待确认的建议不自动进入当前实现。

## Review Focus

- 完成数与完成率时间冲突。回归由下列任务中的对应测试负责，修改时先写最小失败用例。
- 同名实体按标签错误合并。回归由下列任务中的对应测试负责，修改时先写最小失败用例。
- 样例依赖实时失效。回归由下列任务中的对应测试负责，修改时先写最小失败用例。
- 公共声明混入租户样本。回归由下列任务中的对应测试负责，修改时先写最小失败用例。
- 构建失败留下半套版本。回归由下列任务中的对应测试负责，修改时先写最小失败用例。

## 文件职责

| 文件 | 责任 |
| --- | --- |
| `semantic_definitions/ticket_demo/model.yaml` | 业务域与数据库绑定 |
| `semantic_definitions/ticket_demo/metrics` | 11 个演示指标及时间口径 |
| `semantic_definitions/ticket_demo/dimensions` | 10 个维度与角色路径 |
| `src/text2sql/semantic/models.py` | YAML 合约 |
| `src/text2sql/semantic/validation.py` | 引用、审核、时间、敏感与租户策略 |
| `src/text2sql/semantic/catalog.py` | 查询、依赖和样例可用性接口 |
| `src/text2sql/release/builder.py` | 原子构建与样例编译检查 |
| `src/text2sql/release/bundle.py` | 固定版本组件包及进程内缓存 |

## 模块接口

- `build_semantic_model(defs: SemanticDefinitions, snapshot: SchemaSnapshot, graph: JoinGraph, *, acceptance=()) -> SemanticModel`。返回前聚合所有 ERROR，不完整审核和时间口径冲突均拒绝。
- `build_candidate_release(session: Session, *, datasource_id: str, semantic_dir: Path, created_by: str, snapshot_id: int | None = None, note: str = "") -> int`。savepoint 内构建组件，任一失败回滚该次构建。
- `load_bundle(session: Session, release_id: int) -> ReleaseBundle`。完整组件才可加载，缓存隔离系统库实例，STALE 不缓存。

### Task 1 定义和状态

**Files**

- Modify `src/text2sql/semantic/models.py`，以及本任务对应的测试。
- Test `tests/unit/semantic/test_validation.py`。

**Interfaces**

本任务消费上文列出的现有接口。接口签名和返回类别保持一致，行为差异必须在对应测试中体现。交付物为该责任模块与可重跑回归。

- [ ] Step 1 阅读上述测试的断言，确认覆盖 比率时间一致、独立审核、扇出显式声明和字段策略。
- [ ] Step 2 执行基线命令 `uv run pytest -q tests/unit/semantic/test_validation.py`，预期所有适用测试 PASS。失败时先区分测试环境和实现问题。
- [ ] Step 3 对本次需要修改的具体行为先添加最小复现用例，记录测试名、输入、预期错误或返回值。若只维护文档与注释，记录行为未变并跳过新增行为测试。
- [ ] Step 4 运行新用例并观察预期失败，随后仅修改本任务文件，使失败用例 PASS，再运行本任务全部测试。不得将导入错误或测试拼写错误作为有效 RED。
- [ ] Step 5 执行 `uv run pytest -q tests/unit/semantic/test_validation.py`，预期 exit 0。集成测试出现环境缺失的 SKIP 时记录为未验证。
- [ ] Step 6 核对 diff 后提交 `src/text2sql/semantic/models.py src/text2sql/semantic/validation.py` 与本任务测试，提交说明 `fix(05-semantic): <具体行为>`，记录实际 commit ID。

### Task 2 审核基线

**Files**

- Modify `src/text2sql/semantic/review.py`，以及本任务对应的测试。
- Test `tests/unit/semantic/test_review.py`。

**Interfaces**

本任务消费上文列出的现有接口。接口签名和返回类别保持一致，行为差异必须在对应测试中体现。交付物为该责任模块与可重跑回归。

- [ ] Step 1 阅读上述测试的断言，确认覆盖 改动 VERIFIED 内容后沿用旧审核日期失败。
- [ ] Step 2 执行基线命令 `uv run pytest -q tests/unit/semantic/test_review.py`，预期所有适用测试 PASS。失败时先区分测试环境和实现问题。
- [ ] Step 3 对本次需要修改的具体行为先添加最小复现用例，记录测试名、输入、预期错误或返回值。若只维护文档与注释，记录行为未变并跳过新增行为测试。
- [ ] Step 4 运行新用例并观察预期失败，随后仅修改本任务文件，使失败用例 PASS，再运行本任务全部测试。不得将导入错误或测试拼写错误作为有效 RED。
- [ ] Step 5 执行 `uv run pytest -q tests/unit/semantic/test_review.py`，预期 exit 0。集成测试出现环境缺失的 SKIP 时记录为未验证。
- [ ] Step 6 核对 diff 后提交 `src/text2sql/semantic/review.py` 与本任务测试，提交说明 `fix(05-semantic): <具体行为>`，记录实际 commit ID。

### Task 3 构建和缓存

**Files**

- Modify `src/text2sql/release/builder.py`，以及本任务对应的测试。
- Test `tests/integration/semantic/test_release.py`。

**Interfaces**

本任务消费上文列出的现有接口。接口签名和返回类别保持一致，行为差异必须在对应测试中体现。交付物为该责任模块与可重跑回归。

- [ ] Step 1 阅读上述测试的断言，确认覆盖 两个数据库版本、组件复用、缓存命中、失败回滚。
- [ ] Step 2 执行基线命令 `set -a && source .env && set +a && uv run pytest -m integration -q tests/integration/semantic/test_release.py`，预期所有适用测试 PASS。失败时先区分测试环境和实现问题。
- [ ] Step 3 对本次需要修改的具体行为先添加最小复现用例，记录测试名、输入、预期错误或返回值。若只维护文档与注释，记录行为未变并跳过新增行为测试。
- [ ] Step 4 运行新用例并观察预期失败，随后仅修改本任务文件，使失败用例 PASS，再运行本任务全部测试。不得将导入错误或测试拼写错误作为有效 RED。
- [ ] Step 5 执行 `set -a && source .env && set +a && uv run pytest -m integration -q tests/integration/semantic/test_release.py`，预期 exit 0。集成测试出现环境缺失的 SKIP 时记录为未验证。
- [ ] Step 6 核对 diff 后提交 `src/text2sql/release/builder.py src/text2sql/release/bundle.py` 与本任务测试，提交说明 `fix(05-semantic): <具体行为>`，记录实际 commit ID。

### Task 4 声明值

**Files**

- Modify `src/text2sql/metadata/catalog/value_store.py`，以及本任务对应的测试。
- Test `tests/integration/metadata/test_value_store.py`、`tests/integration/semantic/test_release.py`。

**Interfaces**

本任务消费上文列出的现有接口。接口签名和返回类别保持一致，行为差异必须在对应测试中体现。交付物为该责任模块与可重跑回归。

- [ ] Step 1 阅读上述测试的断言，确认覆盖 公共声明可跨租户，普通采集值保持租户隔离且不扫声明列。
- [ ] Step 2 执行基线命令 `set -a && source .env && set +a && uv run pytest -m integration -q tests/integration/metadata/test_value_store.py tests/integration/semantic/test_release.py`，预期所有适用测试 PASS。失败时先区分测试环境和实现问题。
- [ ] Step 3 对本次需要修改的具体行为先添加最小复现用例，记录测试名、输入、预期错误或返回值。若只维护文档与注释，记录行为未变并跳过新增行为测试。
- [ ] Step 4 运行新用例并观察预期失败，随后仅修改本任务文件，使失败用例 PASS，再运行本任务全部测试。不得将导入错误或测试拼写错误作为有效 RED。
- [ ] Step 5 执行 `set -a && source .env && set +a && uv run pytest -m integration -q tests/integration/metadata/test_value_store.py tests/integration/semantic/test_release.py`，预期 exit 0。集成测试出现环境缺失的 SKIP 时记录为未验证。
- [ ] Step 6 核对 diff 后提交 `src/text2sql/metadata/catalog/value_store.py src/text2sql/metadata/jobs.py` 与本任务测试，提交说明 `fix(05-semantic): <具体行为>`，记录实际 commit ID。

## 可定位的回归断言

| 测试 | 条件 | 必须断言 |
| --- | --- | --- |
| `test_contract` | 演示模型 | 11 个指标、10 个维度，部门默认 HANDLER_DEPARTMENT，员工无默认 |
| `test_bad_reference` | 比率分子从创建时间换为完成时间 | RATIO_TIME_MISMATCH，不能运行时自动选时间字段 |
| `test_column_policy` | tenant_key 缺失、PII 加 value_index、非法声明值 | TENANT_KEY_MISSING、VALUE_INDEX_SENSITIVE 或 DECLARED_VALUES_INVALID |
| `test_live_dependencies` | 样例路径边 STALE、指标 DEPRECATED | 对应样例立即不可用，其他样例继续可用 |
| `test_changed_filter_requires_new_review` | 修改 VERIFIED filters，沿用审核日期 | stale_reviews 非空，更新日期后可通过 |
| `test_bundle` | 两次构建同内容、缓存加载、构建失败 | 组件版本复用但 release ID 不同，缓存不访问数据库，失败不生成 release |

公共声明值以 `is_declared` 记录来源，普通无租户编号的采样值不能因此跨租户可见。此约束在 `test_declarations_are_shared_but_unscoped_samples_are_not` 中验证。

## 全局验收

- [ ] `uv run ruff check . && uv run ruff format --check . && uv run mypy` 全部 exit 0。
- [ ] `uv run pytest -q` 全部适用用例 PASS，记录本次实际计数。
- [ ] `set -a && source .env && set +a && uv run pytest -m integration -q` 两版测试均执行，记录跳过原因。
- [ ] `git diff --check` 无问题，计划和代码中的测试名及接口一致。

## 剩余交付与外部依赖

- 演示 owner/reviewer 为规格指定的合成角色，不代表生产业务审核。
- 不少于 15 个已审核问答样例由 Spec 08 提供，目前不虚构样例审核。
- 生产敏感字段分类与可出境字段需真实负责人给出。

## 自审记录

已对照本文件列出的规格章节与实际模块、测试路径检查。文件职责、接口和任务分别承担定位、契约和执行记录。尚未完成的业务审核与跨规格联调显式保留，不以测试计数代替验收。
