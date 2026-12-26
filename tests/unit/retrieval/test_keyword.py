from dataclasses import replace
from unittest.mock import Mock, patch

from sqlalchemy.orm import Session

from tests.demo_bundle import bundle as bundle
from tests.unit.semantic.conftest import defs as defs
from tests.unit.semantic.conftest import graph as graph
from tests.unit.semantic.conftest import snapshot as snapshot
from tests.unit.semantic.test_validation import example
from text2sql.core.config import get_settings
from text2sql.metadata.catalog.value_store import ValueHit
from text2sql.metadata.stale import StaleSet
from text2sql.release.bundle import ReleaseBundle
from text2sql.retrieval.keyword import retrieve
from text2sql.semantic.loader import build_semantic_model
from text2sql.semantic.models import SemanticDefinitions

LIVE = StaleSet(frozenset())


def test_longest_match_and_live_dependencies(bundle: ReleaseBundle) -> None:
    session = Mock(spec=Session)
    result = retrieve("已完成工单数", bundle, LIVE, tenant_key=None, session=session)
    assert result.metrics == ("completed_work_order_count",)
    assert result.terms == ("已完成工单数",)
    assert not result.enum_values
    stale = StaleSet(frozenset({("COLUMN", "t_work_order.complete_time")}))
    assert (
        "completed_work_order_count"
        not in retrieve("已完成工单数", bundle, stale, tenant_key=None, session=session).metrics
    )


def test_index_scope_scores_and_residual(bundle: ReleaseBundle) -> None:
    hit = ValueHit("t_customer.customer_name", "华东精密", 1, True)
    private = ValueHit("t_employee.phone", "private", 1, True)
    with patch("text2sql.retrieval.keyword.search_values", return_value=[hit, private]) as search:
        session = Mock(spec=Session)
        retrieve("华东精密", bundle, LIVE, tenant_key=None, session=session)
        search.assert_not_called()
        result = retrieve("华东精密的工单数", bundle, LIVE, tenant_key="1001", session=session)
        args = search.call_args.kwargs
        assert args["tenant_key"] == "1001" and args["limit"] == 10
        assert "工单数" not in args["text_value"]
        assert "t_employee.phone" not in args["columns"]
        assert result.value_hits == (hit,)
        assert result.dimensions == ("customer",)
        assert result.sources["customer"] == ("VALUE",)
        assert result.ranked_tables[:2] == ("t_customer", "t_work_order")
        assert result.scores["t_customer"] == 5


def test_bridge_and_enum(bundle: ReleaseBundle) -> None:
    result = retrieve(
        "按标签查看已解决的工单量", bundle, LIVE, tenant_key=None, session=Mock(spec=Session)
    )
    assert ("t_work_order.status", 3) in result.enum_values
    assert "t_work_order_tag" in result.tables
    assert "t_work_order_tag" not in result.ranked_tables
    assert result.sources["t_work_order_tag"] == ("EXPANSION",)


def test_example_paraphrase_and_disabled_recall(
    bundle: ReleaseBundle, defs: SemanticDefinitions
) -> None:
    ex = example(metrics=["work_order_count"]).model_copy(update={"paraphrases": ("办理事项总量",)})
    model = build_semantic_model(
        defs.model_copy(update={"examples": (ex,)}), bundle.snapshot, bundle.join_graph
    )
    current = replace(bundle, semantic=model)

    def query(text: str) -> tuple[str, ...]:
        return retrieve(text, current, LIVE, tenant_key=None, session=Mock(spec=Session)).examples

    assert query("办理事项总量") == ("ex_demo",)
    assert query("完全不同") == ()
    get_settings().retrieval_example_k = 0
    assert query("办理事项总量") == ()


def test_eight_candidates_make_room_for_verified_bridge(bundle: ReleaseBundle) -> None:
    # The six lower-scoring names include unrelated tables. They must not
    # prevent a verified connection between the two highest-ranked anchors.
    question = (
        "按标签查看工单量 t_customer t_employee t_industry t_department t_tenant t_work_process"
    )
    result = retrieve(question, bundle, LIVE, tenant_key=None, session=Mock(spec=Session))
    assert len(result.ranked_tables) == 8
    assert result.ranked_tables[:2] == ("t_tag", "t_work_order")
    assert len(result.tables) == 8
    assert "t_work_order_tag" in result.tables
    assert "t_work_order_tag" not in result.ranked_tables


def test_role_aliases_recall_employee_without_selecting_a_role(bundle: ReleaseBundle) -> None:
    for name in ("处理人", "创建人"):
        result = retrieve(
            name + "的工单量", bundle, LIVE, tenant_key=None, session=Mock(spec=Session)
        )
        assert "employee" in result.dimensions
        assert "t_employee" in result.ranked_tables
        assert result.matched_text["employee"] == name


def test_table_term_does_not_invent_a_count_metric(bundle: ReleaseBundle) -> None:
    def lookup(stale: StaleSet) -> tuple[str, ...]:
        result = retrieve(
            "有处理记录的工单", bundle, stale, tenant_key=None, session=Mock(spec=Session)
        )
        assert "process_record_count" not in result.metrics
        return result.ranked_tables

    assert "t_work_process" in lookup(LIVE)
    assert "t_work_process" not in lookup(StaleSet(frozenset({("TABLE", "t_work_process")})))
