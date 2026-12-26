import json
from datetime import date

from tests.demo_bundle import bundle as bundle
from tests.unit.semantic.conftest import defs as defs
from tests.unit.semantic.conftest import graph as graph
from tests.unit.semantic.conftest import snapshot as snapshot
from text2sql.agent.entities import Entity, EntityChoice, Resolution
from text2sql.agent.sampling import CandidateBatch, sample
from text2sql.agent.understanding import EntityMention
from text2sql.clarify.ambiguity import clarify
from text2sql.core.config import get_settings
from text2sql.llm.providers.fake import FakeLLM
from text2sql.metadata.stale import StaleSet
from text2sql.planner.context import CompileContext, Planned
from text2sql.planner.ir_edit import apply_edits
from text2sql.planner.planner import plan_query
from text2sql.release.bundle import ReleaseBundle
from text2sql.retrieval.keyword import RetrievalResult


def batch_for(
    bundle: ReleaseBundle,
    *,
    term: str = "",
    metrics: tuple[str, ...] = ("work_order_count",),
    employee: bool = True,
) -> tuple[CompileContext, CandidateBatch]:
    ctx = CompileContext(bundle, StaleSet(frozenset()), date(2026, 6, 30), 100)
    settings = get_settings()
    settings.understanding_samples = len(metrics)
    settings.understanding_samples_on_signal = 1
    replies = [
        json.dumps(
            {
                "intent": "ANALYTICAL_QUERY",
                "ir": {"metrics": [m], "dimensions": ["employee"] if employee else [], "limit": 23},
                "term_mentions": [{"text": term, "term": term}] if term else [],
            }
        )
        for m in metrics
    ]
    return ctx, sample(
        FakeLLM({"understand": replies}),
        ctx,
        term + "工单量",
        RetrievalResult((), (), (), (), (), {}),
    )


def test_employee_role_options_replan(bundle: ReleaseBundle) -> None:
    ctx, batch = batch_for(bundle)
    question = clarify(ctx, batch)
    assert question and question.type == "JOIN_ROLE"
    assert question.default_option_id == "opt_1"
    assert [o.label for o in question.options] == ["按工单创建人", "按工单处理人"]
    for option in question.options:
        changed = apply_edits(question.pending_ir, option.edits)
        assert isinstance(plan_query(changed, ctx), Planned)
    assert question.pending_ir.dimensions[0].join_role is None


def test_priority_entity_then_metric_then_role(bundle: ReleaseBundle) -> None:
    from dataclasses import replace

    from text2sql.planner.query_ir import Filter

    ctx, batch = batch_for(bundle, term="处理效率", metrics=("avg_process_duration",))
    question = clarify(ctx, batch)
    assert question and question.type == "METRIC_DEFINITION"
    pending = question.pending_ir.model_copy(deep=True)
    pending.filters.append(Filter(dimension="customer", op="="))
    choice = EntityChoice(
        EntityMention(dimension="customer", text="客户甲"),
        (Entity(11, "客户甲"), Entity(23, "客户甲")),
    )
    batch = replace(batch, resolutions=(Resolution(pending, (choice,), ()),))
    question = clarify(ctx, batch)
    assert question and question.type == "ENTITY_REFERENCE" and question.default_option_id is None
    assert "23" in question.options[1].label
    edited = apply_edits(question.pending_ir, question.options[1].edits)
    assert edited.filters[0].values == [23] and edited.filters[0].match_on == "key"


def test_metric_disagreement_and_default(bundle: ReleaseBundle) -> None:
    ctx, batch = batch_for(bundle, employee=False, term="工单量")
    assert clarify(ctx, batch) is None
    ctx, batch = batch_for(
        bundle, employee=False, metrics=("work_order_count", "completed_work_order_count")
    )
    question = clarify(ctx, batch)
    assert question and question.type == "METRIC_DEFINITION"
    assert len(question.options) == 2
    assert {apply_edits(question.pending_ir, o.edits).metrics[0] for o in question.options} == {
        "work_order_count",
        "completed_work_order_count",
    }
    assert question.pending_ir.limit == 23
