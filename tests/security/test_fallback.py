"""Product requests cannot enable the isolated evaluation path."""

from datetime import date
from unittest.mock import Mock, patch

import pytest
from sqlalchemy.orm import Session

from tests.demo_bundle import bundle as bundle
from tests.unit.semantic.conftest import defs as defs
from tests.unit.semantic.conftest import graph as graph
from tests.unit.semantic.conftest import snapshot as snapshot
from text2sql.core.config import get_settings
from text2sql.core.errors import AppError
from text2sql.execution.errors import GatewayError
from text2sql.execution.gateway import Gateway
from text2sql.llm.providers.fake import FakeLLM
from text2sql.metadata.stale import StaleSet
from text2sql.planner.context import CompileContext, Unsupported
from text2sql.release.bundle import ReleaseBundle
from text2sql.retrieval.keyword import RetrievalResult
from text2sql.security.principals import Principal
from text2sql.sql.validator.pipeline import ExecutionRequest

UNSUPPORTED = Unsupported("UNSUPPORTED_OPERATOR", "unsupported")
ANALYST = Principal(0, "eval", 1001, "analyst")


def test_product_gateway_rejects_model_sql_even_with_eval_identity(bundle: ReleaseBundle) -> None:
    settings = get_settings()
    settings.datasource_id = bundle.datasource_id
    gateway = Gateway(settings)
    req = ExecutionRequest(
        "SELECT id FROM t_work_order",
        ANALYST,
        bundle,
        StaleSet(frozenset()),
        "FALLBACK_SQL",
        "q",
        5,
    )
    with (
        patch("text2sql.execution.gateway.record_audit", return_value=1) as audit,
        patch.object(gateway.pools, "connection") as connect,
        pytest.raises(GatewayError) as caught,
    ):
        gateway.execute(req)
    assert caught.value.category == "PERMISSION_DENIED"
    connect.assert_not_called()
    assert audit.call_args.kwargs["error"] is caught.value


def test_product_abstains_before_generation(bundle: ReleaseBundle) -> None:
    from text2sql.agent.fallback import run_fallback

    provider = FakeLLM(isolated_evaluation=True)
    ctx = CompileContext(bundle, StaleSet(frozenset()), date(2026, 6, 30), 5)
    with pytest.raises(AppError) as caught:
        run_fallback(
            UNSUPPORTED,
            provider,
            ctx,
            "工单量",
            RetrievalResult((), (), (), (), (), {}),
            Mock(spec=Session),
            ANALYST,
            "q",
        )
    assert caught.value.code == "OUT_OF_COVERAGE"
    assert not provider.requests


@pytest.mark.parametrize(
    "failure", ["production", "identity", "tenant", "fingerprint", "datasource"]
)
def test_invalid_fixture_never_authorizes_sql(bundle: ReleaseBundle, failure: str) -> None:
    from pydantic import SecretStr

    from text2sql.evaluation.fallback import EvaluationGateway

    settings = get_settings()
    settings.datasource_id = "unrelated" if failure == "datasource" else bundle.datasource_id
    settings.env = "prod" if failure == "production" else "test"
    settings.business_db_url = SecretStr("mysql+pymysql://t2s_ro@localhost/t2s_business")
    url = SecretStr("mysql+pymysql://t2s_t1001@localhost/t2s_t1001")
    settings.eval_tenant_db_urls = {"1001": url}
    settings.tenant_db_urls = {} if failure == "tenant" else {"1001": url}
    actor = Principal(0, "eval", 1001, "admin") if failure == "identity" else ANALYST
    with (
        patch("text2sql.evaluation.fallback.fingerprint", return_value="d" * 64),
        pytest.raises(AppError),
    ):
        EvaluationGateway(bundle, actor, "c" * 64 if failure == "fingerprint" else "d" * 64)
