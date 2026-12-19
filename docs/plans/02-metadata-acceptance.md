# Spec 02 元数据目录验收记录

2026-12-19 在 `main` 的 `cceb0fe` 基线上验证。范围为[已确认规格](../specs/02-metadata.md)的 19 项验收及 [Spec 01 §4.6](../specs/01-foundation.md) 队列续约补丁。对应[开发计划](02-metadata.md)任务 9–19，前 8 项沿用主线并做回归。数据库为本机 Compose 的 PostgreSQL 16、MySQL 5.7.44 和 8.0.46。所有数据来自合成夹具。

## 可复现检查

依照 [README](../../README.zh-CN.md) 完成本地安装。检查 `T2S_TEST_*` 均指向专用测试环境。集成测试会回滚迁移、清空测试表、重建 `t2s_meta_fixture`，切勿连接共享业务库。

```bash
uv run ruff check .
uv run ruff format --check .
uv run mypy
uv run pytest -q
set -a && source .env && set +a
uv run pytest -m integration -q
uv build --wheel
```

| 检查 | 结果 |
| --- | --- |
| Ruff 与格式 | 通过，108 个文件格式正确 |
| mypy strict | 104 个源文件通过，涵盖应用、迁移、包和测试 |
| 单元测试 | 195 通过，0 失败，0 跳过 |
| 集成测试 | 105 通过，0 失败，0 跳过 |
| wheel | 构建成功。从仓库外直接加载 wheel，验证 CLI 帮助、快照列表、探针表查询和 worker 的启动、注册与正常退出 |

两次 pytest 使用互补标记，分别排除另一组用例。集成测试缺失 URL 时出现的 `skipped` 需要单独排查。

## 规格到测试

| 验收编号 | 核对内容 | 测试入口 |
| --- | --- | --- |
| 1、4 | 升级、模型比对、回滚到 0001、拒绝修改快照和发布组件 | [迁移](../../tests/integration/test_migrations.py) · [触发器](../../tests/integration/metadata/test_catalog_triggers.py) |
| 2、10 | 两版 MySQL 的表、键、视图和版本门槛 | [真实连接](../../tests/integration/metadata/test_collector_mysql.py) · [采集规则](../../tests/unit/metadata/test_collector_build.py) |
| 3、5 | 相邻去重、行数波动、并发首次同步、删除重建后的身份 | [仓库](../../tests/integration/metadata/test_repository.py) · [端到端同步](../../tests/integration/metadata/test_sync.py) |
| 6 | 注释标记、复核覆盖和内容变化后重新隐藏 | [检测](../../tests/unit/security/test_prompt_guard.py) · [复核](../../tests/integration/metadata/test_comment_review.py) |
| 7、8 | 生产环境禁止直接激活，拒绝已否决的版本，并发切换保留完整事件链 | [发布](../../tests/integration/metadata/test_release.py) |
| 9 | 合并重复失效原因、解除后重开、表失效覆盖列 | [存储](../../tests/integration/metadata/test_stale.py) · [判断](../../tests/unit/metadata/test_stale_set.py) |
| 11、12 | CLI 查看字段、索引、外键与标记，质量检查见上表 | [命令行](../../tests/integration/metadata/test_cli.py) |
| 13 | 只折叠同构基表，主键不进入公共列 | [结构摘要](../../tests/unit/metadata/test_structure.py) |
| 14、17、19 | 列规则优先级、整列索引、实时行数覆盖、已删除表 | [规则](../../tests/unit/metadata/test_value_index.py) · [采集分支](../../tests/unit/metadata/test_collector_values.py) |
| 15、18 | 按租户采集，超限跳过，两个版本各建 10 万行表并验证松散索引扫描 | [夹具](../../tests/integration/metadata/test_collector_values.py) · [执行计划](../research/02-value-index-large-tables.md) |
| 16 | 精确与模糊检索、租户隔离、列过滤先于 LIMIT、最近两次构建 | [存储与检索](../../tests/integration/metadata/test_value_store.py) |
| Spec 01 第 7 项 | 旧令牌无法覆盖新任务、长任务续约、数据库异常后停止 | [队列](../../tests/integration/test_queue.py) · [长任务](../../tests/integration/test_worker.py) · [故障模拟](../../tests/unit/jobs/test_worker.py) |

## 测试驱动的修正

- 快照往返测试在带 locale 的 PostgreSQL 上暴露了索引顺序差异。按名称读取时显式使用 C 排序规则，与内容哈希的顺序一致。
- 并发复核场景中，另一个会话已经拒绝候选版本，原会话仍缓存旧状态。移动指针前加锁并刷新目标，再检查其状态。
- 无租户键的业务行曾进入单租户命名空间。现在采集器丢弃这类行，存储层再次验证键与规则一致。
- 合成列名 `:region` 曾触发 SQLAlchemy 参数解析。转义后在两个 MySQL 版本均能正确采集。数据库参数不会出现在 CLI 或元数据任务的异常文本中。

## 适用边界

手工复测连续两次同步 `_t2s_probe` 所在的库，第二次复用编号 1。该表缺少租户列，`note` 跳过原因为 `NO_TENANT_KEY`。真实数据分布、合规授权、生产发布门禁和模型问答质量不在本次验证范围内。采集先后次序、构建与发布版本绑定等待确认方案见[可靠性评审](../research/05-reliability-evaluation.md)。
