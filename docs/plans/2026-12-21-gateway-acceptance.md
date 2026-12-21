# 网关取消和 HTTP 身份验收 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [x]`) syntax for tracking.

**Goal** 为 Spec 07 已有实现补齐真实数据库取消和 HTTP 身份依赖验收。

**Architecture** 用可重建 Compose 夹具验证租户账号取消自己连接上的慢操作，再通过管理员只读 PROCESSLIST 断言没有残留查询。HTTP 测试注册仅用于测试的受保护路由，调用生产 get_principal、require_role 和错误处理器，Key 从实际 PostgreSQL 事务创建并在测试后清理。

**Tech Stack** Python 3.12、uv、pytest、FastAPI TestClient、SQLAlchemy、MySQL 5.7/8.0、PostgreSQL。

**Spec** `docs/specs/07-gateway.md` §4.2、4.8、验收 6、10。

## Global Constraints

- 使用当前功能分支，保持只读租户账号与独立成本账号隔离。
- 真实取消测试只在本地合成测试实例执行，SLEEP 为测试内部已知语句，不经过用户 SQL 入口。
- 补充现有行为验收的用例若立即通过，记录为覆盖补齐。只有发现并修复行为缺陷时才记录 RED→GREEN。
- API Key 不写入测试日志，测试身份事务提交后才能供 HTTP 请求使用。

## Review Focus

- 超时后连接失效，后续连接可执行 SELECT 1。
- PROCESSLIST 只观察被取消的连接 ID，不影响同实例其他查询。
- HTTP 缺失或错误 Bearer 返回 401，非管理员访问管理依赖返回 403。
- Key 禁用后的下一次请求必须立刻 401。
- 成功操作的取消计时器不能在连接归还后继续触发。

### Task 1 HTTP 入口

**Files** Create `tests/integration/security/test_http_auth.py`。

**Interfaces** 消费 `create_principal`、`disable_principal`、`get_principal`、`require_role`；验证实际 HTTP 状态与响应身份。

- [x] Step 1 写测试，创建 analyst 和 admin 身份，分别请求测试读路由和管理路由。
- [x] Step 2 运行 `set -a && source .env && set +a && uv run pytest -m integration -q tests/integration/security/test_http_auth.py`。预期缺失/错误 Key 401、analyst 管理访问 403、admin 200、禁用后 401。
- [x] Step 3 如果失败，先记录具体断言与原因，再最小修复生产依赖并验证。
- [x] Step 4 删除本测试创建的身份，保持其他测试数据，提交用例。

### Task 2 双版本真实取消

**Files** Create `tests/integration/security/test_query_cancellation.py`；Verify `src/text2sql/execution/connection_pool.py`。

**Interfaces** `TenantPools.run(conn, tenant, timeout, work) -> T`，超时抛 GatewayError TIMEOUT。

- [x] Step 1 在每个 MySQL 版本执行租户账号内部 SLEEP(5)，取消预算 1 秒，服务端预算 10 秒。
- [x] Step 2 断言 TIMEOUT、连接 invalidated，管理员 SHOW FULL PROCESSLIST 中相同连接 ID 不再执行 Query。
- [x] Step 3 新租户连接 SELECT 1 成功，取消连接身份由租户 URL 提供。
- [x] Step 4 运行 `set -a && source .env && set +a && uv run pytest -m integration -q tests/integration/security/test_query_cancellation.py`，预期两版 PASS。

### Task 3 成功完成与收尾

**Files** Modify `tests/unit/sql/test_cancellation.py`；Modify `docs/plans/07-gateway.md`。

- [x] Step 1 使用可控计时器在快速成功操作返回后主动触发取消回调，验证没有 KILL、原连接未失效。
- [x] Step 2 运行 `uv run pytest -q tests/unit/sql/test_cancellation.py`，预期全部 PASS。
- [x] Step 3 运行 ruff、mypy、完整单元测试和集成测试，记录实际结果。
- [x] Step 4 更新计划中对应待验收项，保持仍缺证据的事项未完成，提交并推送。


## 执行证据

本轮为已有行为补齐验收，无生产行为修复。初始 HTTP 和真实数据库取消直接通过。独立审阅发现成功计时器测试未推进到迟到回调、竞态测试未观察进入 join、未知 Key 用例只覆盖格式错误；三处覆盖已加强。

内存变异实验分别删除 done 检查和 timer.join，观察回归失败，再恢复原实现观察通过，生产文件未修改。完整验证为 421 个单元测试、119 个集成测试通过，wheel 构建成功。最终加固后重跑全部单元测试，421 个通过；另重跑包含格式正确但未知 Key 的 HTTP 用例，1 个通过。类型、格式、构建与 diff 检查均通过。
