# 个人表权限实施计划与操作指南

对应 Spec 07、09 和契约 I7。验收场景为同租户的甲乙两人，甲只获工单表，乙只获员工表。两人互不可读，甲查询工单与员工的关联也必须先申请员工表。管理员需由另一管理员审核自己的申请。

## 分步验证

- [x] P1 在 tests/security 先写绕过测试。伪造召回范围、别名和子查询不能补足缺失权限。验证缺权限时连接池和成本检查未调用。
- [x] P2 迁移 0008a 增加申请与决策证据。用 PostgreSQL 部分唯一索引阻止并发重复申请，用行锁串行化决策。升级后数据库结构应与 ORM 相同，降级会删除申请和历史，须先备份。
- [x] P3 用真实 Bearer 测本人列表、越租户审批、自审、撤销和重新申请。审批复核当前表身份，旧申请只保留历史，不能批准给同名新表。
- [x] P4 将每次计算的可见范围传给检索与理解，网关独立查库。撤销后复用同一查询请求也必须被拒。合成评测不向产品用户授予任何权限。
- [x] P5 在 MySQL 5.7、8.0 运行完整链路和字段脱敏回归，检查失败审计。部署先升级数据库，再配置至少两位不同的管理员以便管理员本人申请。业务用户只需一位其他管理员审批。

## 操作示例

在可信终端设置 API 根路径和各自的密钥。管理员和申请人分别在自己的会话中执行，避免互相交付密钥。示例表名以当前发布版本为准。

```bash
base=http://localhost:8000/api/v1/access
curl -H "Authorization: Bearer $USER_KEY" "$base/tables"
curl -H "Authorization: Bearer $USER_KEY" -H 'Content-Type: application/json' \
  -d '{"table_name":"t_work_order","reason":"核对月度工单量"}' "$base/requests"
curl -H "Authorization: Bearer $USER_KEY" "$base/requests"
```

管理员核对申请人、表和用途后将 id 设置为返回的申请编号。action 可取 APPROVE、DENY、REVOKE。不要在理由里填写密钥或业务明细。

```bash
curl -H "Authorization: Bearer $ADMIN_KEY" "$base/reviews"
curl -H "Authorization: Bearer $ADMIN_KEY" -H 'Content-Type: application/json' \
  -d '{"action":"APPROVE","reason":"已核实报表职责"}' "$base/requests/$id/decision"
```

申请人再次查看 tables，状态为 APPROVED 后重新提问。请求历史只记录曾经发生的决定，当前有效范围以 tables 为准。旧版 CLI 的 --user 仅供可信本地运维使用，不能开放为用户可控的身份参数。

## 设计依据

- [OWASP Authorization Cheat Sheet](https://cheatsheetseries.owasp.org/cheatsheets/Authorization_Cheat_Sheet.html) 的默认拒绝与每次请求验证。
- [PostgreSQL Partial Indexes](https://www.postgresql.org/docs/current/indexes-partial.html) 允许历史记录与唯一有效申请并存。
- [Saltzer 与 Schroeder，The Protection of Information in Computer Systems](https://web.mit.edu/Saltzer/www/publications/protection/) 中的最小权限与完全仲裁原则。

## 复核路径

- `uv run pytest tests/security/test_personal_access.py tests/unit/agent/test_graph.py` 检查伪造召回范围、隐藏桥表、模型提案、修复提案、空授权和合成评测隔离。
- `uv run pytest -m integration tests/integration/evaluation/test_runner.py` 从测试库创建独立身份，使用 HTTP 申请审批后执行真实 SQL。并发提交预期为 201 与 409，并发审批预期为 200 与 409。撤销发生在 EXPLAIN 之后时，旧请求立即拒绝。
- `uv run pytest -m integration tests/integration/metadata/test_evolution.py` 验证旧授权不会跟随表名转移。测试库的环境要求见仓库 AGENTS.md。

## 上线边界

本次变更包含 0008a 和 0008b。先停止旧版查询进程，执行 `uv run alembic upgrade head`，再部署同版本 API 与 worker。旧版进程不会校验个人授权，不能与新版本同时对外提供查询。上线后用两个同租户账号分别检查列表并确认第二个账号无法复用第一个账号的读取权限。

## 并发停用与降权

如果停用先于认证更新提交，认证的 UPDATE RETURNING 匹配不到活动账号，返回 401，不修改 last_used_at。已经完成认证的请求进入申请或审批写事务时，还要持有账号的 FOR SHARE 行锁。角色、租户、用户标识或活动状态有变更时返回 403，不修改申请状态。若写事务先取得锁，则停用在本次写入提交后生效。批准时还要锁定有效的申请人记录。撤销不要求申请人仍然活跃，以便处理离职后的历史授权。

复核用例见 [双连接认证](../../tests/integration/security/test_authentication.py) 与 [个人表操作生命周期](../../tests/integration/metadata/test_access_lifecycle.py)。此检查只覆盖相关写入。对于已经发出的 MySQL SELECT，仍沿用 Spec 07 的撤销边界。

## 并发审批与目录同步

按 Spec 07 的冲突返回 409 和表 UUID 约束，把审批结果与目录状态放在同一事务中核对。两个独立的失败场景都使用真实 PostgreSQL 连接，避免依赖线程调度或固定等待。

1. 连接 A 保留已加载的 PENDING 对象。连接 B 拒绝申请并提交。A 尝试批准必须得到 409。复查数据库中的审核人、理由和状态，确认第一份决定没有被覆盖。同样检查重复撤销。
2. 申请或批准完成校验但尚未提交时，连接 B 尝试以 NOWAIT 方式锁定同一数据源，预期 SQLSTATE 55P03。事务结束后必须能取锁。测试探针模拟同步和切换指针需要的排他锁，实际业务路径正常等待。
3. 若同步先提交，取得共享锁后重新读取活跃版本和表身份。旧版本传入的表 UUID 必须仍对应活跃版本中的同名表。拒绝和撤销仅收紧权限，目录不可用时仍允许完成。

### 版本切换时如何判断

| 用户打开页面后发生的变化 | 提交旧申请时的结果 | 处理方式 |
| --- | --- | --- |
| 活跃版本切回旧快照，新增表仍在物理库 | 404 | 刷新当前表列表，等待该表重新进入活跃版本 |
| 版本切换，目标仍同名且 UUID 一致 | 201，已有待审或授权则 409 | 保留现有流程 |
| 同步观察到表消失，随后同名重建 | 旧申请不能批准，返回 409 | 在新版本中重新申请，由另一管理员审核 |
| 另一管理员已经拒绝或撤销 | 重复决定返回 409 | 重新查看记录，保留首次决定的审核人、时间和理由 |

当前表校验通过 PostgreSQL 数据源行的 FOR SHARE 与同步的 UPSERT、切换指针的 FOR UPDATE 互斥。并行的不同申请可以共持共享锁。校验只查询目标表对应的目录记录。持锁范围仅限系统库写事务，不含模型推理或业务查询。物理库 DDL 若未被任何同步观察到，仍需依赖后续的迁移事件治理。

SQLAlchemy 的会话可能复用已经加载的申请对象。即使数据库锁定了最新行，内存中的状态也可能停留在 PENDING。决策查询使用 [populate_existing](https://docs.sqlalchemy.org/en/20/orm/queryguide/api.html#populate-existing) 刷新对象后再检查状态。验证命令如下，需使用独立测试库。

```bash
uv run --env-file .env pytest -m integration -q \
  tests/integration/metadata/test_access_lifecycle.py \
  tests/integration/metadata/test_evolution.py
```
