# 03 从 MySQL 表结构到可查询的元数据目录

[Spec 02](../specs/02-metadata.md) 定义接口与验收条件。[实现计划](../plans/02-metadata.md) 按任务列出测试。本文用本地 Compose 的合成数据解释版本、可见性和成本三个问题。

## 跑通第一次采集

按 [中文 README](../../README.zh-CN.md) 启动三个数据库，等健康检查通过后运行迁移。以下命令在项目根目录执行。Python 模块名沿用 `text2sql`。

```bash
uv run python -m text2sql.metadata sync
uv run python -m text2sql.metadata sync
uv run python -m text2sql.metadata snapshots
uv run python -m text2sql.metadata show --table _t2s_probe
uv run python -m text2sql.metadata structure
```

第二次采集应返回同一编号和 `unchanged=true`。查看某个历史版本可以传 `show --snapshot 1`，编号以本机输出为准。切换到 MySQL 5.7 时一并更改 `T2S_DATASOURCE_ID` 和 `T2S_BUSINESS_DB_URL`，例如使用 `local_mysql57` 和 3307 端口。一个进程只连接一个业务库，同一 PostgreSQL 可保存多个数据源。

## 快照、发布与值索引分别回答什么问题

| 标识 | 含义 | 何时变化 |
| --- | --- | --- |
| `snapshot_id` | 采集到的表结构与服务器信息 | 和上次结构不同。时间和估算行数不参与内容哈希 |
| `object_uuid` | 表或列在连续快照里的身份 | 某次采集发现对象消失，此后同名重建获得新身份 |
| `release_id` | 一组固定组件，当前只要求快照 | 创建候选时分配，激活时移动指针 |
| `build_id` | 一批可检索的业务值 | 手动或队列重建，按数据源保留最近两批 |

例如第一次采集有 `t_customer.level`，第二次发现列已删除，第三次又有了同名列。第三份结构可以和第一份完全相同，旧字段的业务含义却未必适用。[快照仓库](../../src/text2sql/metadata/catalog/repository.py) 只和最新版本去重，在同一事务内分配 UUID 并批量保存表与列。若删除与重建都发生在两次采集之间，单靠快照无法观察这个过程。

## 复核注释和切换发布

`flagged` 列出待复核项。复核键包含数据源、对象类型、对象名和注释原文的哈希。修改原文会让旧决定失效。管理员可以通过 `show` 阅读原文，构造模型上下文时应先检查 `comment_visible`。以下示例中的 `t_work_order` 来自[集成测试夹具](../../tests/integration/metadata/conftest.py)，默认探针库没有这张表。

```bash
uv run python -m text2sql.metadata flagged
uv run python -m text2sql.metadata review-comment --type COLUMN --key t_work_order.status --decision REDACT --reviewer dba
uv run python -m text2sql.metadata release create --by dev
uv run python -m text2sql.metadata release activate 1 --by dev --reason "local smoke test"
uv run python -m text2sql.metadata release show
```

把示例中的 1 换成创建返回的编号。激活时先锁定数据源行，再刷新目标状态并更新指针和事件。首次发布时尚无指针行，锁数据源可让并发请求排队。生产环境禁止直接激活，带门禁的发布归 Spec 09。切换发布无法恢复业务库里已删除的列，后续模块会读取未解决的 STALE 标记。

## 值索引为什么要单独构建

结构采集只读取系统目录和会话信息。`values build` 会把筛选后的业务值复制到 PostgreSQL。上线前由数据负责人确认租户列、敏感列和允许采集的范围。默认探针表没有租户列，构建结果中出现 `NO_TENANT_KEY` 符合预期。

```bash
uv run python -m text2sql.metadata values build
uv run python -m text2sql.metadata values show
uv run python -m text2sql.metadata values search 华东精密 --tenant 1001
```

- 默认识别 `tenant_id`。有租户列但键为 NULL 的行不会进入索引。不传 `--tenant` 只查显式单租户构建的值。仅在确认整个库为单租户后才将 `T2S_VALUE_INDEX_TENANT_COLUMN` 设为空。
- `--exclude` 优先于 `--include`。显式纳入会放宽名称、长度和注释提示，无法放宽键列、租户、视图和大表访问限制。名称规则只能用于初筛。
- 大表判定使用构建时重新读取的行数估计。先检查整列 BTREE 索引的前导列，再看同一查询的 `EXPLAIN`。缺索引记 `BIG_TABLE_NO_INDEX`，执行计划不满足要求记 `NO_LOOSE_SCAN`。详见[双版本实验](../research/02-value-index-large-tables.md)。
- [检索 SQL](../../src/text2sql/metadata/catalog/value_store.py) 在同一条语句里选取最新构建，限定租户和允许列，再合并精确与模糊结果。这样无权访问的高分候选不会占用返回名额。当前按数据源取最新构建，按发布固定兼容构建仍是评审建议。

## 后台执行与排障

运行 `uv run python -m text2sql.jobs.worker`。队列支持 `metadata.sync` 和 `metadata.value_index`，两者共享以下参数。值索引任务还接受 `include` 和 `exclude` 字符串数组。

```json
{"datasource_id": "local_mysql80", "requested_by": "ops"}
```

数据源不符时任务直接失败。值索引在读取各列前及写入事务内检查[队列租约](02-worker.md)，检测到丢失就中止。心跳不能保证任务恰好执行一次。排查时用 `trace_id` 关联日志、快照和构建记录。对数据库异常只保留异常类型，避免把 SQL 参数复制进任务错误信息。

## 进一步阅读

以下材料沿用[已有调研](../research/01-text2sql-sota.md)的出处。项目的可复现行为以本地测试为准。

| 类别 | 来源 | 阅读时可以对照的问题 |
| --- | --- | --- |
| 论文与仓库 | [CHESS](https://arxiv.org/abs/2405.16755) · [代码](https://github.com/ShayanTalaei/CHESS) | 离线值检索怎样缩小候选范围？为什么本项目使用 PG 的 trigram 索引？ |
| 论文 | [ReFoRCE](https://arxiv.org/abs/2502.00675) | 如何压缩相似表的描述？对照本项目的表族签名和公共列规则。 |
| 工程博客 | [Uber QueryGPT](https://www.uber.com/blog/query-gpt/) | 在企业数据目录里如何缩小候选表集合？ |
| 开源实现 | [Tencent Music SuperSonic](https://github.com/tencentmusic/supersonic) | 维度值与语义定义怎样参与问句解析？ |
| 官方手册 | [MySQL GROUP BY 优化](https://dev.mysql.com/doc/refman/8.0/en/group-by-optimization.html) · [PostgreSQL pg_trgm](https://www.postgresql.org/docs/16/pgtrgm.html) | 裸列、索引前缀、词相似度阈值怎样影响查询？ |
