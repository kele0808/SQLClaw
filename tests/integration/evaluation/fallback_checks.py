"""Exercise model SQL via real tenant views and verify independent audit rows."""

import json
from datetime import date
from uuid import uuid4

import pytest
from sqlalchemy import select

from text2sql.agent.fallback import run_fallback
from text2sql.agent.results import describe_result
from text2sql.db.system import session_scope
from text2sql.evaluation.executor import fingerprint
from text2sql.evaluation.fallback import EvaluationGateway
from text2sql.execution.errors import GatewayError
from text2sql.llm.providers.fake import FakeLLM
from text2sql.metadata.snapshot import target_key
from text2sql.metadata.stale import StaleSet
from text2sql.planner.context import CompileContext, Unsupported
from text2sql.release.bundle import ReleaseBundle
from text2sql.retrieval.keyword import RetrievalResult
from text2sql.security.audit import QueryAudit
from text2sql.security.principals import Principal


def _reply(sql: str) -> str:
    return json.dumps({"sql": sql, "summary": "synthetic"})


def verify_fallback(bundle: ReleaseBundle) -> None:
    actor = Principal(0, "eval", 1001, "analyst")
    gateway = EvaluationGateway(bundle, actor, fingerprint(target_key(bundle.db_version)))
    ctx = CompileContext(bundle, StaleSet(frozenset()), date(2026, 6, 30), 10)
    retrieved = RetrievalResult((), (), (), (), ("t_work_order",), {})
    reason = Unsupported("METRIC_NOT_DEFINED", "test")
    query_id = uuid4().hex
    try:
        with session_scope() as session:
            provider = FakeLLM(
                {
                    "fallback_sql": [_reply("SELECT d.id FROM (SELECT id FROM t_employee) AS d")],
                    "repair_sql": [
                        _reply("SELECT COUNT(*) AS n FROM t_work_order WHERE is_deleted=0")
                    ],
                },
                isolated_evaluation=True,
            )
            result = run_fallback(
                reason,
                provider,
                ctx,
                "工单量",
                retrieved,
                session,
                actor,
                query_id,
                evaluation=gateway,
            )
            assert not result.certified and result.result.rows[0][0] > 0
            assert result.assumptions[0].type == "FALLBACK_SQL" and len(result.warnings) == 2
            report = describe_result(
                result.result, None, None, bundle, assumptions=result.assumptions
            )
            assert "未经认证" in report.label
            assert report.lineage[0].source_tables == ("t_work_order",)
            assert report.lineage[0].aggregation == "COUNT(*)"
            assert result.info.allowed_tables == ["t_work_order"]
            assert [req.task for req in provider.requests] == ["fallback_sql", "repair_sql"]
            assert "t_employee" not in str(provider.requests[0])
            denied = FakeLLM(
                {"fallback_sql": [_reply("SELECT phone FROM t_employee")]}, isolated_evaluation=True
            )
            with pytest.raises(GatewayError, match="PERMISSION_DENIED"):
                run_fallback(
                    reason,
                    denied,
                    ctx,
                    "电话",
                    retrieved,
                    session,
                    actor,
                    query_id,
                    evaluation=gateway,
                )
            assert len(denied.requests) == 1
        with session_scope() as session:
            events = session.scalars(
                select(QueryAudit).filter_by(query_id=query_id).order_by(QueryAudit.id)
            ).all()
            assert [e.error_category for e in events] == [
                "EDGE_NOT_VERIFIED",
                None,
                "PERMISSION_DENIED",
            ]
            assert all(e.plan_mode == "FALLBACK_SQL" for e in events)
            assert events[1].executed_sql == result.result.executed_sql
    finally:
        gateway.close()
