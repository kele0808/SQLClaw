# 文档、注释与独立成本通道收尾 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [x]`) syntax for tracking.

**Goal** 将 Spec 03–07 的简略计划恢复为可执行工程文档，解释权限与并发边界，并验证用户已批准的独立 EXPLAIN 通道。

**Architecture** 规格继续规定行为，计划规定文件、接口、测试和交付步骤，学习文档解释运行原理。注释说明局部代码必须维持的约束。现存代码的计划属于维护用重建记录，历史 TDD 证据以实际提交和日志为准。

**Tech Stack** Python 3.12、uv、pytest、SQLGlot、SQLAlchemy、MySQL 5.7.44 / 8.0.46、PostgreSQL。

**Spec** `docs/specs/03-eval.md` 至 `docs/specs/07-gateway.md`，以及用户 2026-12-21 批准的独立成本连接修订。

## Global Constraints

- 在已有 `feat/text2sql-mvp` 分支执行，保留已批准但尚未提交的成本通道改动。
- 使用 `docs/plans/`，中文工程文档，英文代码、注释、标识符与提交说明。
- Python 3.12，经 uv 运行工具。单元测试不依赖数据库，集成测试显式读取 `.env`。
- 注释改动保持行为，行为修复先写失败测试并记录 RED→GREEN。
- 评测题保持 DRAFT，独立业务审核仍由实际审核人完成。
- 成本账号属于受信任内部组件，普通业务读取使用租户账号。

## Review Focus

1. 旧计划中的“待实现”和“阻塞”可能与实际入口矛盾。Task 1 对照提交、代码与测试核实状态。
2. 说明文档可能隐瞒内部成本账号的底层 SELECT 权限。Task 2 明确权限、凭据持有者和调用边界。
3. 定时取消可能在连接复用后杀掉下一位借用者。Task 2 解释 timer.join 与 invalidate，Task 3 重跑取消回归。
4. 文档内命令可能默认重置真实数据。Task 1 写明 seed 仅用于可重建本地夹具，Task 3 使用显式 opt-in 的测试环境。
5. 计划可能把既有测试通过描述成新功能的测试先行。Task 1 标注重建状态，Task 4 检查记录措辞。

---

### Task 1 计划恢复与验收映射

**Files**
- Modify `docs/plans/03-eval.md`、`04-join-graph.md`、`05-semantic.md`、`06-ir-compiler.md`、`07-gateway.md`。
- Create `docs/plans/README.md`。

**Interfaces**
- Consumes 已确认 Spec 03–07、生产模块中的函数签名、现有 `tests/unit` 与 `tests/integration`。
- Produces 每份计划中的目标、文件职责、接口、依赖、任务清单、具体回归、预期结果与剩余验收。

- [x] Step 1 阅读每个 spec 的接口与验收条款，并列出现存测试文件。
- [x] Step 2 对每个模块写清纯函数与持久化事务的边界，明确返回值和错误类别。
- [x] Step 3 用 checkbox 编排测试先行、实现、验证、提交步骤。已有功能标注“维护重建”，未验证项保持未勾选。
- [x] Step 4 检查每份计划中引用的文件实际存在，检查没有将历史通过记录冒充当前运行结果。
- [x] Step 5 提交文档，命令 `git add docs/plans && git commit -m "docs(plans): expand executable plans and acceptance mappings"`。

### Task 2 关键代码注释和运行说明

**Files**
- Modify `src/text2sql/execution/cost_checker.py`、`connection_pool.py`、`gateway.py`、`explain.py`。
- Modify `src/text2sql/sql/validator/joins.py`、`fanout.py`、`permissions.py`、`pipeline.py`。
- Modify `docs/learning/07-gateway.md`。

**Interfaces**
- Consumes `validate_sql(req, settings) -> ValidatedSql`、`CostChecker.explain(validated, req) -> ExplainSummary`、`Gateway.execute(req) -> ExecutionResult`。
- Produces 权限检查顺序、基表/CTE 作用域、唯一性证据、跨期连接、定时取消、审计提交的可定位说明。

- [x] Step 1 阅读函数调用者和对应测试，标出需要解释的约束。
- [x] Step 2 添加模块契约、公共方法 docstring 和局部原因注释，说明错误传播与事务所有权。
- [x] Step 3 在学习文档写清账号权限矩阵、正常流程、拒绝流程和本地配置步骤，链接相关模块。
- [x] Step 4 运行 `uv run ruff check . && uv run ruff format --check . && uv run mypy`。预期全部 exit 0。
- [x] Step 5 检查 `git diff`，确认新增注释与代码一致，提交注释和说明文档。

### Task 3 独立 EXPLAIN 已批准改动的验证

**Files**
- Verify `src/text2sql/execution/cost_checker.py`、`gateway.py`、`core/config.py`。
- Verify `tests/unit/planner/test_planner.py`、`tests/unit/sql/test_cancellation.py`。
- Verify `tests/integration/evaluation/test_runner.py`、`evaluation/synthetic/seed.py`。
- Verify `.env.example`、`docs/specs/07-gateway.md`、`docs/architecture.md`。

**Interfaces**
- Consumes `explain_db_url: SecretStr | None`、租户 URL 和上一步的完整校验结果。
- Produces 真实双版本 EXPLAIN 与普通租户 SELECT 的分离证据、成本失败的审计记录。

- [x] Step 1 运行 `uv run pytest -q tests/unit/planner/test_planner.py tests/unit/sql/test_cancellation.py`。预期全部 PASS，覆盖 CTE 不被库名限定、异实例和相同账号拒绝、取消完成后连接失效。
- [x] Step 2 运行 `set -a && source .env && set +a && uv run pytest -m integration -q tests/integration/evaluation/test_runner.py`。预期 mysql57 与 mysql80 都 PASS，正常路径使用真实成本连接。
- [x] Step 3 核对故障注入只用于 TIMEOUT、COST_EXCEEDED 和审计写入失败。预期不返回业务行。
- [x] Step 4 运行 `uv run pytest -q`、完整集成测试、`uv build --wheel`。记录本次实际计数和日志路径，不能沿用前一轮计数。
- [x] Step 5 提交已验证的成本通道改动，提交说明 `feat(execution): isolate tenant-bound EXPLAIN checks from business reads`。

### Task 4 最终审阅与进度同步

**Files**
- Review 本计划实施范围的完整 diff，原始基线为开始本次文档修复时的 HEAD。
- Modify `docs/plans/README.md` 中本次验收说明。

**Interfaces**
- Consumes Task 1–3 的提交、测试日志和 ledger 决策。
- Produces 经过核对的完成情况、剩余项和验证证据。

- [x] Step 1 对照五条 Review Focus 自审计划，修复遗漏接口和失实进度。
- [x] Step 2 对行为问题先写复现测试，观察预期失败，再最小修复并重跑全套。
- [x] Step 3 核对文档链接和命令、确认无凭据与业务数据进入提交。
- [x] Step 4 执行 `git diff --check`，确认测试 exit 0、构建成功，再提交和推送本分支。

## 自审说明与执行记录

本轮只恢复已批准模块的工程文档并收尾现有成本通道，Spec 08–09 的新功能需各自先写详细计划。Task 1、2 属于文档和注释维护，不新增镜像实现的测试。Task 3 的既有行为测试按当前代码重跑，只有实际发生的新行为修复才记录新的 RED→GREEN。原工作流已获得连续执行授权，执行方式沿用本会话内联方式。


## 本轮完成证据

- 文档路径扫描和计划测试名扫描均无缺失引用。
- `uv run ruff check .`、`uv run ruff format --check .`、`uv run mypy` 均 exit 0，类型检查覆盖 236 个源文件。
- 指定的规划器和取消专项共 34 个测试通过，全量单元测试 419 个通过。
- 全量数据库集成测试 116 个通过，独立重跑 mysql57/mysql80 网关测试 2 个通过，正常路径使用真实 EXPLAIN。
- wheel 构建成功。独立审阅无 Critical/Important 代码问题，三项文档问题已修正。
- 本轮没有新增业务行为修复，不倒填历史 RED→GREEN。新功能后续继续按先失败再实现执行。

执行取舍沿用用户授权的分支与连续内联方式，计划保持在本仓库 `docs/plans/`。技能脚本只有云端资源位置，因此使用本地 ledger 记录，未声称调用了不存在的执行器脚本。网关注释与未提交的成本通道属于同一文件，随成本实现一并提交。
