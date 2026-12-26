from datetime import date
from unittest.mock import Mock, patch

import pytest
from sqlalchemy.orm import Session

from tests.demo_bundle import bundle as bundle
from tests.unit.semantic.conftest import defs as defs
from tests.unit.semantic.conftest import graph as graph
from tests.unit.semantic.conftest import snapshot as snapshot
from text2sql.agent.entities import EntityResolver
from text2sql.agent.understanding import EntityMention
from text2sql.core.errors import AppError
from text2sql.execution.gateway import Gateway
from text2sql.metadata.catalog.value_store import ValueHit
from text2sql.metadata.stale import StaleSet
from text2sql.planner.context import CompileContext
from text2sql.planner.query_ir import QueryIR
from text2sql.release.bundle import ReleaseBundle
from text2sql.security.principals import Principal

LIVE = StaleSet(frozenset())
MENTION = EntityMention(dimension="customer", text="华东精密")


def resolver(bundle: ReleaseBundle, gateway: Gateway, stale: StaleSet = LIVE) -> EntityResolver:
    ctx = CompileContext(bundle, stale, date(2026, 6, 30), 100)
    return EntityResolver(
        ctx,
        Mock(spec=Session),
        gateway,
        Principal(1, "demo", 1001, "analyst"),
        "q",
        "华东精密的工单数",
    )


def test_gateway_confirms_key_and_lookup_is_shared(bundle: ReleaseBundle) -> None:
    gateway = Mock(spec=Gateway)
    gateway.execute.return_value.rows = ((73, "华东精密有限公司"),)
    gateway.execute.return_value.truncated = False
    ir = QueryIR.model_validate(
        {
            "metrics": ["work_order_count"],
            "filters": [{"dimension": "customer", "op": "=", "values": []}],
        }
    )
    hit = ValueHit("t_customer.customer_name", "华东精密有限公司", 0.9, False)
    with patch("text2sql.agent.entities.search_values", return_value=[hit]) as search:
        service = resolver(bundle, gateway)
        result = service.resolve(ir, [MENTION])
        assert service.resolve(ir, [MENTION]) == result
        assert search.call_count == gateway.execute.call_count == 1
        assert search.call_args.kwargs["tenant_key"] == "1001"
        assert search.call_args.kwargs["columns"] == {"t_customer.customer_name"}
    assert not ir.filters[0].values
    assert result.ir.filters[0].values == [73] and result.ir.filters[0].match_on == "key"
    assert result.warnings and "有限公司" in result.warnings[0]
    request = gateway.execute.call_args.args[0]
    assert request.plan_mode == "IR" and request.principal.tenant_id == 1001
    assert " IN " in request.sql and "is_deleted" in request.sql and "LIMIT 11" in request.sql


def test_invalid_or_stale_mentions_do_not_trigger_io(bundle: ReleaseBundle) -> None:
    gateway = Mock(spec=Gateway)
    with patch("text2sql.agent.entities.search_values") as search:
        for mention in (
            EntityMention(dimension="tag", text="华东精密"),
            EntityMention(dimension="customer", text="其他"),
        ):
            with pytest.raises(AppError):
                resolver(bundle, gateway).lookup(mention)
        with pytest.raises(AppError):
            resolver(
                bundle, gateway, StaleSet(frozenset({("COLUMN", "t_customer.customer_name")}))
            ).lookup(MENTION)
        search.assert_not_called()
        gateway.execute.assert_not_called()


def test_sample_confirms_entity_once_before_voting(bundle: ReleaseBundle) -> None:
    from text2sql.agent.sampling import sample
    from text2sql.core.config import get_settings
    from text2sql.llm.providers.fake import FakeLLM
    from text2sql.planner.context import Planned
    from text2sql.retrieval.keyword import RetrievalResult

    settings = get_settings()
    settings.understanding_samples = 3
    gateway = Mock(spec=Gateway)
    gateway.execute.return_value.rows = ((73, "华东精密有限公司"),)
    gateway.execute.return_value.truncated = False
    service = resolver(bundle, gateway)
    reply = """{"intent":"ANALYTICAL_QUERY","ir":{"metrics":["work_order_count"],
    "filters":[{"dimension":"customer","op":"=","values":[]}]},
    "entity_mentions":[{"dimension":"customer","text":"华东精密"}]}"""
    with patch("text2sql.agent.entities.search_values", return_value=[]):
        batch = sample(
            FakeLLM({"understand": [reply] * 3}),
            service.ctx,
            service.question,
            RetrievalResult((), (), (), (), (), {}),
            entities=service,
        )
    assert batch.selection and batch.selection.agreement == 1
    assert gateway.execute.call_count == 1
    assert all(isinstance(o, Planned) for o in batch.outcomes)
    assert batch.resolutions[0] and batch.resolutions[0].ir.filters[0].values == [73]
