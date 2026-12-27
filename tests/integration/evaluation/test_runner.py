import json
from collections.abc import Mapping
from contextlib import ExitStack, closing
from datetime import date
from pathlib import Path
from unittest.mock import patch

import pytest
from pydantic import SecretStr
from sqlalchemy import Connection, Engine, create_engine, event, make_url, select
from sqlalchemy.engine import ExecutionContext

from tests.integration.conftest import REPO_ROOT, require_env
from tests.integration.evaluation.agent_checks import (
    verify_agent_predictor,
    verify_compiled_execution,
    verify_demo_examples,
)
from tests.integration.evaluation.compiler_checks import verify_windows_and_nested
from tests.integration.evaluation.fallback_checks import verify_fallback
from text2sql.agent.entities import EntityResolver
from text2sql.agent.understanding import EntityMention
from text2sql.core.config import get_settings
from text2sql.db.system import session_scope
from text2sql.evaluation.dataset import Target
from text2sql.evaluation.executor import FixtureExecutor
from text2sql.evaluation.models import EvalResult, EvalRun
from text2sql.evaluation.predictors.base import EvalItem, Prediction, RunContext
from text2sql.evaluation.predictors.gold_ir import GoldIrPredictor
from text2sql.evaluation.runner import run
from text2sql.evaluation.synthetic.fingerprint import Fingerprint
from text2sql.evaluation.synthetic.seed import tenant_url
from text2sql.metadata.catalog.repository import save_snapshot
from text2sql.metadata.collector.mysql import collect_snapshot
from text2sql.metadata.release import create_release
from text2sql.planner.context import CompileContext
from text2sql.release.builder import build_candidate_release
from text2sql.release.bundle import load_bundle

pytestmark = pytest.mark.integration


@pytest.mark.parametrize("target", ["mysql57", "mysql80"])
def test_gold_roundtrip_and_changed_fingerprint(
    migrated_db: Engine,
    target: Target,
    tmp_path: Path,
    demo_fingerprints: Mapping[str, Fingerprint],
) -> None:
    if require_env("T2S_TEST_SEED_DEMO") != "1":
        pytest.skip("demo disabled")
    admin = make_url(require_env(f"T2S_TEST_{target.upper()}_ADMIN_URL"))
    url = require_env(f"T2S_TEST_{target.upper()}_URL")
    settings = get_settings()
    settings.datasource_id = "eval_" + target
    settings.business_db_url = SecretStr(url)
    settings.eval_tenant_db_urls = {
        "1001": SecretStr(tenant_url(admin, 1001).render_as_string(hide_password=False))
    }
    engine = create_engine(url)
    try:
        data = collect_snapshot(engine, settings.datasource_id)
    finally:
        engine.dispose()
    with session_scope() as session:
        sid = save_snapshot(session, data).snapshot_id
        rid = create_release(
            session, datasource_id=settings.datasource_id, snapshot_id=sid, created_by="test"
        )
    root = REPO_ROOT / "benchmarks/acceptance"
    result = run(target=target, release_id=rid, root=root, output=tmp_path)
    assert result.status == "COMPLETED"
    assert result.summary["execution_accuracy"] == 1.0
    assert result.summary["stage"] is None
    assert result.summary["counts"]["skipped"] == 3
    assert result.summary["counts"]["errors"] == 0
    assert result.verdict != "PASS"
    with session_scope() as session:
        assert session.get(EvalRun, result.id)
        assert len(session.scalars(select(EvalResult).filter_by(run_id=result.id)).all()) == 50
    for filename in ("report.md", "report.json"):
        assert (tmp_path / str(result.id) / filename).is_file()
    with patch("text2sql.evaluation.runner.fingerprint", side_effect=["a" * 64, "b" * 64]):
        changed = run(
            target=target, release_id=rid, root=root, output=tmp_path, questions=["acc_001"]
        )
        assert changed.status == "INVALID" and changed.verdict != "PASS"
    with pytest.raises(ValueError, match="datasource"):
        run(target=target, release_id=rid, root=root, output=tmp_path, distractors=100)

    class BrokenFirst:
        name = "broken_first"

        def predict(self, item: EvalItem, ctx: RunContext) -> Prediction:
            if item.question.id == "acc_001":
                raise RuntimeError("sensitive driver message")
            return Prediction("ANSWER", sql=item.question.sql_for(item.target))

    failed = run(
        target=target,
        release_id=rid,
        root=root,
        output=tmp_path,
        predictor=BrokenFirst(),
        questions=["acc_001", "acc_002"],
    )
    assert failed.summary["counts"]["errors"] == 1
    assert failed.summary["execution_accuracy"] == 0.5
    report = (tmp_path / str(failed.id) / "report.json").read_text()
    assert "sensitive driver message" not in report
    assert "RuntimeError" in report
    assert json.loads(report)["changes"]["new_failures"] == ["acc_001"]
    with ExitStack() as stack:
        executor = FixtureExecutor(stack, target)
        with pytest.raises(ValueError, match="row limit"):
            executor.execute(1001, "SELECT id FROM t_work_process")
        assert executor.execute(1001, "SELECT 1").rows == ((1,),)
        settings.eval_tenant_db_urls["1002"] = settings.eval_tenant_db_urls["1001"]
        with pytest.raises(ValueError, match="account"):
            executor.execute(1002, "SELECT 1")

    with session_scope() as session:
        candidate = build_candidate_release(
            session,
            datasource_id=settings.datasource_id,
            semantic_dir=REPO_ROOT / "semantic_definitions/ticket_demo",
            created_by="test",
        )
    compiled = run(
        target=target, release_id=candidate, root=root, output=tmp_path, predictor=GoldIrPredictor()
    )
    with session_scope() as session:
        rows = session.scalars(select(EvalResult).filter_by(run_id=compiled.id)).all()
    assert compiled.status == "COMPLETED"
    assert compiled.summary["counts"]["skipped"] == 7
    assert compiled.summary["counts"]["errors"] == 0
    assert {row.question_id: row.compare_reason for row in rows if row.result_match is False} == {}
    assert sum(row.result_match is True for row in rows) == 43
    assert compiled.verdict == "NOT_EVALUATED"
    with session_scope() as session:
        bundle = load_bundle(session, candidate)
    verify_windows_and_nested(bundle, target)

    from tests.integration.evaluation.access_checks import verify_access
    from text2sql.execution.errors import GatewayError
    from text2sql.execution.gateway import Gateway
    from text2sql.metadata.stale import StaleSet
    from text2sql.sql.validator.pipeline import ExecutionRequest

    settings.tenant_db_urls = dict(settings.eval_tenant_db_urls)
    settings.explain_db_url = SecretStr(
        admin.set(
            username="t2s_explain",
            password="t2s_explain_local_only",  # noqa: S106 - local synthetic account
            database="t2s_business",  # noqa: S106 - synthetic local account
        ).render_as_string(hide_password=False)
    )
    verify_fallback(bundle)
    verify_agent_predictor(bundle, tmp_path)
    gateway = Gateway(settings)
    try:
        actor, viewer = verify_access(bundle, gateway)
        verify_compiled_execution(bundle, gateway, actor)
        verify_demo_examples(bundle, gateway, actor)
        request = ExecutionRequest(
            "SELECT id FROM t_work_order ORDER BY id",
            actor,
            bundle,
            StaleSet(frozenset()),
            "IR",
            "gateway-fixture",
            2,
        )
        checked = gateway.check(request)
        assert checked.explain.max_rows_product > 0
        identities: list[str] = []

        def observe_session(
            conn: Connection,
            cursor: object,
            statement: str,
            parameters: object,
            context: ExecutionContext,
            executemany: bool,
        ) -> None:
            # Inspect the actual checkout immediately before the streaming
            # SELECT. A separate engine could prove a different account works
            # while missing a regression in Gateway's connection selection.
            if context.execution_options.get("stream_results"):
                with closing(conn.connection.cursor()) as probe:
                    probe.execute("SELECT CURRENT_USER()")
                    row = probe.fetchone()
                    assert row is not None
                    identities.append(row[0].split("@")[0])

        tenant_engine = gateway.pools.engine(1001)
        event.listen(tenant_engine, "before_cursor_execute", observe_session)
        try:
            executed = gateway.execute(request)
        finally:
            event.remove(tenant_engine, "before_cursor_execute", observe_session)
        assert identities == ["t2s_t1001"]
        assert executed.row_count == 2 and executed.truncated and executed.audit_id > 0
        # Both names originate in the synthetic fixture. The gateway must
        # confirm duplicates before any candidate can use a customer key.
        with session_scope() as session:
            customers = EntityResolver(
                CompileContext(bundle, request.stale, date(2026, 6, 30), 100),
                session,
                gateway,
                request.principal,
                "fixture-entities",
                "华东精密有限公司、示例企业002、未登记企业",
            )
            unique = customers.lookup(EntityMention(dimension="customer", text="华东精密有限公司"))
            assert len(unique) == 1 and unique[0].label == "华东精密有限公司"
            duplicate = customers.lookup(EntityMention(dimension="customer", text="示例企业002"))
            assert len(duplicate) == 2 and duplicate[0].key != duplicate[1].key
            from text2sql.core.errors import AppError

            with pytest.raises(AppError) as missing:
                customers.lookup(EntityMention(dimension="customer", text="未登记企业"))
            assert missing.value.code == "NOT_FOUND"

        sensitive = ExecutionRequest(
            "SELECT phone FROM t_employee",
            viewer,
            bundle,
            StaleSet(frozenset()),
            "IR",
            "gateway-masking",
            2,
        )
        masked = gateway.execute(sensitive)
        assert masked.columns[0].masked
        assert all("*" in row[0] for row in masked.rows)
        from dataclasses import replace

        with pytest.raises(GatewayError, match="PERMISSION_DENIED"):
            gateway.execute(replace(sensitive, principal=request.principal))
        # Cost failures and missing audit storage must never release rows.
        with patch.object(
            gateway.cost, "explain", side_effect=GatewayError("TIMEOUT", "COST", "timeout")
        ):
            with pytest.raises(GatewayError) as timeout:
                gateway.execute(request)
            assert timeout.value.category == "TIMEOUT" and timeout.value.stage == "COST"
        from text2sql.execution.explain import ExplainSummary

        with (
            patch.object(
                gateway.cost,
                "explain",
                return_value=ExplainSummary((("fixture", 10**9),), 1, False, False),
            ),
            pytest.raises(GatewayError, match="COST_EXCEEDED"),
        ):
            gateway.execute(request)
        from text2sql.core.errors import AppError

        with (
            patch(
                "text2sql.execution.gateway.record_audit",
                side_effect=AppError("INTERNAL_ERROR", "audit", 500),
            ),
            pytest.raises(AppError, match="audit"),
        ):
            gateway.execute(request)
        from text2sql.security.audit import QueryAudit

        with session_scope() as session:
            audited = session.scalars(
                select(QueryAudit).where(QueryAudit.query_id == request.query_id)
            ).all()
        assert {row.error_category for row in audited} >= {None, "TIMEOUT", "COST_EXCEEDED"}
        assert {row.action for row in audited} == {"CHECK", "EXECUTE"}
    finally:
        gateway.close()
