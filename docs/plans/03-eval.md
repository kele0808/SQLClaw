# 工单夹具与离线评测 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal** 将固定工单数据、草稿验收题和结果语义比对组成可复现的离线评测流程。

**Architecture** 生成器与比较器使用纯函数，租户账号执行可信仓库内的金标准 SQL。评测记录在 PostgreSQL 中持久化，指纹在运行前后分别校验。正式判定要求 50 题均经过独立审核。

**Tech Stack** Python 3.12、uv、pytest、SQLGlot、SQLAlchemy、PostgreSQL、MySQL 5.7/8.0。

**Spec** `docs/specs/03-eval.md`，优先遵循 `docs/architecture.md` 的已确认修订。

## 计划状态

本文件于 2026-12-21 按当前代码重建，供维护、复核和后续修改执行。代码已存在，以下 checkbox 表示本轮文档复核流程，不能据此声称原实现经过测试先行。当前运行证据集中在 `docs/plans/2026-12-21-documentation-recovery.md`。

## Global Constraints

- Python 3.12，依赖和命令经 uv。代码及注释为英文，工程文档为中文。
- 修改在当前功能分支，提交前运行 ruff、mypy 和完整单元测试。
- 集成验证使用独立 PostgreSQL 测试库和本地 Compose 两版 MySQL。
- seed 会重建合成夹具，仅限允许重建的本地库，必须显式配置测试管理员连接。
- 规格标注为阶段 2 或待确认的建议不自动进入当前实现。

## Review Focus

- 相同值列导致映射组合过多。回归由下列任务中的对应测试负责，修改时先写最小失败用例。
- 不同 SQL 返回同样重复行。回归由下列任务中的对应测试负责，修改时先写最小失败用例。
- 跨实例 release 归属错误。回归由下列任务中的对应测试负责，修改时先写最小失败用例。
- 数据重建与评测并发。回归由下列任务中的对应测试负责，修改时先写最小失败用例。
- 部分题目运行污染规模曲线。回归由下列任务中的对应测试负责，修改时先写最小失败用例。

## 文件职责

| 文件 | 责任 |
| --- | --- |
| `src/text2sql/evaluation/synthetic/generator.py` | 固定种子生成 13 张表的合成数据 |
| `src/text2sql/evaluation/synthetic/seed.py` | 可重建本地库、租户视图与只读账号 |
| `src/text2sql/evaluation/dataset.py` | 题目结构、SQL 格式与题型配额 |
| `src/text2sql/evaluation/comparison.py` | 列映射、行多重集、数值容差与扇出放大 |
| `src/text2sql/evaluation/runner.py` | 绑定 release、执行、逐题容错与指纹保护 |
| `src/text2sql/evaluation/metrics.py` | 统计适用分母及正式验收门槛 |
| `src/text2sql/evaluation/report.py` | 可比历史与规模曲线 |
| `src/text2sql/evaluation/distractors.py` | 隔离的元数据规模夹具 |

## 模块接口

- `load_dataset(root: Path, *, tables: Collection[str], allow_partial: bool = False) -> Dataset`。不读取业务数据，未知表、错误题型与虚假独立审核均拒绝。
- `compare_results(gold: ResultSet, pred: ResultSet, opts: CompareOptions) -> CompareResult`。保留重复行，列名和 SQL 字符串不作为准确率标准。
- `run(*, target: Target, release_id: int | None, ...) -> EvalRun`。结果行不进入持久化报告，单题失败继续，指纹变化使运行 INVALID。

### Task 1 夹具与题集

**Files**

- Modify `src/text2sql/evaluation/synthetic`，以及本任务对应的测试。
- Test `tests/unit/evaluation/test_generator.py`、`tests/unit/evaluation/test_dataset.py`。

**Interfaces**

本任务消费上文列出的现有接口。接口签名和返回类别保持一致，行为差异必须在对应测试中体现。交付物为该责任模块与可重跑回归。

- [ ] Step 1 阅读上述测试的断言，确认覆盖 生成稳定性、题型配额和拒绝不安全 SQL。
- [ ] Step 2 执行基线命令 `uv run pytest -q tests/unit/evaluation/test_generator.py tests/unit/evaluation/test_dataset.py`，预期所有适用测试 PASS。失败时先区分测试环境和实现问题。
- [ ] Step 3 对本次需要修改的具体行为先添加最小复现用例，记录测试名、输入、预期错误或返回值。若只维护文档与注释，记录行为未变并跳过新增行为测试。
- [ ] Step 4 运行新用例并观察预期失败，随后仅修改本任务文件，使失败用例 PASS，再运行本任务全部测试。不得将导入错误或测试拼写错误作为有效 RED。
- [ ] Step 5 执行 `uv run pytest -q tests/unit/evaluation/test_generator.py tests/unit/evaluation/test_dataset.py`，预期 exit 0。集成测试出现环境缺失的 SKIP 时记录为未验证。
- [ ] Step 6 核对 diff 后提交 `src/text2sql/evaluation/synthetic src/text2sql/evaluation/dataset.py` 与本任务测试，提交说明 `fix(03-eval): <具体行为>`，记录实际 commit ID。

### Task 2 结果比较和判定

**Files**

- Modify `src/text2sql/evaluation/comparison.py`，以及本任务对应的测试。
- Test `tests/unit/evaluation/test_comparison.py`、`tests/unit/evaluation/test_metrics.py`。

**Interfaces**

本任务消费上文列出的现有接口。接口签名和返回类别保持一致，行为差异必须在对应测试中体现。交付物为该责任模块与可重跑回归。

- [ ] Step 1 阅读上述测试的断言，确认覆盖 重复行、Decimal 精度、NULL、列重排、各门槛独立生效。
- [ ] Step 2 执行基线命令 `uv run pytest -q tests/unit/evaluation/test_comparison.py tests/unit/evaluation/test_metrics.py`，预期所有适用测试 PASS。失败时先区分测试环境和实现问题。
- [ ] Step 3 对本次需要修改的具体行为先添加最小复现用例，记录测试名、输入、预期错误或返回值。若只维护文档与注释，记录行为未变并跳过新增行为测试。
- [ ] Step 4 运行新用例并观察预期失败，随后仅修改本任务文件，使失败用例 PASS，再运行本任务全部测试。不得将导入错误或测试拼写错误作为有效 RED。
- [ ] Step 5 执行 `uv run pytest -q tests/unit/evaluation/test_comparison.py tests/unit/evaluation/test_metrics.py`，预期 exit 0。集成测试出现环境缺失的 SKIP 时记录为未验证。
- [ ] Step 6 核对 diff 后提交 `src/text2sql/evaluation/comparison.py src/text2sql/evaluation/metrics.py` 与本任务测试，提交说明 `fix(03-eval): <具体行为>`，记录实际 commit ID。

### Task 3 持久化和运行

**Files**

- Modify `src/text2sql/evaluation/runner.py`，以及本任务对应的测试。
- Test `tests/integration/evaluation/test_runner.py`。

**Interfaces**

本任务消费上文列出的现有接口。接口签名和返回类别保持一致，行为差异必须在对应测试中体现。交付物为该责任模块与可重跑回归。

- [ ] Step 1 阅读上述测试的断言，确认覆盖 两版结果一致、单题失败不中断、指纹变化无 PASS。
- [ ] Step 2 执行基线命令 `set -a && source .env && set +a && uv run pytest -m integration -q tests/integration/evaluation/test_runner.py`，预期所有适用测试 PASS。失败时先区分测试环境和实现问题。
- [ ] Step 3 对本次需要修改的具体行为先添加最小复现用例，记录测试名、输入、预期错误或返回值。若只维护文档与注释，记录行为未变并跳过新增行为测试。
- [ ] Step 4 运行新用例并观察预期失败，随后仅修改本任务文件，使失败用例 PASS，再运行本任务全部测试。不得将导入错误或测试拼写错误作为有效 RED。
- [ ] Step 5 执行 `set -a && source .env && set +a && uv run pytest -m integration -q tests/integration/evaluation/test_runner.py`，预期 exit 0。集成测试出现环境缺失的 SKIP 时记录为未验证。
- [ ] Step 6 核对 diff 后提交 `src/text2sql/evaluation/runner.py src/text2sql/evaluation/report.py` 与本任务测试，提交说明 `fix(03-eval): <具体行为>`，记录实际 commit ID。

### Task 4 规模夹具

**Files**

- Modify `src/text2sql/evaluation/distractors.py`，以及本任务对应的测试。
- Test `tests/unit/evaluation/test_distractors.py`、`tests/integration/evaluation/test_distractors.py`。

**Interfaces**

本任务消费上文列出的现有接口。接口签名和返回类别保持一致，行为差异必须在对应测试中体现。交付物为该责任模块与可重跑回归。

- [ ] Step 1 阅读上述测试的断言，确认覆盖 N=100/500 的配比和派生数据源归属。
- [ ] Step 2 执行基线命令 `uv run pytest -q tests/unit/evaluation/test_distractors.py && set -a && source .env && set +a && uv run pytest -m integration -q tests/integration/evaluation/test_distractors.py`，预期所有适用测试 PASS。失败时先区分测试环境和实现问题。
- [ ] Step 3 对本次需要修改的具体行为先添加最小复现用例，记录测试名、输入、预期错误或返回值。若只维护文档与注释，记录行为未变并跳过新增行为测试。
- [ ] Step 4 运行新用例并观察预期失败，随后仅修改本任务文件，使失败用例 PASS，再运行本任务全部测试。不得将导入错误或测试拼写错误作为有效 RED。
- [ ] Step 5 执行 `uv run pytest -q tests/unit/evaluation/test_distractors.py && set -a && source .env && set +a && uv run pytest -m integration -q tests/integration/evaluation/test_distractors.py`，预期 exit 0。集成测试出现环境缺失的 SKIP 时记录为未验证。
- [ ] Step 6 核对 diff 后提交 `src/text2sql/evaluation/distractors.py` 与本任务测试，提交说明 `fix(03-eval): <具体行为>`，记录实际 commit ID。

## 可定位的回归断言

| 测试 | 输入或条件 | 必须断言 |
| --- | --- | --- |
| `test_repeatable_and_consistent` | 相同生成配置 | 两次数据相同，时间和引用关系一致 |
| `test_filename_table_and_quota` | ID/文件名不匹配、未知表、题型配额变化 | load_dataset 拒绝，不能静默减少题目 |
| `test_scalars` | `2**60` 与 `2**60 + 1`、Decimal 与 float | 大整数不误判相等，Decimal 精度及 float 容差按规格处理 |
| `test_multisets_alignment_and_inflation` | 列映射 `(2, 0)`、重复行、数字放大 | 列可重排、重复次数保留、ORDER 和 inflated 明确区分 |
| `test_gates_are_independent` | 每个阈值逐项不满足、49 题已审、INVALID | 任一条件不足均不能 PASS |
| `test_gold_roundtrip_and_changed_fingerprint` | 两版数据库、不同的首尾指纹 | COMPLETED 与 INVALID 区分，gold_ir 43 题比对通过 |
| `test_scale_fixture` | N=100/500，seed=7 | 相同种子相同结果，20/40/40 配比，表族识别成立 |

## 全局验收

- [ ] `uv run ruff check . && uv run ruff format --check . && uv run mypy` 全部 exit 0。
- [ ] `uv run pytest -q` 全部适用用例 PASS，记录本次实际计数。
- [ ] `set -a && source .env && set +a && uv run pytest -m integration -q` 两版测试均执行，记录跳过原因。
- [ ] `git diff --check` 无问题，计划和代码中的测试名及接口一致。

## 剩余交付与外部依赖

- DRAFT 草稿独立审核尚未完成，金标准自比与 gold_ir 结果不构成业务正式验收。
- 多轮 gold_ir 使用最终 IR，真实对话交付由 Spec 09 验证。
- 规模实验的干扰表只存在于元数据，不能推断真实企业库的实际准确率。

## 自审记录

已对照本文件列出的规格章节与实际模块、测试路径检查。文件职责、接口和任务分别承担定位、契约和执行记录。尚未完成的业务审核与跨规格联调显式保留，不以测试计数代替验收。
