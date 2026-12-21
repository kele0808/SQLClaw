# SQL 网关与执行证据

校验入口位于 `text2sql.sql.validator.pipeline.validate_sql`。输入带固定 release、实时失效标记与租户身份，语法、对象、关联、扇出、字段权限依次验证，再限制最外层行数。SQLGlot 在限定字段后会把 ORDER BY 解析成输出别名，因此权限检查同时处理输出别名和基表字段。

## 关联和聚合

连接列对必须匹配 VERIFIED 边。预聚合派生表在其完整分组列上唯一，块间按完整维度键和标签做空值安全匹配。跨两条独立明细分支时，只允许 MIN、MAX 或单列主键 COUNT DISTINCT。普通 SUM、AVG 必须来自扇出链末端的粒度。

## 身份和审计

`uv run python -m text2sql.security principals create --user demo --tenant 1001 --role analyst` 创建身份并一次输出 API Key。运行前执行 `uv run alembic upgrade head`。`principals disable --user demo` 禁用身份。查询和管理角色使用同一个 Principal，任何角色都绑定其租户。

`Gateway.execute` 重新执行完整校验。租户连接使用只读事务与服务端超时，客户端定时取消通过同账号的新连接执行 KILL QUERY。取消完成后才能释放连接，超时连接直接丢弃。结果最多获取预算加一行，截断后按列序号脱敏。

CHECK 和 EXECUTE 都在独立系统库事务记录审计，审计提交失败时查询结果无法返回。审计包含输入 SQL 和执行 SQL，不包含结果行。集成测试覆盖身份禁用、迁移一致性、审计以及执行后处理。

## EXPLAIN 权限阻塞

MySQL 5.7 与 8.0 的租户视图账号可查询视图，但 EXPLAIN FORMAT=JSON 返回 1345。仅增加视图 SHOW VIEW 权限不能解决。按现有隔离方案无法在同一租户账号上完成规格要求的成本检查，设计选择等待用户确认。实际网关会拒绝该请求，集成测试显式记录真实拒绝，再用 EXPLAIN 桩验证限行、脱敏和审计。EXPLAIN 桩仅在测试内使用。

参考 [SQLGlot](https://github.com/tobymao/sqlglot) 的 scope 与 qualify 实现，以及 [MySQL EXPLAIN 文档](https://dev.mysql.com/doc/refman/8.0/en/explain.html) 的权限要求。
