# SQL 校验与安全执行网关 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal** 对编译与兜底 SQL 执行同一策略，在租户只读连接上返回脱敏结果，并为成功和失败保留可追溯审计。

**Architecture** AST、对象、关联、扇出、权限和 LIMIT 构成纯校验入口。内部成本账号在同一实例对当前租户视图执行固定 EXPLAIN，普通读取使用租户账号。结果返回以独立事务审计成功为前提，超时取消完成后才释放连接。

**Tech Stack** Python 3.12、SQLGlot、SQLAlchemy/PyMySQL、FastAPI、PostgreSQL、MySQL 5.7/8.0、pytest。

**Spec** `docs/specs/07-gateway.md`，架构第 10、11、13、16 章，以及 2026-12-21 用户批准的独立成本通道修订。

## Global Constraints

- 角色固定为 `analyst`、`pii_viewer`、`admin`，所有查询绑定 Principal 的租户。
- SECRET 始终拒绝，analyst 在任何位置引用 PII 均拒绝，pii_viewer 和 admin 的可见 PII 必须脱敏。
- `query_timeout_s=10`、`explain_timeout_s=3`、`max_rows=1000`、`max_join_tables=10`、`max_subquery_depth=5`、`max_sql_length=20000`。
- `cost_full_scan_rows=1000000`、`cost_max_rows_product=100000000`，阈值超出时拒绝，filesort 和 temporary 只告警。
- 单数据源每进程 `datasource_max_concurrency=4`，等待槽位最多 2 秒。多实例总额度由部署侧另行控制。
- 租户连接 `pool_size=2`、`max_overflow=2`、`pool_pre_ping=True`、连接超时 5 秒，读超时为查询超时加 2 秒。
- 成本账号与执行账号不同，连接实例和准确 MySQL 版本一致。成本账号在内部具有底层表 SELECT 和租户视图 SELECT、SHOW VIEW。
- 管理员、采集账号和成本账号均不得作为普通租户执行账号的自动回退。
- EXPLAIN 固定为 FORMAT=JSON，禁止 EXPLAIN ANALYZE。
- 审计保存 SQL 与诊断，结果行不进入审计。

## 计划状态与依赖

本计划于 2026-12-21 按现有代码与已批准修订重建，原始简表已被下面的任务和接口替代。Spec 01 提供配置、错误及日志，Spec 02–05 提供固定元数据与实时 STALE，Spec 06 的 SQL 快照是正向语料。当前已存在实现，但每个 checkbox 必须由本轮复核证据勾选，不能倒填历史 TDD。

本次重建和注释修复的任务执行记录在 `docs/plans/2026-12-21-documentation-recovery.md`。

## Review Focus

1. CTE 与基表同名时仍只能限定真实基表。Task 3 使用 `test_cost_binds_only_base_sources`。
2. 输出别名和派生表可能隐藏 PII 排序。Task 2 使用 `test_pii_viewer_constraints`，包含裸列、COUNT、GROUP BY、ORDER BY。
3. 取消线程在归还连接后发送 KILL 会影响后续借用者。Task 4 使用 `test_timeout_kills_own_connection_then_invalidates`。
4. 审计写入失败不能返回已获取结果。Task 5 的集成故障注入检查 AppError 与零返回结果。
5. 成本账号缺失或异实例时不能绕过检查。Task 3 使用 `test_cost_connection_configuration_fails_closed`。

## 文件职责与数据流

| 文件 | 责任 | 下游依赖 |
| --- | --- | --- |
| `security/principals.py` | 不可变身份合约 | API、校验与审计 |
| `security/authentication.py` | Key 创建、验证和禁用 | API 依赖、管理 CLI |
| `api/auth.py` | Bearer 解析与角色依赖 | 后续查询和管理路由 |
| `sql/validator/ast_rules.py` | 单语句、只读、函数、库名和结构上限 | 对象解析 |
| `sql/validator/objects.py` | qualify、基表字段与 STALE | 关联和字段策略 |
| `sql/validator/joins.py` | 列来源、唯一性与 VERIFIED 边 | 扇出分析 |
| `sql/validator/fanout.py` | 聚合粒度与独立明细分支 | 统一入口 |
| `sql/validator/permissions.py` | 敏感字段位置约束与脱敏投影 | 结果处理 |
| `sql/validator/rewrite.py` | 保留较小 LIMIT、预算加一行 | 执行 |
| `sql/validator/pipeline.py` | 顺序调用并生成 ValidatedSql | 成本和执行通道 |
| `execution/cost_checker.py` | 独立账号、租户库绑定、固定 EXPLAIN | 成本拒绝与告警 |
| `execution/explain.py` | JSON 计划解析和阈值 | Gateway |
| `execution/connection_pool.py` | 只读会话、计时取消和连接失效 | 成本与普通执行 |
| `execution/result_masking.py` | 按投影位置脱敏 | Gateway 返回结果 |
| `execution/errors.py` | 分类与安全诊断 | 审计、API 和修复器 |
| `security/audit.py` | 独立事务审计 | Gateway 返回门槛 |
| `execution/gateway.py` | 槽位、成本、执行、脱敏与审计协调 | Spec 08/09 |

### Task 1 身份与配置

**Files**
- `src/text2sql/security/{principals,records,authentication,cli}.py`
- `src/text2sql/api/auth.py`、`core/config.py`
- `migrations/versions/0006_principal.py`
- `tests/integration/security/test_authentication.py`

**Interfaces**
- Consumes `session_scope()` 与调用者持有的 `Session`。
- Produces `Principal(principal_id: int, user_id: str, tenant_id: int, role: Role)`。
- Produces `create_principal(session, *, user_id, tenant_id, role, display_name=None) -> tuple[Principal, str]`、`authenticate(session, key) -> Principal`、`disable_principal(session, user_id) -> None`。

- [ ] Step 1 在 `test_key_identity_and_disable` 中检查 Key 长度 44、身份 tenant_id=1001、非法 Key 401、禁用后 401。
- [ ] Step 2 修改身份行为时先写针对该行为的失败断言，运行 `uv run pytest -m integration -q tests/integration/security/test_authentication.py` 并记录 RED。
- [ ] Step 3 最小实现摘要存储与 active 检查。完整 Key 只在创建事务提交后输出一次。
- [ ] Step 4 运行上述集成命令，预期 PASS，再运行 `tests/integration/test_migrations.py` 验证升级降级和 ORM 一致。
- [ ] Step 5 检查 `uv run python -m text2sql.security principals create --help` 的 user、tenant、role 参数，提交身份模块及迁移。

### Task 2 纯 SQL 策略入口

**Files**
- `src/text2sql/sql/validator/` 中 AST、对象、关联、扇出、权限与 LIMIT 模块。
- `tests/security/test_sql_bypass.py`、`tests/unit/planner/test_planner.py`、`tests/unit/sql/test_ast_rules.py`。

**Interfaces**
- Consumes `ExecutionRequest(sql, principal, bundle, stale, plan_mode, query_id, max_rows)`。
- Produces `validate_sql(req: ExecutionRequest, settings: Settings) -> ValidatedSql`。
- `ValidatedSql` 包含 SQL、基表集合、用到的边 ID、`pii_projections` 输出序号映射。

- [x] Step 1 验证现有 42 条语法绕过测试覆盖写入、系统变量、多语句、系统库、危险函数、锁和可执行注释。
- [ ] Step 2 新增规则时先写拒绝用例及合法邻近用例，观察预期 GatewayError 的 category 和 stage。
- [ ] Step 3 在作用域上解析列来源，列对整体匹配边。聚合派生表仅以真实完整分组列证明唯一。
- [ ] Step 4 扇出中 COUNT DISTINCT 需匹配单列主键，SUM/AVG 需符合末端粒度。PII 保持裸列投影或受允许的单列计数。
- [ ] Step 5 运行 `uv run pytest -q tests/security tests/unit/sql/test_ast_rules.py tests/unit/planner/test_planner.py`。预期正向快照和策略拒绝均 PASS。
- [ ] Step 6 运行 `uv run pytest -q`，提交策略和测试，保留原 SQL AST 不被 LIMIT 改写原地修改的断言。

### Task 3 独立成本检查

**Files**
- `src/text2sql/execution/{cost_checker,explain}.py`、`core/config.py`。
- `src/text2sql/evaluation/synthetic/seed.py`、`.env.example`。
- `tests/unit/planner/test_planner.py`、`tests/unit/sql/test_cost.py`。
- `docs/specs/07-gateway.md`、`docs/architecture.md`。

**Interfaces**
- Consumes `T2S_EXPLAIN_DB_URL`、当前租户 URL、完整策略校验结果。
- Produces `CostChecker.explain(validated: ValidatedSql, req: ExecutionRequest) -> ExplainSummary`。
- Pure helper `tenant_plan_sql(validated, req, schema: str) -> str` 输出固定 EXPLAIN 前缀和租户库限定 SQL。
- `check_cost(summary: ExplainSummary, settings: Settings) -> list[str]` 返回告警或抛 COST_EXCEEDED。

- [ ] Step 1 CTE 用例输入 `WITH w AS (SELECT id FROM t_work_order) SELECT id FROM w`，断言只有 t_work_order 带 `t2s_t1001` 限定，w 不带库名。
- [ ] Step 2 配置拒绝用例分别输入缺失 URL、不同 host、与租户相同 username，全部为 TENANT_NOT_CONFIGURED。
- [ ] Step 3 成本边界再次运行 validate_sql，拒绝伪造 ValidatedSql。成本连接只在受信任内部组件创建。
- [ ] Step 4 运行 `uv run pytest -q tests/unit/planner/test_planner.py tests/unit/sql/test_cost.py`，预期 PASS。
- [ ] Step 5 在本地演示 seed 中创建 `t2s_explain`，底层表只授 SELECT，视图授 SELECT、SHOW VIEW。租户账号继续只获本租户视图 SELECT。
- [ ] Step 6 运行 `set -a && source .env && set +a && uv run pytest -m integration -q tests/integration/evaluation/test_runner.py`。预期两版真实 EXPLAIN 与普通 SELECT 均 PASS，正常路径无 EXPLAIN 桩。
- [ ] Step 7 提交成本通道、配置、演示账号和架构修订，说明底层权限属于内部受信任账号。

### Task 4 执行控制与脱敏

**Files**
- `src/text2sql/execution/{connection_pool,gateway,result_masking}.py`。
- `tests/unit/sql/test_cancellation.py`、`test_masking.py`。
- `tests/integration/evaluation/test_runner.py`。

**Interfaces**
- Consumes 已完成策略与成本检查、当前 Principal 的 tenant_id。
- Produces `TenantPools.run(conn, tenant, timeout, work) -> T`，超时抛 TIMEOUT。
- Produces `mask_rows(rows, pii_projections) -> tuple[tuple[Any, ...], ...]`。

- [x] Step 1 取消用例先验证完成工作不会被迟到 KILL 影响，再验证超时发送 `KILL QUERY 42`，随后连接 invalidate。
- [ ] Step 2 解释并保留 timer.cancel、timer.join、invalidate 的顺序，取消回收不得在池复用后继续进行。
- [ ] Step 3 脱敏断言 PHONE 的 `13800001234` 变为 `138****1234`，EMAIL 的 `alice@example.com` 变为 `a***@example.com`，NULL 保持 NULL，源行不变。
- [ ] Step 4 运行 `uv run pytest -q tests/unit/sql/test_cancellation.py tests/unit/sql/test_masking.py`，预期 PASS。
- [ ] Step 5 两版集成验证预算 2 行返回 row_count=2、truncated=true，并断言手机号列 masked=true，结果包含星号。
- [ ] Step 6 记录仍需验证的真实长查询取消与连接身份，而非用线程模拟测试代替数据库验收。

### Task 5 审计、错误和最终联调

**Files**
- `src/text2sql/security/audit.py`、`execution/errors.py`、`execution/gateway.py`。
- `migrations/versions/0007_query_audit.py`。
- `tests/integration/evaluation/test_runner.py`、`tests/integration/test_migrations.py`。

**Interfaces**
- Consumes 执行请求、action、耗时、ExplainSummary、错误分类和结果元信息。
- Produces `record_audit(req, *, action, elapsed_ms, ...) -> int`，独立事务失败抛 INTERNAL_ERROR。
- Produces `Gateway.check(req) -> CheckResult`、`Gateway.execute(req) -> ExecutionResult`。

- [ ] Step 1 用真实连接完成 CHECK、EXECUTE 后检查 action 集合包含两者。
- [ ] Step 2 明确注入 TIMEOUT、超成本摘要和审计不可写，断言分别拒绝，并且不存在返回的业务结果。
- [ ] Step 3 审计行包含当前 trace_id、release_id、tenant_id、输入 SQL、分类与耗时，结果数据不写入。
- [ ] Step 4 运行 `uv run pytest -q`，再运行 `set -a && source .env && set +a && uv run pytest -m integration -q`，记录实际计数和任何 SKIP。
- [ ] Step 5 运行 ruff、mypy、`uv build --wheel` 与 `git diff --check`，预期全部 exit 0。
- [ ] Step 6 提交联调和文档证据，推送当前功能分支。

## 待补充的验收与已知限制

- 已补齐成功后的迟到回调、取消回调执行中的连接归还竞态，以及两版 MySQL 真实 SLEEP 查询取消、PROCESSLIST 和连接恢复。独立成本账号的 EXPLAIN 等待、取消和连接恢复也已在两版实测。
- 已通过测试路由覆盖生产 FastAPI get_principal、require_role 与错误处理器，包含格式错误、格式正确但未知的 Key、401/403、admin 成功访问和禁用即时生效。Spec 09 仍需在实际产品路由上接入这些依赖。
- §4.12 的 17 个 SQL 类别已进入[双层验收矩阵](2026-12-26-gateway-matrix.md)。自然语言注入归 Spec 08。
- 每进程 Semaphore 不保证跨进程全局并发上限。
- 独立成本账号具有底层只读权限，生产部署必须由运维配置、隔离凭据并控制调用方。

## 状态历史

早期“租户账号 EXPLAIN 视图”在两版返回 1345，补授 SHOW VIEW 仍失败。用户随后批准独立内部成本通道，规格和架构已修订。当前正常路径使用真实 EXPLAIN，只有故障场景注入错误。历史阻塞保留在本节供理解决策，不能作为当前待处理状态。


## 2026-12-21 验收补齐

执行计划见 `2026-12-21-gateway-acceptance.md`。新增 HTTP 真实身份依赖和双版本实际查询取消，补充成功后迟到回调与取消过程所有权回归。内存中禁用 done 标记或 timer.join 的变异分别被测试捕获，恢复后通过。已有实现未修改，本轮为验收覆盖补齐。
