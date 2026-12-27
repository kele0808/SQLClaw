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
