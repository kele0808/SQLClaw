# SQLClaw

[English](README.md) · **简体中文**

**正在开发的 MySQL Text2SQL 智能体。** SQLClaw 从数据库里的表、键和关联关系入手，目标是把自然语言问题转换成 SQL，让人能逐一核对关联路径和指标口径。

> [!NOTE]
> 目前可以查看不可变快照、复核可疑注释和按租户检索索引值。[本地智能体](docs/learning/08-agent.md) 支持只读查询与预检。[查询 API](docs/learning/10-conversation.md) 支持身份验证、多轮追问、澄清、历史查询和反馈。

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
| [目录](src/text2sql/metadata/) | 跟踪对象身份、发布版本、失效标记和分租户的值索引。 | 已实现 |
| [评测](benchmarks/acceptance/README.md) | 在两版 MySQL 运行草稿题集和元数据规模实验。 | 已实现金标准自比 |
| [关联图](src/text2sql/graph/) | 校验关系证据，识别角色歧义和关联扇出。 | 已实现 |
| [语义层](src/text2sql/semantic/) | 校验指标与维度，构建不可变的候选版本。 | 已实现，使用合成演示角色 |
| [规划](docs/specs/06-ir-compiler.md) | 解析 Query IR、处理日历范围并编译查询。 | 已接入 `gold_ir` 评测 |
| [执行](docs/specs/07-gateway.md) | 校验 SQL，限制访问权限、执行时间和结果行数。 | 已在两版 MySQL 验证[合成用例](docs/learning/07-gateway.md) |
| [理解与澄清](docs/learning/08-agent.md) | 检索、结构化候选投票、网关确认实体与澄清编辑。 | 已接入 LangGraph 与本地 ask 命令，联调采用脚本模型 |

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

在另一个终端进入仓库根目录，检查服务状态并运行本地集成测试。请使用独立测试库。集成测试会重置测试目录，并通过两个 MySQL 管理员测试连接重建 `t2s_meta_fixture`。未配置测试连接地址时，对应测试会跳过。

```bash
curl -i http://localhost:8000/readyz
set -a && source .env && set +a
uv run pytest -m integration
```

用 `uv run python -m text2sql.jobs.worker` 单独启动队列消费者。Python 包名为 `text2sql`，配置项前缀为 `T2S_`。

</details>

## 查看元数据快照

完成上面的 Compose 启动与数据库迁移后，可以直接查看内置探针表。

```bash
uv run python -m text2sql.metadata sync
uv run python -m text2sql.metadata show --table _t2s_probe
uv run python -m text2sql.metadata structure
uv run python -m text2sql.metadata values build
uv run python -m text2sql.metadata values show
```

再次运行 `sync` 会看到 `unchanged=true`。探针表没有租户列，索引会跳过文本列并记录 `NO_TENANT_KEY`。在带租户的测试库上可用 `uv run python -m text2sql.metadata values search 华东精密 --tenant 1001` 验证匹配。

只有 `values build` 读取业务行，会把筛选后的值复制到 PostgreSQL。接入真实库前请复核列范围与租户配置。后台任务为 `metadata.sync` 和 `metadata.value_index`。详见[目录使用指南](docs/learning/03-metadata-catalog.md)和[验收记录](docs/plans/02-metadata-acceptance.md)。

## 个人表权限和 Schema 演进

升级到最新迁移后，所有账号的表权限初始为空，包括管理员。租户视图继续隔离数据行。登录后用 `GET /api/v1/access/tables` 查看本人授权情况，用 `POST /api/v1/access/requests` 提交表名和用途。由同租户另一位管理员审批。详见[申请、审批与撤销示例](docs/plans/personal-table-access.md)。

`uv run python -m text2sql.metadata sync-and-diff` 在采集到新快照时会对照活跃发布版本分析差异，并标记失效依赖。管理员可以通过 `GET /api/v1/metadata/changes` 检查历史变化与未解决的标记。确认改名不会转移个人授权。详见[演进与复核指南](docs/plans/09-evolution.md)。

迁移至 0010 后，运行 `uv run python -m text2sql.metadata reconcile --daily` 提交当日对账。即使快照未变，worker 仍会对照活跃版本检查影响。运行 `uv run python -m text2sql.metadata reconcile --show 42` 查看结果，将 42 换为实际任务编号。定时调度默认关闭，详见[对账操作指南](docs/plans/10-schema-reconciliation.md)。

## 查询页面与发布检查

运行 `docker compose -f deployment/compose.yaml --profile app up -d --build --wait` 启动本地应用与数据库。API 会迁移本地系统库。访问 `/readyz` 后打开[查询页](http://127.0.0.1:8000/ui/)。默认模拟模型没有预设回答。完成一次真实查询还需示例数据、活跃版本、个人授权和可用模型，详见[操作指南](docs/learning/11-delivery.md)。

人工走查时先用个人密钥连接，申请一张表，由管理员审批。提问后选择澄清项、调整时间口径、追问并发送反馈。验证含 `<script>` 的单元格按原文显示，断开后不再显示上一个人的结果。

发布前执行 `uv run pytest tests/security -q`，在隔离库执行 [Gateway security](.github/workflows/security.yml) 中的集成测试。确认绕过测试全部拦截，核实候选的 agent 评测与逐题退化说明，再按[发布与回滚计划](docs/plans/09-publication.md)操作。

## 延伸阅读

[企业试点路线](docs/plans/enterprise-readiness.md)列出个人权限、发布证据、恢复演练与结构漂移的验收要求。[自动演进调研](docs/research/08-enterprise-evolution.md)说明当前手动对账方法与后续自动化方案。

[架构与路线图](docs/architecture.md) · [实现计划](docs/plans/) · [调研笔记](docs/research/README.md) · [工程笔记](docs/learning/README.md) · [开发检查](AGENTS.md)
