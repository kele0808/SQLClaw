"""Validate, cost-check and execute tenant SQL with fail-closed audit."""

import time
from dataclasses import dataclass
from threading import BoundedSemaphore, Lock
from typing import Any, Literal

from sqlalchemy.exc import SQLAlchemyError

from text2sql.core.config import Settings
from text2sql.db.system import session_scope
from text2sql.execution.connection_pool import TenantPools
from text2sql.execution.cost_checker import CostChecker
from text2sql.execution.drift import record_drift
from text2sql.execution.errors import GatewayError, classify_db_error, sanitize_db_error
from text2sql.execution.explain import ExplainSummary, check_cost
from text2sql.execution.result_masking import mask_rows
from text2sql.security.access import allowed_tables
from text2sql.security.audit import record_audit
from text2sql.sql.validator.pipeline import ExecutionRequest, ValidatedSql, validate_sql


@dataclass(frozen=True)
class ResultColumn:
    name: str
    masked: bool


@dataclass(frozen=True)
class CheckResult:
    validated: ValidatedSql
    explain: ExplainSummary
    warnings: tuple[str, ...]


@dataclass(frozen=True)
class ExecutionResult:
    columns: tuple[ResultColumn, ...]
    rows: tuple[tuple[Any, ...], ...]
    row_count: int
    truncated: bool
    elapsed_ms: int
    executed_sql: str
    explain: ExplainSummary
    warnings: tuple[str, ...]
    audit_id: int


_slots: dict[str, BoundedSemaphore] = {}
_slots_lock = Lock()


class Gateway:
    """Coordinate the policy, cost, execution and durable-audit boundaries.

    The public check result is advisory. execute always starts validation again
    because a caller's earlier check cannot authorize a later execution. Raw
    database rows stay local until masking and audit commit both succeed.
    """

    def __init__(self, settings: Settings):
        self.settings = settings
        self.pools = TenantPools(settings)
        self.cost = CostChecker(settings)
        with _slots_lock:
            self.slots = _slots.setdefault(
                settings.datasource_id, BoundedSemaphore(settings.datasource_max_concurrency)
            )

    def close(self) -> None:
        self.pools.close()
        self.cost.close()

    def check(self, req: ExecutionRequest) -> CheckResult:
        result = self._run(req, "CHECK")
        if not isinstance(result, CheckResult):
            raise RuntimeError("unexpected gateway result")
        return result

    def execute(self, req: ExecutionRequest) -> ExecutionResult:
        result = self._run(req, "EXECUTE")
        if not isinstance(result, ExecutionResult):
            raise RuntimeError("unexpected gateway result")
        return result

    def _validate(self, req: ExecutionRequest) -> ValidatedSql:
        """Only the isolated evaluation gateway may admit model SQL."""
        if req.plan_mode != "IR":
            raise GatewayError("PERMISSION_DENIED", "PERMISSION", "产品通道仅接受结构化查询")
        return validate_sql(req, self.settings)

    def _authorize_tables(self, req: ExecutionRequest, checked: ValidatedSql) -> None:
        # Retrieval scope and role never confer access to a physical table.
        with session_scope() as session:
            allowed = allowed_tables(session, req.principal, req.bundle)
        if not checked.tables.issubset(allowed):
            raise GatewayError("TABLE_ACCESS_REQUIRED", "PERMISSION", "请申请表权限")

    def _run(
        self, req: ExecutionRequest, action: Literal["CHECK", "EXECUTE"]
    ) -> CheckResult | ExecutionResult:
        started = time.monotonic()
        stage: Literal["COST", "EXECUTION"] = "COST"
        checked = None
        summary = None
        rows: tuple[tuple[Any, ...], ...] = ()
        columns: tuple[ResultColumn, ...] = ()
        truncated = False
        error = None
        acquired = False
        try:
            # A process serves one configured data source. The request cannot
            # redirect the trusted cost account by supplying another bundle.
            if req.bundle.datasource_id != self.settings.datasource_id:
                raise GatewayError("PERMISSION_DENIED", "PERMISSION", "数据源不匹配")
            checked = self._validate(req)
            self._authorize_tables(req, checked)
            acquired = self.slots.acquire(timeout=req.timeout(2))
            if not acquired:
                raise GatewayError("TOO_BUSY", "EXECUTION", "查询繁忙")
            with self.pools.connection(req.principal.tenant_id) as conn:
                if (
                    conn.dialect.server_version_info is None
                    or conn.dialect.server_version_info[:3] != req.bundle.db_version
                ):
                    raise GatewayError("VERSION_UNSUPPORTED", "AST", "连接版本与元数据不一致")

                # CostChecker uses its own account and fully bound tenant
                # views. This checked tenant connection is retained exclusively
                # for the eventual ordinary SELECT after cost acceptance.
                summary = self.cost.explain(checked, req)
                warnings = tuple(check_cost(summary, self.settings))
                if action == "EXECUTE":
                    # An administrator may have revoked access during EXPLAIN.
                    self._authorize_tables(req, checked)
                    stage = "EXECUTION"

                    def fetch() -> tuple[tuple[str, ...], tuple[tuple[Any, ...], ...]]:
                        with conn.exec_driver_sql(
                            checked.sql,
                            execution_options={"stream_results": True, "no_parameters": True},
                        ) as result:
                            return tuple(result.keys()), tuple(
                                tuple(row) for row in result.fetchmany(req.max_rows + 1)
                            )

                    names, data = self.pools.run(
                        conn,
                        req.principal.tenant_id,
                        req.timeout(self.settings.query_timeout_s),
                        fetch,
                    )
                    truncated = len(data) > req.max_rows
                    rows = mask_rows(data[: req.max_rows], checked.pii_projections)
                    columns = tuple(
                        ResultColumn(name, i in checked.pii_projections)
                        for i, name in enumerate(names)
                    )
        except GatewayError as exc:
            error = exc
            if exc.category == "TIMEOUT" and stage == "COST":
                error = GatewayError("TIMEOUT", "COST", "执行计划检查超时")
        except SQLAlchemyError as exc:
            args: tuple[Any, ...] = getattr(getattr(exc, "orig", None), "args", ())
            errno = args[0] if args and isinstance(args[0], int) else 0
            message = str(args[1]) if len(args) > 1 else ""
            error = GatewayError(
                classify_db_error(errno),
                stage,
                sanitize_db_error(errno, message, req.bundle.snapshot),
            )
        except Exception:
            error = GatewayError("DB_ERROR", stage, "查询处理失败")
        finally:
            if acquired:
                self.slots.release()
        elapsed = round((time.monotonic() - started) * 1000)
        # Commit audit before releasing any successful result to the caller.
        # This independent system-DB transaction also records rejected requests
        # after the MySQL connection has been closed or invalidated.
        audit = record_audit(
            req,
            action=action,
            elapsed_ms=elapsed,
            executed_sql=checked.sql if checked else None,
            error=error,
            explain=summary,
            row_count=len(rows) if action == "EXECUTE" and error is None else None,
            truncated=truncated,
        )
        if error:
            # Commit drift independently of the request transaction. Only
            # post-validation server failures can invalidate catalog objects.
            if checked and error.category in {"DB_UNKNOWN_TABLE", "DB_UNKNOWN_COLUMN"}:
                with session_scope() as session:
                    record_drift(session, req.bundle, checked.tables, error)
            raise error
        if checked is None or summary is None:
            raise RuntimeError("missing validated query")
        if action == "CHECK":
            return CheckResult(checked, summary, warnings)
        return ExecutionResult(
            columns, rows, len(rows), truncated, elapsed, checked.sql, summary, warnings, audit
        )
