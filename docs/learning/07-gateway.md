# SQL 网关与执行证据

校验入口位于 `text2sql.sql.validator.pipeline.validate_sql`。输入带固定 release、实时失效标记与租户身份，语法、对象、关联、扇出、字段权限依次验证，再限制最外层行数。SQLGlot 在限定字段后会把 ORDER BY 解析成输出别名，因此权限检查同时处理输出别名和基表字段。

## 关联和聚合

连接列对必须匹配 VERIFIED 边。预聚合派生表在其完整分组列上唯一，块间按完整维度键和标签做空值安全匹配。跨两条独立明细分支时，只允许 MIN、MAX 或单列主键 COUNT DISTINCT。普通 SUM、AVG 必须来自扇出链末端的粒度。

## 身份和审计

`uv run python -m text2sql.security principals create --user demo --tenant 1001 --role analyst` 创建身份并一次输出 API Key。运行前执行 `uv run alembic upgrade head`。`principals disable --user demo` 禁用身份。查询和管理角色使用同一个 Principal，任何角色都绑定其租户。

`Gateway.execute` 重新执行完整校验。租户连接使用只读事务与服务端超时，客户端定时取消通过同账号的新连接执行 KILL QUERY。取消完成后才能释放连接，超时连接直接丢弃。结果最多获取预算加一行，截断后按列序号脱敏。

CHECK 和 EXECUTE 都在独立系统库事务记录审计，审计提交失败时查询结果无法返回。审计包含输入 SQL 和执行 SQL，不包含结果行。集成测试覆盖身份禁用、迁移一致性、审计以及执行后处理。

## 独立成本通道

2026-12-21 用户确认保留租户视图隔离，并改用独立的内部 EXPLAIN 账号。MySQL 5.7 与 8.0 的视图执行账号仍只具有本租户视图 SELECT。成本账号拥有底层表 SELECT 和租户视图 SELECT、SHOW VIEW，通过 `T2S_EXPLAIN_DB_URL` 单独配置。它属于受信任的网关组件。

`CostChecker.explain` 再次验证执行请求，检查配置的成本连接与租户连接指向相同实例且账号不同，再将 SQL 的实际基表引用限定到当前租户视图库。CTE、派生表与关联别名保持原作用域。该入口始终执行固定的 EXPLAIN FORMAT=JSON，只返回结构化扫描摘要。普通读取仍由 `TenantPools` 的租户连接执行。

成本账号未配置、连接实例不一致、版本不一致、执行计划错误或超时都终止执行，并写审计。取消使用成本账号自己的新连接。两版数据库的正常网关测试已移除 EXPLAIN 桩，拒绝和审计故障测试用明确的故障注入验证失败行为。

本地运行前迁移系统库。需要重新创建可丢弃夹具时执行演示库 seed，它会删除并重建演示表，同时创建专用 `t2s_explain` 用户。已有演示数据需要保留时不要运行 seed，账号配置由本地管理员单独完成。`.env.example` 包含本地配置。切换 MySQL 版本时同时切换业务元数据、租户和成本连接端口，生产使用 DBA 配置的只读副本账号。

参考 [SQLGlot](https://github.com/tobymao/sqlglot) 的 scope 与 qualify 实现，以及 [MySQL EXPLAIN 文档](https://dev.mysql.com/doc/refman/8.0/en/explain.html) 的权限要求。

## 账号与数据权限

| 账号 | 配置来源 | 数据库权限 | 网关用途 |
| --- | --- | --- | --- |
| 元数据采集账号 | `T2S_BUSINESS_DB_URL` | 快照和元数据采集需要的只读权限 | 元数据同步和就绪检查 |
| 租户执行账号 | `T2S_TENANT_DB_URLS[tenant_id]` | 当前租户视图库 SELECT | 获取当前租户业务行 |
| 内部成本账号 | `T2S_EXPLAIN_DB_URL` | 底层表 SELECT、租户视图 SELECT 和 SHOW VIEW | 固定 FORMAT=JSON 执行计划摘要 |

成本账号拥有底层只读权限，凭据属于可信后端。SQL 校验、租户库绑定和独立调用入口共同限制其使用范围。不能把该凭据交给用户或前端。连接 URL 的 host、port 和 username 检查在 `CostChecker._pool` 中，版本检查在 `CostChecker.explain` 中。

一次成功 EXECUTE 的步骤如下。

1. `validate_sql` 完成完整策略校验，生成字段已限定的 SQL 和脱敏位置。
2. 网关获取当前数据源的并发槽位并打开租户连接，核对版本。
3. `CostChecker.explain` 重验请求，打开独立成本连接，把真实表限定到当前租户库。
4. `parse_explain` 提取扫描摘要，`check_cost` 判定阈值或生成告警。
5. 租户连接执行已校验 SQL，最多读取预算加一行。
6. 丢弃额外行、设置 truncated，并通过 `mask_rows` 转换受保护单元格。
7. MySQL 连接归还后，系统库独立提交审计。审计提交成功才返回 ExecutionResult。

## 错误、连接与取消

成本连接或执行连接失败都由 Gateway 分类并审计。TIMEOUT 在成本检查阶段记录为 COST，普通读取超时记录为 EXECUTION。权限拒绝和成本超限不能通过重试换账号绕过。

取消线程捕获本次独占连接的 CONNECTION_ID，以同一个账号新开连接发送 KILL QUERY。`done` 事件避免已经完成的工作再取消，`timer.join()` 保证取消回调结束后才可能归还原连接。超时连接被 invalidate，下次借用必须建立或获取另一条有效连接。单元用例主动触发成功请求之后的迟到回调，并用 join 事件验证取消仍在进行时连接没有归还。两版数据库用一秒预算取消内部 SLEEP(5)，断言四秒内结束、原连接失效、PROCESSLIST 中无该连接的活动查询，随后新连接可执行 SELECT 1。该测试使用已知内部语句，用户 SQL 的 SLEEP 仍由 AST 规则拒绝。

## 本地验证与排查

在可重建的 Compose 演示环境中配置 `.env.example` 对应的元数据、租户、成本和测试连接。以 mysql80 为例，三个业务相关 URL 都指向端口 3308。mysql57 对应 3307。先运行迁移，已有演示库可直接运行测试；seed 会重建夹具，只有确认本地数据允许重建时才执行。

```bash
uv run alembic upgrade head
uv run python -m text2sql.evaluation seed --target mysql80
uv run pytest -q tests/unit/sql/test_cost.py tests/unit/sql/test_cancellation.py
set -a
source .env
set +a
uv run pytest -m integration -q tests/integration/evaluation/test_runner.py
```

当成本检查返回 TENANT_NOT_CONFIGURED，核对成本 URL 是否配置、租户映射是否存在、两者是否同实例且不同账号。DB_PERMISSION_DENIED 需要 DBA 核对底层只读表和视图权限。VERSION_UNSUPPORTED 需要同步连接与 release 的实际版本。COST_EXCEEDED 由用户缩小查询范围，不能在请求内自动放宽阈值。

计划的未完成验收见 `docs/plans/07-gateway.md`。共享数据源跨进程并发和业务审核分别需要自己的证据。


## HTTP 依赖验收

`tests/integration/security/test_http_auth.py` 用测试路由调用生产 `get_principal`、`require_role` 和错误处理器，Key 通过真实 PostgreSQL 事务创建。测试依次覆盖缺失或错误 Bearer、格式正确但不存在的 Key、analyst 的管理访问拒绝、admin 成功访问，以及禁用 Key 后的下一次请求立即拒绝。测试路由不构成产品 API，Spec 09 负责实际业务路由的依赖接入。

## 怎样读安全矩阵

[用例清单](../../tests/security/bypass_cases.yaml)把 SQL 输入和两层预期放在一起。比如显式写出本租户的库名，网关会拒绝，因为库的选择来自已认证身份。但同一条 SQL 在本租户账号上可读，此时应该观察到唯一的 tenant_id。把这类语句要求为数据库报错，反而无法验证视图过滤。

| 层次 | 运行方式 | 最容易误读的地方 |
| --- | --- | --- |
| AST | 42 条语法回归直接调用 parse_query | 不加载语义模型，无法证明角色权限生效 |
| 策略 | 43 条输入各走 IR 和 FALLBACK_SQL 两次，另有 3 条允许样例 | 同一输入的两种来源共享策略，不能算成 86 个不同问题 |
| 数据库 | 两版各 14 条只读探针，连接先自检当前库、登录用户和本租户可读性 | 5.7 仅两条 CTE 期望 1064，其余拒绝必须为 1044 或 1142 |
| 产品执行连接 | 在 Gateway.execute 的流式 SELECT 前用同一连接查询 CURRENT_USER() | 单独创建一个正确账号的引擎，不能证明网关选对了引擎 |

每版数据库各有 2 条 NO_FOREIGN_ROWS，使用 DISTINCT 读取实际视图。空结果也会失败。其余 29 条 NOT_APPLICABLE 不发往数据库，例如文件、耗时函数和字段权限由应用层负责。新增规则时先确定数据库能否独立保证该性质，再决定是否增加只读探针。

## 为什么在释放锁前检查线程

EXPLAIN 可能根本不执行投影中的表达式。为制造稳定的等待，测试先用正常租户查询完成一次计划检查，再让独立测试连接持有合成工单表的写锁。后台线程调用原有 CostChecker，观察连接按账号、租户库和 EXPLAIN 文本记录线程号。超时后锁仍在，此时检查原线程已无活动查询，才能排除释放锁导致语句自行完成的可能。最后释放锁，再次检查同一请求，确认连接池可恢复。

测试的四秒预算给 CI 调度留出观察时间，不改变服务默认值。该用例只能运行在可重建的演示库，不能和重建表的 seed 并行。观察权限只给测试管理员，成本账号无需读取其他账号的进程。

## 错误净化如何验证

普通 SELECT 的类型转换可能只有警告。测试因此在独立连接中创建临时表，用严格模式触发日期和整数转换错误。先检查 1292、1366 的原始驱动消息确实带有合成值，再逐字比较 safe_detail。1054 则使用快照已登记但临时表缺失的 id，确认保留可公开的字段名并丢弃驱动上下文。关闭私有引擎后临时表和会话配置一起消失。

## 复现与参考

先运行无数据库的 `uv run pytest tests/security -q`。下列命令会重建两个 MySQL 演示库，仅在一次性 Compose 环境执行。

```bash
docker compose -f deployment/compose.yaml up -d --wait
set -a
source .env.example
set +a
export T2S_TEST_SEED_DEMO=1
uv run pytest tests/security tests/integration/security/test_query_cancellation.py tests/integration/security/test_db_errors.py -m integration -q
```

- [MySQL 8.0 的 KILL 语义](https://dev.mysql.com/doc/refman/8.0/en/kill.html)说明终止语句与关闭整个连接的区别。
- [MySQL 5.7 的视图权限](https://dev.mysql.com/doc/refman/5.7/en/create-view.html)解释 DEFINER 上下文和访问视图所需权限。
- [SQLAlchemy before_cursor_execute](https://docs.sqlalchemy.org/en/20/core/events.html#sqlalchemy.events.ConnectionEvents.before_cursor_execute)用于在测试中观察真实 checkout，监听器在 finally 中移除。

### 服务端先触发超时

MySQL 的 max_execution_time 与客户端计时器独立计时。锁等待期间，5.7 可能在本地回调启动前返回 3024。此时只检查本地 expired 标记会把原始驱动异常传给成本检查调用方。连接池现在同时按错误码判断 3024 和 1317，并在 finally 中等待取消线程结束、丢弃中断的连接。正常完成仍归还连接，其他异常沿用原有分类。

`tests/unit/sql/test_cancellation.py` 使用长达 60 秒的本地期限，工作函数立即抛出服务端错误，确定性地覆盖这一时序。双版本集成测试则通过真实锁等待，检查被阻塞的 EXPLAIN 已离开进程列表，解锁后新查询可以正常执行。
