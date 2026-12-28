# SQLClaw

**English** · [简体中文](README.zh-CN.md)

**Schema-aware Text2SQL for MySQL, under development.** SQLClaw starts with what the database can prove about its tables, keys and relationships. The goal is to turn a question into a query whose joins and metrics a reviewer can check.

> [!NOTE]
> You can inspect immutable snapshots, review flagged comments and search indexed values by tenant. The [local agent](docs/learning/08-agent.md) supports read-only queries and previews. The [authenticated query API](docs/learning/10-conversation.md) supports follow-ups, clarification, history and feedback.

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
| [Catalog](src/text2sql/metadata/) | Track object identities, releases, stale marks and tenant-scoped values. | Implemented |
| [Evaluation](benchmarks/acceptance/README.md) | Run draft acceptance fixtures and metadata scale experiments on both MySQL versions. | Implemented, gold SQL self-check |
| [Join graph](src/text2sql/graph/) | Validate relationship evidence, detect role ambiguity and identify fan-out. | Implemented |
| [Semantics](src/text2sql/semantic/) | Validate metrics and dimensions, then build immutable candidate releases. | Implemented, synthetic demo roles |
| [Planning](docs/specs/06-ir-compiler.md) | Parse Query IR, resolve calendar ranges and compile structured queries. | Implemented for the gold IR evaluator |
| [Execution](docs/specs/07-gateway.md) | Validate SQL and apply read-only access, timeouts and row limits. | Tested on MySQL 5.7 and 8.0 with [synthetic fixtures](tests/security/) |
| [Agent modules](docs/learning/08-agent.md) | Retrieve context, clarify entities, recompile repairs and trace results. Model SQL is restricted to isolated synthetic evaluation. | LangGraph and the local ask command are available. Tests use scripted model responses. |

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

In another terminal at the repository root, check readiness and run the integration tests against the local databases. Use disposable test databases. The suite resets the test catalog and uses the MySQL admin test URLs to recreate `t2s_meta_fixture`. Tests skip databases whose test URLs are unset.

```bash
curl -i http://localhost:8000/readyz
set -a && source .env && set +a
uv run pytest -m integration
```

Start the queue worker separately with `uv run python -m text2sql.jobs.worker`. The package name is `text2sql` and configuration uses the `T2S_` prefix.

</details>

## Inspect a local snapshot

After starting the Compose databases and running the migration above, try the bundled probe table.

```bash
uv run python -m text2sql.metadata sync
uv run python -m text2sql.metadata show --table _t2s_probe
uv run python -m text2sql.metadata structure
uv run python -m text2sql.metadata values build
uv run python -m text2sql.metadata values show
```

Repeat `sync` to see `unchanged=true`. The sample table has no tenant column, so the index skips its text column with `NO_TENANT_KEY`. On a tenant-scoped fixture, try `uv run python -m text2sql.metadata values search 华东精密 --tenant 1001`.

Only `values build` reads business rows. It copies selected values to PostgreSQL. Review column eligibility and tenant configuration before using a real database. The worker accepts `metadata.sync` and `metadata.value_index`. See the [catalog guide](docs/learning/03-metadata-catalog.md) and [acceptance checks](docs/plans/02-metadata-acceptance.md) for details.

## Personal access and schema evolution

After migration, everyone starts with no table grants, including admins. Tenant views still enforce row isolation. Use a bearer key with `GET /api/v1/access/tables` to inspect your own grants and `POST /api/v1/access/requests` to submit a table name and reason. A different admin in your tenant must review the request. See the [request and review examples](docs/plans/personal-table-access.md).

Run `uv run python -m text2sql.metadata sync-and-diff` to compare newly collected schema changes with the active release. Admins can inspect change events and unresolved dependencies at `GET /api/v1/metadata/changes`. Confirming a rename never transfers personal grants. See the [evolution guide](docs/plans/09-evolution.md).

After migration 0010, run `uv run python -m text2sql.metadata reconcile --daily` to queue a check against the active release even when the snapshot is unchanged. Inspect the returned job with `uv run python -m text2sql.metadata reconcile --show 42` using its actual ID. Scheduling is off by default. See the [operations guide](docs/plans/10-schema-reconciliation.md).

## Query UI and release checklist

Run `docker compose -f deployment/compose.yaml --profile app up -d --build --wait` to start the local API and worker alongside the databases. Check `/readyz` and open [the query page](http://127.0.0.1:8000/ui/). The profile migrates the local system database. The default scripted provider has no model replies. A working query requires a seeded demo, an active release, approved personal grants and a configured model. See the [operator guide](docs/learning/11-delivery.md).

For a manual check, sign in with a personal key, request a table, have an administrator approve it, ask a question, choose a clarification, adjust the time range, follow up and submit feedback. Verify a value containing `<script>` stays literal and disconnect to clear the tab session.

Before publishing, run `uv run pytest tests/security -q` and the database-backed checks in [Gateway security](.github/workflows/security.yml) on disposable instances. Require every bypass case to pass, verify the candidate's agent verdict, review per-question regressions and record the reason. See [publication and rollback](docs/plans/09-publication.md).

## Further reading

The [enterprise pilot roadmap](docs/plans/enterprise-readiness.md) tracks authorization, release evidence, recovery drills and schema drift. The [design notes](docs/research/08-enterprise-evolution.md) distinguish the current manual checks from proposed automation.

[Architecture and roadmap](docs/architecture.md) · [Implementation plans](docs/plans/) · [Research](docs/research/README.md) · [Engineering notes](docs/learning/README.md) · [Development checks](AGENTS.md)
