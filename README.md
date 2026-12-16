# SQLClaw

**English** · [简体中文](README.zh-CN.md)

**Schema-aware Text2SQL for MySQL, under development.** SQLClaw starts with what the database can prove about its tables, keys and relationships. The goal is to turn a question into a query whose joins and metrics a reviewer can check.

> [!NOTE]
> You can collect MySQL metadata and inspect schema snapshots today. The agent endpoint still echoes its input. SQL generation and execution are planned.

## Why keys matter

Suppose you ask, **“How many orders did each customer place?”** A planner that treats `customer_id` as unique in `orders` can mistake a one-to-many relationship for a one-to-one join.

The [test schema](tests/unit/metadata/test_collector_build.py) has a unique index on `(customer_id, order_no)`. Both rows below are valid.

| customer_id | order_no |
| --- | --- |
| 42 | A101 |
| 42 | A102 |

SQLClaw records the pair as unique and leaves `customer_id` non-unique. You can check this behavior with a synthetic schema, without a running database or model key.

## Try it locally

Use Python 3.12 and [uv](https://docs.astral.sh/uv/).

```bash
git clone https://github.com/kele0808/SQLClaw.git
cd SQLClaw
uv sync
uv run pytest -q tests/unit/metadata/test_collector_build.py -k indexes_grouped
```

Look for `1 passed`. Run `uv run pytest` for the rest of the unit suite.

## From schema to query

| Stage | What it does | Status |
| --- | --- | --- |
| [Collection](src/text2sql/metadata/collector/mysql.py) | Read columns, indexes, foreign keys and views from MySQL 5.7 or 8.0. | Implemented |
| [Catalog](src/text2sql/metadata/) | Build snapshots and track object identity across schema changes. | In progress |
| [Planning](docs/specs/04-join-graph.md) | Choose verified joins and compile a structured query using reviewed metrics. | Planned |
| [Execution](docs/specs/07-gateway.md) | Validate SQL and apply read-only access, timeouts and row limits. | Planned |

<details>
<summary>Run the API and database integration tests</summary>

Use Docker Compose on a local development machine. Copy the example only on first setup. Keep the sample credentials local.

```bash
cp .env.example .env
docker compose -f deployment/compose.yaml up -d
docker compose -f deployment/compose.yaml ps
```

Wait for PostgreSQL and both MySQL instances to report `healthy`.

```bash
uv run alembic upgrade head
uv run uvicorn apps.api.main:app --no-access-log
```

In another terminal at the repository root, check readiness and run the integration tests against the local databases. The tests skip databases whose test URLs are unset.

```bash
curl -i http://localhost:8000/readyz
set -a && source .env && set +a
uv run pytest -m integration
```

Start the queue worker separately with `uv run python -m text2sql.jobs.worker`. The package name is `text2sql` and configuration uses the `T2S_` prefix.

</details>

## Further reading

[Architecture and roadmap](docs/architecture.md) · [Implementation plans](docs/plans/) · [Research](docs/research/README.md) · [Engineering notes](docs/learning/README.md) · [Development checks](AGENTS.md)
