from datetime import date
from unittest.mock import Mock

import pytest
from sqlalchemy.orm import Session

from tests.demo_bundle import bundle as bundle
from tests.unit.semantic.conftest import defs as defs
from tests.unit.semantic.conftest import graph as graph
from tests.unit.semantic.conftest import snapshot as snapshot
from text2sql.agent.repair import RepairBudget, repair_ir
from text2sql.execution.errors import GatewayError
from text2sql.llm.providers.fake import FakeLLM
from text2sql.metadata.stale import StaleSet
from text2sql.planner.context import CompileContext, PlanError, PlanFailed, Planned
from text2sql.planner.planner import plan_query
from text2sql.planner.query_ir import QueryIR
from text2sql.release.bundle import ReleaseBundle


def test_repair_replans_without_entity_names(bundle: ReleaseBundle) -> None:
    ctx = CompileContext(bundle, StaleSet(frozenset()), date(2026, 6, 30), 10)
    ir = QueryIR.model_validate(
        {
            "metrics": ["unknown-private-name"],
            "fallback": {"reason": "UNSUPPORTED_OPERATOR", "detail": "private-name"},
            "filters": [
                {"dimension": "customer", "op": "=", "values": [1], "labels": ["private-name"]}
            ],
        }
    )
    failed = plan_query(ir, ctx)
    assert isinstance(failed, PlanFailed)
    provider = FakeLLM({"repair_ir": ['{"metrics":["work_order_count"]}']})
    budget = RepairBudget()
    fixed = repair_ir(provider, budget, "工单量", ir, failed)
    assert fixed and isinstance(plan_query(fixed, ctx), Planned)
    assert "private-name" not in str(provider.requests)
    assert not budget.claim("EDGE_NOT_VERIFIED")
    assert repair_ir(provider, budget, "工单量", ir, failed) is None
    assert len(provider.requests) == 1


@pytest.mark.parametrize(
    "failure",
    [
        PlanError("TENANT_KEY_FORBIDDEN", "denied", "/filters"),
        PlanError("SENSITIVE_COLUMN_FORBIDDEN", "denied", "/filters"),
        PlanError("OBJECT_STALE", "stale", "/metrics"),
        PlanError("AMBIGUOUS_JOIN_ROLE", "ambiguous", "/dimensions"),
        PlanError("UNSUPPORTED_ON_VERSION", "version", "/window"),
    ],
)
def test_nonrepairable_category_wins_over_flags(failure: PlanError) -> None:
    failed = PlanFailed((PlanError("UNKNOWN_METRIC", "unknown", "/metrics"), failure))
    provider = FakeLLM()
    budget = RepairBudget()
    assert repair_ir(provider, budget, "q", QueryIR(metrics=["x"]), failed) is None
    assert not provider.requests and not budget.categories


@pytest.mark.parametrize(
    ("category", "detail", "kind", "key"),
    [
        (
            "DB_UNKNOWN_COLUMN",
            "1054 DB_UNKNOWN_COLUMN legacy_status",
            "COLUMN",
            "t_work_order.legacy_status",
        ),
        ("DB_UNKNOWN_TABLE", "1146 DB_UNKNOWN_TABLE t_work_order", "TABLE", "t_work_order"),
        ("DB_UNKNOWN_COLUMN", "1054 DB_UNKNOWN_COLUMN", "TABLE", "t_work_order"),
    ],
)
def test_drift_uses_catalog_identifiers_only(
    bundle: ReleaseBundle, category: str, detail: str, kind: str, key: str
) -> None:
    from typing import cast
    from unittest.mock import patch

    from text2sql.execution.drift import record_drift
    from text2sql.execution.errors import ErrorCategory

    session = Mock(spec=Session)
    error = GatewayError(cast(ErrorCategory, category), "EXECUTION", detail)
    with patch("text2sql.execution.drift.mark_stale") as mark:
        record_drift(session, bundle, frozenset({"t_work_order"}), error)
        assert mark.call_count == 1
        assert mark.call_args.kwargs["object_type"] == kind
        assert mark.call_args.kwargs["object_key"] == key
        assert mark.call_args.kwargs["source"] == "EXECUTION_DRIFT"


def test_gateway_version_failure_is_terminal() -> None:
    assert not GatewayError("VERSION_UNSUPPORTED", "AST", "version").retryable


def test_distractor_release_cannot_mark_production_stale(bundle: ReleaseBundle) -> None:
    from dataclasses import replace
    from unittest.mock import patch

    from text2sql.execution.drift import record_drift

    overlay = replace(bundle, datasource_id=f"{bundle.datasource_id}__d20")
    with patch("text2sql.execution.drift.mark_stale") as mark:
        record_drift(
            Mock(spec=Session),
            overlay,
            frozenset({"t_work_order"}),
            GatewayError("DB_UNKNOWN_COLUMN", "EXECUTION", "1054 DB_UNKNOWN_COLUMN"),
        )
        mark.assert_not_called()
