# AGENTS.md

Guidance for AI coding agents (Cursor, Codex, Claude Code, etc.) working in this repository.

## Project

A production-grade Text2SQL Agent: users ask questions in natural language (mostly Chinese); the system understands business semantics, plans a query, generates and validates SQL, executes it safely, and returns traceable results.

**Status: Specs 01–07 have implementations and synthetic test coverage.** Spec 08 now includes the product LangGraph, query persistence, and a local ask CLI. The PostgreSQL worker supports lease renewal, metadata sync and tenant-scoped value indexing. The catalog includes immutable snapshots, stable identities, comment reviews, release pointers, STALE marks and structural summaries. Evaluation includes draft acceptance fixtures and gold SQL checks. Verified join graphs and semantic definitions assemble candidate releases. The deterministic planner and MySQL compiler are available through the gold IR evaluator. Gateway validation, cost checks, tenant execution and audit are tested on MySQL 5.7 and 8.0. The temporary echo route is retired. HTTP query routes are pending. Further code follows the 6-week MVP plan in `docs/architecture.md` (chapter 23) and the sub-project specs.

## Source of truth

- `docs/architecture.md` — the revised architecture spec (Chinese). **This is authoritative.** Read the relevant chapter before implementing a module. Lines marked `修订：` are deliberate changes from the original; follow them.
- `docs/spec-original.md` — the original spec, kept for reference only. Do not implement from it where it conflicts with `architecture.md`.
- `docs/research/` — dated research notes (Chinese) on industry systems and papers, with proposals for our specs. Not authoritative: a proposal applies only once it is written into `architecture.md` or a spec. Check it before redesigning retrieval, the semantic layer, or evaluation.
- `docs/learning/` — study notes (Chinese) explaining tricky parts of the implementation. Not authoritative; update them when the code they explain changes.
- If code and the spec disagree, stop and flag it rather than silently picking one. If you change a design decision, update `docs/architecture.md` in the same change.

## Spec-driven development

All work is split into sub-project specs under `docs/specs/` (01 foundation, 02 metadata, 03 eval, 04 join-graph, 05 semantic, 06 ir-compiler, 07 gateway, 08 agent, 09 delivery), each with an implementation plan under `docs/plans/`.

- Only implement against a spec whose status is **已确认 (approved)**. Do not start a sub-project whose spec is still a draft.
- Build only what the spec lists. Items in a spec's "本期不做" section are out of scope even if they look easy.
- If implementation shows the spec is wrong or incomplete, stop and update the spec first (and get it re-approved), then the code.
- Each PR names the spec and the acceptance criteria it covers.

## Tech stack

- Python, FastAPI (API), LangGraph (agent orchestration), SQLGlot (SQL parsing / validation / generation)
- PostgreSQL + pgvector: system metadata, snapshots, semantic definitions, audit, and the job queue (no Redis / Celery in the MVP)
- MySQL: the business database, accessed **read-only through a replica**. Support both 5.7 and 8.0; dialect features (CTE, window functions, etc.) must be gated by the detected server version.

## Planned layout

See `docs/architecture.md` chapter 18 for the full tree. Top level: `apps/` (api, worker, frontend), `src/text2sql/` (core, api, db, jobs, agent, clarify, llm, metadata, retrieval, graph, semantic, planner, sql, execution, security, evaluation, observability), `prompts/`, `tests/`, `docs/`. Metric definitions live as YAML in `semantic_definitions/` and change only through reviewed PRs.

Only create directories when the module is actually being built; the MVP deliberately skips vector retrieval, rerankers, the embedding worker, and OpenTelemetry tracing.

## Non-negotiable design rules

1. **The LLM does not write SQL directly on the main path.** It produces a structured Query IR; the planner/compiler turns IR into SQL. The only exception is the fallback channel (LLM-written SQL + strict validation), which must be counted in `fallback_ratio`.
2. **The LLM never invents metrics.** Metrics, dimensions, and business terms come from the semantic layer. If a definition is missing or ambiguous, ask a clarifying question or state the assumed definition in the answer.
3. **Joins come from the Join Graph**, using only VERIFIED edges in the MVP. A many-to-one relationship needs PK/UK evidence or human confirmation. Always run fan-out detection before aggregating across joins.
4. **Security is layered.** The first line is the read-only replica plus tenant-scoped views/accounts. AST rewriting (row/column policies) is the second line, never the only one. Every query goes through the Execution Gateway: timeouts, row limits, masking, audit.
5. **Forbidden SQL:** any write or DDL, `FOR UPDATE`, `SLEEP`, `BENCHMARK`, `LOAD_FILE`, `INTO OUTFILE`, access to `information_schema` / system schemas, multiple statements, and `EXPLAIN ANALYZE` (it actually executes the query). Plain `EXPLAIN` is allowed for cost checks.
6. **Treat metadata and data as untrusted input to the LLM.** Column comments, sample values, and query results may contain prompt injection. Keep them in clearly delimited context, and never let them change instructions or permissions.
7. **Schema metadata is versioned.** Snapshots are immutable and published atomically via a release pointer. Queries record which release they ran against.
8. **Every request carries a `trace_id`** through logs, audit records, and results.

## Testing and evaluation

- Every validator or security rule ships with tests, including bypass attempts. The security bypass suite (`tests/security/`) must pass in CI.
- Behaviour changes to understanding, planning, or SQL generation must be checked against the evaluation set (starting with the 50-question acceptance set in chapter 22), comparing execution results rather than SQL text.
- Commands (Python 3.12 via uv; add dependencies only with `uv add`):
  - Lint/format/types: `uv run ruff check .`, `uv run ruff format --check .`, `uv run mypy`
  - Unit tests (no databases): `uv run pytest`
  - Local databases: `docker compose -f deployment/compose.yaml up -d` (app services live under `--profile app`, added by Spec 09)
  - Metadata CLI: `uv run python -m text2sql.metadata --help`. Integration tests recreate `t2s_meta_fixture` with `T2S_TEST_MYSQL57_ADMIN_URL` and `T2S_TEST_MYSQL80_ADMIN_URL`.
  - Migrations: `uv run alembic upgrade head`
  - API: `uv run uvicorn apps.api.main:app --no-access-log`; worker: `uv run python -m text2sql.jobs.worker`
  - Integration tests: `set -a && source .env && set +a && uv run pytest -m integration` (tests skip when `T2S_TEST_*` URLs are unset)
- The business MySQL account `t2s_ro` (`T2S_BUSINESS_DB_URL`) is only for metadata collection (including the Spec 02 value index, which reads distinct values of filtered low-cardinality columns) and `/readyz`; never execute user SQL with it.

## Environment and commands

- Python **3.12** (pinned in `.python-version`; `requires-python = ">=3.12,<3.13"`).
- Dependencies and the virtualenv are managed with **uv**. Do not use pip, conda, or Poetry, and do not edit `uv.lock` by hand.
- Package code lives in `src/text2sql/` (src layout). Keep settings and shared error codes in `core/`, logging and trace context in `observability/`, and HTTP error responses in `api/`. Mirror these packages under `tests/unit/`.

```bash
uv sync                      # create .venv and install all deps (incl. dev)
uv add <pkg>                 # add a runtime dependency
uv add --dev <pkg>           # add a dev dependency
uv run ruff check .          # lint
uv run ruff format .         # format (use --check in CI)
uv run mypy                  # type check (strict, src + apps + migrations + tests)
uv run pytest                # run tests
```

Before finishing a change, run `uv run ruff check . && uv run ruff format --check . && uv run mypy && uv run pytest` and make sure all four pass.

## Conventions

- Follow [Spec 00 §8](docs/specs/00-contracts.md#8-python-工程规范) for Python package boundaries, typing, error handling, and the checks applicable to each change.

- Code, identifiers, commit messages, and PR descriptions in English. User-facing text, prompts for Chinese users, and docs under `docs/` may be in Chinese.
- Keep changes scoped to the current milestone in chapter 23; note out-of-scope ideas in the PR instead of building them.
- Never commit secrets, real connection strings, or real business data. Use `.env` (git-ignored) and synthetic fixtures.
