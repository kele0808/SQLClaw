# D2 Schema 演进实施与验收

按 Spec 09 §4.3 和架构 5.1、5.2 执行。业务库只读，系统库保存快照与决策，已有 release 在管理员发布前保持原状。

## 步骤与验收证据

1. 先跑 `uv run pytest tests/unit/metadata/test_evolution.py -q`。未接线时 worker 注册断言失败。纯函数测试从同一份快照派生新列、类型、索引和可疑注释，校验不同种类变化可并存。重命名必须有人工映射。
2. 在 evolution/diff.py 做结构比较，忽略统计行数。以活跃版本为起点，保留中间同步已经发现的删除。表名相同但 UUID 已变更时，旧表和依赖失效，个人权限按 UUID 独立失效。
3. 在 impact.py 从列到边、边到维度、指标到派生指标做传递遍历。目标唯一性证据消失时检查等价索引；人工确认的边保留。样例按依赖过滤，报告中列出样例 ID 与原因。
4. 在 jobs.py 先从 MySQL 采集，再在 PostgreSQL 一个事务里保存快照、事件、失效标记和值索引任务。数据源行锁串行化同源写入。租约丢失应回滚，重复采集不重复入队。手动 diff 允许不采集直接重算。重复运行复用相同事件，人工确认后旧事件留档。
5. 在两版隔离 MySQL 上实际删除列、改变类型、删除唯一索引、增加列、改注释。验证中间快照不会改变比较基线，二次执行不重复追加原因。通过管理员接口核对事件与未解决的失效标记，普通用户应收到 403。
6. 运行 `uv run pytest -m integration tests/integration/test_migrations.py tests/integration/metadata/test_evolution.py`。迁移和集成测试使用一次性数据库，禁止在生产库运行。降级 0008b 会移除演进证据，先备份。

## 运维操作

```bash
uv run python -m text2sql.metadata sync-and-diff
uv run python -m text2sql.metadata rename --type COLUMN --old t_work_order.handler_id --new t_work_order.assignee_id --by reviewer
uv run python -m text2sql.metadata diff
curl -H "Authorization: Bearer $ADMIN_KEY" "$BASE/api/v1/metadata/changes"
```

首次部署没有活跃版本时只保存快照并调度值索引。后续改名只改变差异解释，管理员仍需更新定义、复核样例并按发布流程验证。映射只对指定快照对生效。两个采集时点之间删建且完全同构时，快照无法识别，需要 DDL 审计补证。

## 参考

[MySQL INFORMATION_SCHEMA](https://dev.mysql.com/doc/refman/8.0/en/information-schema.html) 描述采集字段。[PostgreSQL 行锁](https://www.postgresql.org/docs/current/explicit-locking.html) 说明并发写入与事务结束的关系。[OpenLineage](https://github.com/OpenLineage/OpenLineage) 可作为后续跨系统依赖事件的参考，本期只使用本地发布记录。

## 同名重建和人工映射

依据架构 §4.3、Spec 09 §4.3 和 Spec 07 个人表授权。Diff 会把 UUID 变化的同名对象拆成删除和新增。若只检查事件中存在删除和新增，管理员就能把重建的一端错误地配给另一个对象。比较器优先保留同名对象，导致这类已确认的映射不会生效。

1. 在隔离库创建两个测试表和两个测试字段。发布基线后删除它们，执行一次普通同步，再创建同名对象和另一个新对象。新旧快照之间的中间记录保证确实有身份变化。
2. 对表、字段各验证两种冲突。旧名同时出现在新增中，或新名同时出现在删除中，都应拒绝且不写映射。验证不冲突的一对仍可合并，重复 Diff 保留同名重建的两条独立事件。
3. 使用已有的个人授权夹具验证回滚。普通回滚拒绝 UUID 已变化的依赖，强制回滚保留人工冻结，旧授权不恢复。

### 人工冻结和事件引用

在已产生自动冻结的字段上追加人工冻结，再将该字段的删除与新增确认为重命名。此时有两项独立事实。管理员要求复核的决定依然有效，字段变更的解释已更新。按 Spec 09 §4.3 保留旧事件，并让未解决记录引用当前事件。按 §4.4 保持 MANUAL 来源、人工原因码和未解决状态。重复计算不能重复追加详情。

- 先记录自动冻结关联的删除事件 ID，再追加人工原因，确认重命名并执行两轮 diff。
- 查库验证旧事件 superseded 为真，详情中仍有旧编号。关联 ID 指向当前重命名事件，人工原因和新事件说明各出现一次。
- 修复只在运行 diff 时更新仍在处理的记录。不会批量改写历史映射或已解决记录，发布也不能自动解除人工冻结。

### 升级排查

以下只读查询用于查找仍然引用已被替代事件的未解决记录。在 PostgreSQL 系统库执行。输出仅包含定位所需的 ID 和来源。

```sql
SELECT m.datasource_id, m.id AS mark_id, m.source, e.id AS old_event_id,
       e.from_snapshot_id, e.to_snapshot_id
FROM metadata_stale_mark AS m
JOIN metadata_change_event AS e ON e.id = m.change_event_id
WHERE m.resolved_at IS NULL AND e.superseded
ORDER BY m.datasource_id, m.id;
```

若当前活跃快照和最新快照仍是查询返回的那一对，可执行上文的 diff 并复查。若基线已切换，先核对历史事件、当前依赖和冻结理由，交给原审核人复核。不要为清空查询结果直接解除冻结。

## 并发采集的提交顺序

依据 Spec 02 §4.3 的相邻去重、§4.5 的对象身份、Spec 09 §4.3 的事务边界和 Spec 01 的队列重试。只锁保存步骤仍允许旧采集覆盖新快照。若 A 已读完旧结构，B 发现新增字段并先提交，A 随后写入会使刚分配的字段 UUID 退役。下一次同步可能把同一字段误报成重建。

1. 在 MySQL 5.7、8.0 的一次性库内分别跑普通同步与带 Diff 的任务。通过保存前的测试钩子控制提交顺序，无需 sleep。覆盖首次建档和已有基线。
2. 采集前用短事务读取当前数据源的最新快照编号，结束事务后再访问 MySQL。保存时在数据源行锁内重新读取编号，包含尚无快照的情况。若编号已前进，回滚本次系统库事务。不要按客户端时钟判断先后。
3. 验证迟到任务可重试、不会新增快照、退役新字段、写差异或入队值索引。让测试任务立即到期并重新领取，重新采集后核对同一列 UUID 和任务次数。
4. 直接保存已构造的评测快照、已持有数据源锁的回滚路径继续沿用原有事务。正常相邻去重和真实 A→B→A 的身份分配必须保留。

### 冲突后的处置

命令行收到 METADATA_SYNC_CONFLICT 时，本次写入已回滚。使用同一命令重新采集，不要重新提交旧结构。worker 根据 Spec 01 §F6 执行退避和次数上限。若持续冲突，检查同源重复触发与慢查询。值索引、Diff 和 STALE 只由成功的事务提交。

并发保护比较的是快照编号。并发任务采集到相同结构也可能重试一次。未写新快照的普通采集不会推进编号。此机制不覆盖采集期间未被观察到的 DDL，也不能代替对账。已有活跃版本时，可运行 `uv run python -m text2sql.metadata diff` 检查普通同步留下的快照。
