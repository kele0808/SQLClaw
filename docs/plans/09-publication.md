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
