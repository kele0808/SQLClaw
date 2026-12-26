from dataclasses import replace
from datetime import date

from tests.demo_bundle import bundle as bundle
from tests.unit.semantic.conftest import defs as defs
from tests.unit.semantic.conftest import graph as graph
from tests.unit.semantic.conftest import snapshot as snapshot
from tests.unit.semantic.test_validation import example
from text2sql.agent.understanding import understand_candidate
from text2sql.llm.providers.fake import FakeLLM
from text2sql.metadata.catalog.value_store import ValueHit
from text2sql.metadata.stale import StaleSet
from text2sql.planner.context import CompileContext
from text2sql.release.bundle import ReleaseBundle
from text2sql.retrieval.keyword import RetrievalResult
from text2sql.semantic.loader import build_semantic_model
from text2sql.semantic.models import SemanticDefinitions


def test_small_catalog_rotates_verified_examples_and_filters_values(
    bundle: ReleaseBundle, defs: SemanticDefinitions
) -> None:
    ex = example(metrics=["work_order_count"])
    model = build_semantic_model(
        defs.model_copy(update={"examples": (ex,)}), bundle.snapshot, bundle.join_graph
    )
    ctx = CompileContext(
        replace(bundle, semantic=model),
        StaleSet(frozenset({("METRIC", "customer_count")})),
        date(2026, 6, 30),
        100,
    )
    retrieval = RetrievalResult(
        ("work_order_count",),
        (),
        (),
        (),
        (),
        {},
        examples=(ex.id,),
        value_hits=(
            ValueHit("t_customer.customer_name", "候选企业", 1, True),
            ValueHit("t_employee.phone", "sensitive-sentinel", 1, True),
        ),
    )
    provider = FakeLLM(
        {
            "understand": lambda req: (
                '{"intent":"ANALYTICAL_QUERY","ir":{"metrics":["work_order_count"]}}'
            )
        }
    )
    for index in (0, 1):
        output = understand_candidate(provider, ctx, "工单量", retrieval, index=index)
        assert output.ir and output.ir.metrics == ["work_order_count"]
        request = provider.requests[index]
        data = " ".join(m.content for m in request.messages[1:])
        assert "候选企业" in data and "未经确认" in data and "sensitive-sentinel" not in data
        assert "customer_count" not in data and "avg_process_duration" in data
        assert "WORK_ORDER_CREATOR" in data and "2026-06-30" in data
        assert ("演示问题" in data) == (index == 0)
        assert request.temperature == (0 if index == 0 else 0.7)


def test_external_context_omits_index_values_until_egress_is_approved(
    bundle: ReleaseBundle,
) -> None:
    ctx = CompileContext(bundle, StaleSet(frozenset()), date(2026, 6, 30), 100)
    result = RetrievalResult(
        (),
        (),
        (),
        (),
        (),
        {},
        value_hits=(ValueHit("t_customer.customer_name", "private-index-hit", 1, True),),
    )
    provider = FakeLLM({"understand": ['{"intent":"OUT_OF_COVERAGE"}']})
    provider.name = "openai_compatible"
    understand_candidate(provider, ctx, "工单量", result, index=0)
    assert "private-index-hit" not in str(provider.requests)
