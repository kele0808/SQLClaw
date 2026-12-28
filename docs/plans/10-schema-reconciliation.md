# Spec 10 自动对账实施与验证

依据[已确认规格](../specs/10-schema-reconciliation.md)。沿用 Spec 01 的队列、Spec 02 的不可变快照和 Spec 09 的影响分析。生产定时触发默认关闭。

## 1. 固定失败场景

在 tests/integration/metadata/test_reconciliation.py 用两条 PostgreSQL 连接同时提交当日任务。由唯一约束裁决，两个提交者应拿到相同的编号。手动请求复用请求 ID 时返回原任务，不同 ID 发起独立检查。检查未建档的数据源也能排队。用 tests/integration/test_migrations.py 验证升降级和 ORM 对齐。

在隔离工单库激活基线，删除 handler_id 后先执行普通同步。对账重新采集时结构已相同，仍应写入删除事件和依赖冻结，不重复入队值索引。重命名确认后再次对账，检查记录引用的映射 ID。另测无活跃版本及成功零差异。

## 2. 事务与重试

1. 在同一保存点内创建 jobs 和 metadata_reconciliation。去重键由数据源、触发方式、UTC 日期或手动请求 ID 组成。冲突时回滚临时任务再读取胜者。先有任务再有数据源，因此请求阶段不要求数据源外键。
2. worker 通过当前租约取得 job_id 和尝试次数。payload 只接收配置的数据源标识。完成记录直接返回。采集在系统库事务外，复用 sync_transaction 对过期采集回滚。
3. 在数据源锁内重读活跃版本，取得实际比较的快照和映射。计算完毕后再核验数据库中的任务归属和租约，随结果一起提交。测试在写入后模拟租约丢失，断言没有快照、事件、冻结、后续任务或结果残留。
4. 模拟结果已经提交但 worker 未确认，重新领取任务时禁止再次访问 MySQL。比较检查记录、事件和索引任务数量。跨源及额外 payload 字段应在采集前直接失败。

## 3. 运行和回退

只在一次性库上跑迁移和 DDL 用例。在正式系统升级前备份系统库。关闭外部触发器不会停止已领取任务，核对队列后再停 worker。降级会丢失本次新增的对账记录，须先归档并处理完在途任务。已有快照、变更事件和冻结记录按原有流程复核。

## 4. 管理员操作手册

### 升级和首次执行

迁移 0010 新增 metadata_reconciliation，job_id 指向 jobs。保留已关联的任务以便审计。升级前检查自定义清理脚本，直接删除有关联结果的 jobs 会被外键拒绝。CLI 与 worker 使用相同的系统库、数据源编号和业务库配置。使用已有管理员终端，避免把数据库 URL 或凭据写进命令行。

```bash
uv run alembic upgrade head
uv run python -m text2sql.jobs.worker
```

已有同版本 worker 的环境只需检查它是否注册了 metadata.reconcile。另开管理员终端提交任务，示例中的 42 需要换成实际返回的 job_id。

```bash
uv run python -m text2sql.metadata reconcile --request-id review-2026-001
uv run python -m text2sql.metadata reconcile --show 42
```

请求 ID 以 ASCII 字母或数字开头，允许字母、数字、点、下划线和短横线，最长 128 个字符。仅用工单编号等非敏感标识。相同请求 ID 始终返回原任务，包含已经失败的任务。若要在处理故障后发起新检查，请使用新的请求 ID。

### 生产调度默认关闭

本仓库没有创建 cron、后台定时线程或生产任务。完成隔离演练后，若要启用，可以让现有外部调度器在业务低峰运行下列命令。按 PostgreSQL 的 UTC 日期去重，同一来源同一天重复提交返回同一 job_id。漏掉的日期不会被追记。调度器负责触发，worker 负责执行。

```bash
uv run python -m text2sql.metadata reconcile --daily
```

命令成功仅说明任务已存在或已入队。用 --show 区分队列状态和对账结果。

| 观测 | 含义与处理 |
| --- | --- |
| queued / running，UNFINISHED | 还没有提交检查结果。检查 worker 的数据源、任务注册、退避和租约 |
| succeeded，NO_ACTIVE_RELEASE | 已采集，但缺少活跃版本。完成受控发布后用新的手动请求 ID 再检查 |
| succeeded，CHECKED，changes=0 | 已实际比较，未发现结构差异。不能据此解除已有人工冻结 |
| succeeded，CHECKED，stale 大于零 | 依赖受影响。管理员查看 GET /api/v1/metadata/changes，更新定义、评测、审批后再发布 |
| 已有 finished_at，队列尚未 succeeded | 结果可能先于队列确认提交。等待 worker 重新领取，同一任务不会再次采集 |
| failed | 凭 trace_id 查看受控日志。排查数据源配置、数据库权限、重复采集或租约异常，修复后用新请求 ID 复查 |

changes 对应变更事件数量。stale 按对象类型和对象键去重，examples 按样例 ID 去重。它们衡量本轮影响范围，不能当作本轮新插入行数。mapping_ids 记录当次使用的人工映射，后续确认不会改写此前的报告。已有身份、权限、发布状态和手动冻结仍按各自的流程管理。

### 验收演练

只在隔离测试库运行，迁移测试会降级到空库。集成测试使用独立的 MySQL 5.7 和 8.0 临时库，按串行顺序执行。

```bash
uv run --env-file .env pytest -m integration -q \
  tests/integration/test_migrations.py \
  tests/integration/metadata/test_sync.py \
  tests/integration/metadata/test_reconciliation.py
```

验收重点是同一事件能否被多次检查稳定引用、跨日并发是否重复追加详情、租约丢失是否回滚整笔事务，以及无活跃版本是否能与零差异区分。快照看不到两次采集间完成的同构重建。此时还需查阅 DDL 审计或迁移记录。

### 参考

- [PostgreSQL INSERT](https://www.postgresql.org/docs/current/sql-insert.html) 与 [SQLAlchemy SAVEPOINT](https://docs.sqlalchemy.org/en/20/orm/session_transaction.html#using-savepoint)说明如何在并发冲突中保留胜者并撤销临时任务。
- [Kubernetes CronJob](https://kubernetes.io/docs/concepts/workloads/controllers/cron-jobs/)讨论调度可能漏触发或重复触发的情形。SQLClaw 使用系统库唯一键保证同一时间槽只保留一个任务，部署不依赖 Kubernetes。
