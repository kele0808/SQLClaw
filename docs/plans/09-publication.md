# Spec 09 D3 发布与回滚实施计划

依据 [§4.4、§4.5 与验收 7–9](../specs/09-delivery.md) 和 [架构 §5.5、§16.1](../architecture.md)。目标是让管理员能从候选追溯到具体评测、退化说明和指针变化。测试使用隔离库，人工构造的结果只用于验证决策分支，不能用于 MVP 验收。

## 1. 固定可重复的失败场景

- 在 MySQL 5.7 和 8.0 的临时库安装同一份工单 DDL，改写临时 YAML 中的库名。复用 D2 的同步入口，避免在测试中跳过对象身份分配。PostgreSQL 每例清空元数据，避免复用上一个用例的指针。
- 创建 A 和 B。A 首次发布前没有可比基线。B 依次经历缺评测、失败、通过后再失败、提示词不一致、退化说明为空。每次拒绝都要检查 A 仍然活跃，B 没有关联评测，事件数量没有增加。
- 先写自动标记再人工追加同一个对象，另建一条纯自动标记。发布后只允许后者关闭。检查事件保留操作者、退化题号、说明。
- 真实删除连接列，普通回滚必须指出列名。强制回滚应留下未解决的人工标记。普通兼容回滚使用 previous_release_id，并验证反向指针。

## 2. 事务与证据

服务入口位于 metadata/publisher.py。CLI 与 API 都复用它，外层 session_scope 负责提交。先锁定数据源，再读指针和候选，沿用 move_pointer 的锁顺序。通过门禁前不写发布状态。评测按候选最近一次 agent 运行判断，避免跳过新失败。基线优先取活跃版本发布时绑定的运行。题号按字典序写入事件，缺失原通过题不能用说明放行。

回滚先核对来源、历史状态，再采集当前 MySQL 结构并调用 save_snapshot。只检查图和语义实际依赖，类型族复用图加载器。现场缺失时给出可定位的对象键。force 只影响兼容性检查，不能跨数据源、跳过身份验证或选用候选。任何数据库错误由外层事务回滚。

## 3. 入口与复核

- CLI 增加 publish 和 rollback，保留开发 activate 的生产限制。HTTP 管理接口使用认证身份，数据源和定义目录来自配置。检查匿名 401、分析师 403、跨源 404、伪造 actor 422。
- 先单跑 tests/integration/metadata/test_publisher.py，再执行完整集成套件。两个任务串行，避免共享夹具被同时重建。最后检查 Ruff、mypy、单元测试、安全测试与 wheel。
- 证据边界：当前表记录 verdict 和逐题结果，不含完整运行环境签名。预指定运行、代码与比较器清单仍按规格评审建议单独跟进。真实验收必须使用经审核题集与实际模型。

## 4. 操作示例与故障排查

执行前运行 alembic upgrade head。0009b 新增 last_seen_at，旧记录缺少重复观测时间，升级时按刚观测到处理。历史 created_at 保留。后续同一对象重复出现仍只保留一条未解决记录，追加 detail 并刷新最近观测时间。如果人工冻结与自动记录合并，来源提升为 MANUAL，后续自动写入不能降低它。

```bash
uv run python -m text2sql.release build --by reviewer
uv run python -m text2sql.evaluation run --target mysql80 --predictor agent --release 42
uv run python -m text2sql.release publish 42 --by reviewer --reason "复核工单口径"
uv run python -m text2sql.release show active
uv run python -m text2sql.release rollback --by reviewer --reason "恢复上一版口径"
```

42 是示例 ID。选择实际候选与快照对应的目标。按历史版本回滚可加 --to。只有理解受影响对象并准备人工复核时才加 --force。强制回滚不会恢复业务表，也不会为同名重建的表恢复个人权限。自动发布不会解除人工冻结。

| 现象 | 下一步 |
| --- | --- |
| 缺少 agent 通过结果 | 核对最近一次运行的目标、状态和 verdict。gold_sql、gold_ir 不能代替 agent。题集为 DRAFT 时先走业务审核 |
| 存在退化题 | 在两份报告中按题号核对失败，修正候选后重新跑评测。经审批接受的差异使用 --regression-note 记录原因。空白说明无效 |
| 又采集了新快照 | 复核新 Diff，基于最新快照重建并重新评测 |
| 回滚提示结构不兼容 | 核对具体表、列、类型族与 UUID。如果采集间隔内完成了删除与同名重建且结构完全相同，仅靠快照无法观察这一变化 |

管理员以 Bearer 认证调用 /api/v1/metadata/releases。GET 列出组件、绑定评测、最新 agent 结论和活跃标识。POST 空请求体构建候选。POST /api/v1/evaluation/run 传入 {"predictor":"agent","release_id":42} 后，按 job_id 查询 /api/v1/jobs/{id}。任务执行完成只能说明工作进程已结束，仍要核对评测结论。POST /api/v1/metadata/releases/42/publish 接受 reason 和可选 regression_note。POST /api/v1/metadata/releases/42/rollback 接受 reason 和布尔值 force。

参考 [PostgreSQL 行锁与死锁](https://www.postgresql.org/docs/current/explicit-locking.html)、[SQLAlchemy 会话事务](https://docs.sqlalchemy.org/en/20/orm/session_transaction.html) 与 [Google SRE Workbook 发布验证](https://sre.google/workbook/canarying-releases/)。这里采用单个活跃指针，不提供流量分配。

## 5. 企业试点前的入口一致性检查

依据 [Spec 02 发布指针](../specs/02-metadata.md) 和 [Spec 09 §4.4](../specs/09-delivery.md)。公开 Python 接口、CLI 与 HTTP 都必须经过相同的发布或回滚检查。直接指定动作名称不能代替检查。开发激活会产生 PUBLISHED 状态，生产回滚还需确认历史 PUBLISH 事件与目标版本绑定的通过记录。

1. 先用仅含快照的候选，直接调用 move_pointer 的 PUBLISH 与 ROLLBACK。预期失败，不创建指针和事件。测试配置使用生产模式但没有任何外部模型调用。
2. 在隔离工单库构建两个完整版本。第一个经过发布，第二个仅开发激活。切回第一个，再模拟生产环境强制回滚至第二个。要求拒绝，保留活跃指针、原事件和冻结记录。force 只能接受现场结构差异。
3. 正向用例在生产配置下使用隔离的测试数据，验证通过门禁的历史版本可回滚。随后让目标关联错误运行，确保不能借用另一个版本的成功证据。
4. 将指针写入与事件记录集中到同一个私有持久化函数。公开 move_pointer 保留签名，调用带门禁服务。需要退化说明或强制回滚时仍须用专用接口。
5. 运行双版本数据库用例、全部单元和集成测试、静态检查、wheel 构建及远端 CI。上面的测试仅验证流程。不能将构造的运行结果归档为正式评测。

信任边界为仓库公开入口。能直接修改系统库或执行任意 Python 的运维主体仍有独立权限，需由数据库角色和部署审计约束。

## 6. 对照评测进程的配置

构建、评测和发布可由不同进程执行。即使构建与发布进程使用相同配置，也不能推断 worker 读取了同一组提示词。按 Spec 09 §4.4 第 3 条，三个环节统一使用提示词摘要与 provider:model 标识。

- 先写错配用例。候选绑定 A，worker 配置 B，预测器应零调用。失败运行仍要入库，不能跳回更早的 PASS。
- agent 运行开始前核对，结束后再次读取。若运行期间发生变化，状态记为 INVALID。只有成功生成统计的 agent 运行在 summary.runtime 中记录这两个字段。gold_sql、gold_ir 不需要模型。
- 发布与生产回滚都要核对绑定运行的版本。既有评测缺少这两个字段时不可作为新发布证据，须重新评测。上线前在隔离环境预先验证可回滚版本，旧版历史事件不能靠补写摘要获得资格。
- 证据只反映进程配置。远端服务在同一模型别名后切换实际权重、运行中途更换文件又恢复，均不能靠两次采样证明。未实现远端模型签名或完整运行环境清单。

## 7. 升级前盘点历史版本

在 PostgreSQL 系统库用只读账号执行下列查询。每个数据源独立核对。输出只列版本和原因，不读取题目、SQL 或模型响应。

```sql
SELECT r.datasource_id, r.id AS release_id, r.eval_run_id,
       CASE
         WHEN NOT EXISTS (
           SELECT 1 FROM metadata_release_event e
           WHERE e.datasource_id = r.datasource_id
             AND e.to_release_id = r.id AND e.action = 'PUBLISH'
         ) THEN 'missing_publish_event'
         WHEN r.evaluation_status <> 'PASSED' OR a.id IS NULL
           OR a.predictor <> 'agent' OR a.distractors <> 0
           OR a.status <> 'COMPLETED' OR a.verdict <> 'PASS'
           THEN 'invalid_bound_run'
         WHEN NULLIF(r.prompt_version, '') IS NULL OR NULLIF(r.model_version, '') IS NULL
           OR (a.summary -> 'runtime') IS DISTINCT FROM jsonb_build_object(
             'prompt_version', r.prompt_version, 'model_version', r.model_version
           ) THEN 'missing_or_mismatched_runtime'
         ELSE 'needs_compatibility_check'
       END AS preflight
FROM metadata_release r
LEFT JOIN eval_run a ON a.id = r.eval_run_id
  AND a.release_id = r.id AND a.datasource_id = r.datasource_id
WHERE r.status = 'PUBLISHED'
ORDER BY r.datasource_id, r.id DESC;
```

前三类结果均无法通过生产回滚检查。最后一类仍需排除当前活跃版本，核对组件、目标库版本并演练现场结构检查。实际执行以 rollback_release 的事务内判断为准。回滚只切换元数据指针，部署团队还要核对服务使用的模型和提示词。

如果只剩旧记录，先保留原部署和系统库备份。在隔离环境用可信的旧定义构建新候选，按现行流程重新评测和发布，验证第二版发布后能回到该基线，再安排切换。对历史版本追加一次评测不会改写发布时绑定的运行。无法形成可恢复基线时应推迟生产切换。
