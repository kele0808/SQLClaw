# SQLClaw

[English](README.md) · **简体中文**

**正在开发的 MySQL Text2SQL 智能体。** SQLClaw 从数据库里的表、键和关联关系入手，目标是把自然语言问题转换成 SQL，让人能逐一核对关联路径和指标口径。

> [!NOTE]
> 目前可以采集 MySQL 元数据，检查生成的结构快照。智能体接口暂时原样返回输入，SQL 生成和执行仍在规划中。

## 为什么从键开始

假设你问 **“每位客户下了多少单？”** 如果查询规划器误以为订单表的 `customer_id` 唯一，就可能把一对多当成一对一。

[测试用的表结构](tests/unit/metadata/test_collector_build.py)在 `(customer_id, order_no)` 上建了联合唯一索引。下面两行可以同时存在。

| customer_id | order_no |
| --- | --- |
| 42 | A101 |
| 42 | A102 |

SQLClaw 记录的是两列组合唯一，`customer_id` 单列仍可重复。用模拟表结构就能验证这个行为，无需数据库或模型密钥。

## 本地验证

需要 Python 3.12 和 [uv](https://docs.astral.sh/uv/)。

```bash
git clone https://github.com/kele0808/SQLClaw.git
cd SQLClaw
uv sync
uv run pytest -q tests/unit/metadata/test_collector_build.py -k indexes_grouped
```

看到 `1 passed` 表示联合索引识别符合预期。运行 `uv run pytest` 可执行完整单元测试。

## 从表结构到查询

| 阶段 | 作用 | 进度 |
| --- | --- | --- |
| [采集](src/text2sql/metadata/collector/mysql.py) | 读取 MySQL 5.7 或 8.0 的列、索引、外键和视图。 | 已实现 |
| [目录](src/text2sql/metadata/) | 构建快照，跟踪表结构变化前后的对象身份。 | 开发中 |
| [规划](docs/specs/04-join-graph.md) | 选择经过验证的关联路径，按已审核的指标口径编译结构化查询。 | 计划中 |
| [执行](docs/specs/07-gateway.md) | 校验 SQL，限制访问权限、执行时间和结果行数。 | 计划中 |

<details>
<summary>启动 API 并运行数据库集成测试</summary>

在本机开发环境使用 Docker Compose。仅首次配置时复制示例文件，示例凭据只供本地使用。

```bash
cp .env.example .env
docker compose -f deployment/compose.yaml up -d
docker compose -f deployment/compose.yaml ps
```

等 PostgreSQL 和两个 MySQL 实例都显示 `healthy` 后执行以下命令。

```bash
uv run alembic upgrade head
uv run uvicorn apps.api.main:app --no-access-log
```

在另一个终端进入仓库根目录，检查服务状态并运行本地集成测试。未配置测试连接地址时，对应测试会跳过。

```bash
curl -i http://localhost:8000/readyz
set -a && source .env && set +a
uv run pytest -m integration
```

用 `uv run python -m text2sql.jobs.worker` 单独启动队列消费者。Python 包名为 `text2sql`，配置项前缀为 `T2S_`。

</details>

## 延伸阅读

[架构与路线图](docs/architecture.md) · [实现计划](docs/plans/) · [调研笔记](docs/research/README.md) · [工程笔记](docs/learning/README.md) · [开发检查](AGENTS.md)
