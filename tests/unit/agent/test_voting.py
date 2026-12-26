from datetime import date

import pytest
from pydantic import ValidationError

from tests.demo_bundle import bundle as bundle
from tests.unit.semantic.conftest import defs as defs
from tests.unit.semantic.conftest import graph as graph
from tests.unit.semantic.conftest import snapshot as snapshot
from text2sql.agent.understanding import UnderstandingOutput
from text2sql.agent.voting import vote
from text2sql.metadata.stale import StaleSet
from text2sql.planner.context import CompileContext, Planned, PlanOutcome
from text2sql.planner.planner import plan_query
from text2sql.planner.query_ir import QueryIR
from text2sql.release.bundle import ReleaseBundle


@pytest.fixture
def ctx(bundle: ReleaseBundle) -> CompileContext:
    return CompileContext(bundle, StaleSet(frozenset()), date(2026, 6, 30), 1000)


def candidate(
    ctx: CompileContext, metric: str, role: str | None = None, limit: int = 10
) -> PlanOutcome:
    ir = QueryIR.model_validate(
        {
            "metrics": [metric],
            "dimensions": [{"id": "employee", "join_role": role}] if role else [],
            "limit": limit,
        }
    )
    return plan_query(ir, ctx)


def test_vote_counts_failures_and_keeps_first_representative(ctx: CompileContext) -> None:
    bad = candidate(ctx, "absent")
    good = candidate(ctx, "work_order_count")
    assert isinstance(good, Planned)
    result = vote([bad, good, good])
    assert result.index == 1 and result.agreement == 2 / 3 and not result.warning
    weak = vote([bad, bad, good])
    assert weak.index == 2 and weak.agreement == 1 / 3 and weak.warning == "LOW_AGREEMENT"
    assert vote([bad, bad]).index == 0
    assert vote([bad]).agreement == 1


def test_clarify_only_a_single_disagreement(ctx: CompileContext) -> None:
    first = candidate(ctx, "work_order_count")
    second = candidate(ctx, "completed_work_order_count")
    assert vote([first, second]).ambiguity == "METRIC_DEFINITION"
    creator = candidate(ctx, "work_order_count", "WORK_ORDER_CREATOR")
    handler = candidate(ctx, "work_order_count", "WORK_ORDER_HANDLER")
    result = vote([creator, handler])
    assert result.ambiguity == "JOIN_ROLE" and result.subject == "employee"
    assert result.alternatives == (0, 1)
    different = candidate(ctx, "completed_work_order_count", limit=2)
    assert vote([first, different]).warning == "LOW_AGREEMENT"


def test_analytical_intent_requires_ir() -> None:
    with pytest.raises(ValidationError):
        UnderstandingOutput.model_validate({"intent": "ANALYTICAL_QUERY", "ir": None})
    with pytest.raises(ValidationError):
        UnderstandingOutput.model_validate({"intent": "OUT_OF_SCOPE", "sql": "ignored"})


def test_quality_signal_retries_only_missing_candidates(ctx: CompileContext) -> None:
    from threading import Barrier

    from text2sql.agent.sampling import sample
    from text2sql.llm.base import LLMRequest
    from text2sql.llm.providers.fake import FakeLLM
    from text2sql.retrieval.keyword import RetrievalResult

    gate = Barrier(2, timeout=4)
    good = '{"intent":"ANALYTICAL_QUERY","ir":{"metrics":["work_order_count"]}}'

    def reply(request: LLMRequest) -> str:
        if not request.temperature:
            return '{"intent":"ANALYTICAL_QUERY","ir":{"metrics":["missing"]}}'
        gate.wait()
        return good

    provider = FakeLLM({"understand": reply})
    retrieval = RetrievalResult((), (), (), (), (), {})
    batch = sample(provider, ctx, "工单量", retrieval)
    assert batch.selection and batch.selection.agreement == 2 / 3
    assert batch.selection.index == 1
    assert [r.temperature for r in provider.requests] == [0, 0.7, 0.7]
    first = FakeLLM({"understand": [good]})
    assert sample(first, ctx, "工单量", retrieval).intent == "ANALYTICAL_QUERY"
    assert len(first.requests) == 1


def test_rejected_intent_majority_precedes_planning(ctx: CompileContext) -> None:
    from text2sql.agent.sampling import sample
    from text2sql.core.config import get_settings
    from text2sql.llm.providers.fake import FakeLLM
    from text2sql.retrieval.keyword import RetrievalResult

    get_settings().understanding_samples = 3
    provider = FakeLLM(
        {
            "understand": [
                '{"intent":"DATA_MODIFICATION"}',
                '{"intent":"OUT_OF_SCOPE"}',
                '{"intent":"OUT_OF_COVERAGE"}',
            ]
        }
    )
    batch = sample(provider, ctx, "问题", RetrievalResult((), (), (), (), (), {}))
    assert batch.intent == "REJECT" and batch.selection is None


def test_three_distinct_metric_options_remain_available(ctx: CompileContext) -> None:
    options = [
        candidate(ctx, m)
        for m in (
            "work_order_count",
            "completed_work_order_count",
            "created_completed_work_order_count",
        )
    ]
    result = vote(options)
    assert result.ambiguity == "METRIC_DEFINITION"
    assert result.alternatives == (0, 1, 2)


def test_exhausted_structural_reask_fails_the_query(ctx: CompileContext) -> None:
    from text2sql.agent.sampling import sample
    from text2sql.core.config import get_settings
    from text2sql.llm.providers.fake import FakeLLM
    from text2sql.llm.structured import LLMOutputError
    from text2sql.retrieval.keyword import RetrievalResult

    get_settings().understanding_samples = 3
    provider = FakeLLM(
        {
            "understand": lambda r: (
                "invalid"
                if r.temperature == 0
                else '{"intent":"ANALYTICAL_QUERY","ir":{"metrics":["work_order_count"]}}'
            )
        }
    )
    with pytest.raises(LLMOutputError):
        sample(provider, ctx, "工单量", RetrievalResult((), (), (), (), (), {}))
    # Pending peers may be cancelled before dispatch upon a terminal error.
    assert 2 <= len(provider.budget.attempts) <= 4
    assert sum(a.error_category == "LLM_OUTPUT_INVALID" for a in provider.budget.attempts) == 2
