from datetime import date
from uuid import uuid4

import pytest

from tests.metadata_factories import make_server, make_snapshot_data
from text2sql.graph.candidates import fk_candidates
from text2sql.graph.loader import JoinGraphLoadError, build_join_graph
from text2sql.graph.models import EdgeEnd, JoinDefinitions, JoinEdge
from text2sql.metadata.snapshot import ColumnInfo, SchemaSnapshot, TableInfo
from text2sql.metadata.stale import StaleSet


@pytest.fixture
def snapshot() -> SchemaSnapshot:
    data = make_snapshot_data(server=make_server(lower_case_table_names=1))
    tables = tuple(
        TableInfo(
            **t.model_dump(exclude={"columns"}),
            object_uuid=uuid4(),
            columns=tuple(ColumnInfo(**c.model_dump(), object_uuid=uuid4()) for c in t.columns),
        )
        for t in data.tables
    )
    return SchemaSnapshot(
        snapshot_id=1, content_hash="a" * 64, **data.model_dump(exclude={"tables"}), tables=tables
    )


@pytest.fixture
def edge(snapshot: SchemaSnapshot) -> JoinEdge:
    (candidate,) = fk_candidates(snapshot, [])
    assert candidate.status == "CANDIDATE" and candidate.evidence == ("FOREIGN_KEY", "PRIMARY_KEY")
    return candidate.model_copy(
        update=dict(status="VERIFIED", confirmed_by="fixture", confirmed_at=date(2026, 1, 1))
    )


@pytest.mark.parametrize(
    ("code", "change"),
    [
        ("UNKNOWN_TABLE", dict(to=EdgeEnd(table="missing", columns=("id",)))),
        ("UNKNOWN_COLUMN", dict(to=EdgeEnd(table="t_customer", columns=("bad",)))),
        ("COLUMN_COUNT_MISMATCH", dict(to=EdgeEnd(table="t_customer", columns=("id", "name")))),
        ("TYPE_INCOMPATIBLE", dict(to=EdgeEnd(table="t_customer", columns=("name",)))),
        ("UNIQUENESS_NOT_PROVEN", dict(relation_type="ONE_TO_ONE")),
        ("EVIDENCE_MISMATCH", dict(evidence=("UNIQUE_KEY",))),
        ("EVIDENCE_MISMATCH", dict(from_=EdgeEnd(table="t_order", columns=("id",)))),
        ("CONFIRMATION_MISSING", dict(confirmed_by=" ")),
        ("INFERRED_EVIDENCE_ONLY", dict(evidence=("NAME_MATCH",))),
    ],
)
def test_invalid_relationship(
    snapshot: SchemaSnapshot, edge: JoinEdge, code: str, change: dict[str, object]
) -> None:
    bad = edge.model_copy(update=change)
    with pytest.raises(JoinGraphLoadError) as err:
        build_join_graph(JoinDefinitions(edges=(bad,)), snapshot)
    assert code in {i.code for i in err.value.issues}
    candidate = bad.model_copy(update={"status": "CANDIDATE"})
    graph = build_join_graph(JoinDefinitions(edges=(candidate,)), snapshot)
    assert not graph.all_edges()
    if code != "CONFIRMATION_MISSING":
        assert code in {i.code for i in graph.warnings}


def test_duplicates_and_bridge(snapshot: SchemaSnapshot, edge: JoinEdge) -> None:
    with pytest.raises(JoinGraphLoadError) as err:
        build_join_graph(JoinDefinitions(edges=(edge, edge), bridge_tables=("t_order",)), snapshot)
    assert {"DUPLICATE_EDGE", "DUPLICATE_ID", "BRIDGE_INVALID"} <= {
        i.code for i in err.value.issues
    }


def test_human_only_uniqueness(snapshot: SchemaSnapshot, edge: JoinEdge) -> None:
    one = edge.model_copy(
        update=dict(relation_type="ONE_TO_ONE", evidence=("NAME_MATCH", "HUMAN_CONFIRMED"))
    )
    graph = build_join_graph(JoinDefinitions(edges=(one,)), snapshot)
    assert [i.code for i in graph.warnings] == ["UNIQUENESS_HUMAN_ONLY"]
    assert not graph.step(one.id, "t_customer").fans_out


def test_case_and_staleness(snapshot: SchemaSnapshot, edge: JoinEdge) -> None:
    graph = build_join_graph(JoinDefinitions(edges=(edge,)), snapshot)
    step = graph.find_edge_by_columns("T_CUSTOMER", ["Id"], "t_order", ["CUSTOMER_ID"])
    assert step and step.fans_out
    assert not fk_candidates(snapshot, [edge])
    assert not graph.without(StaleSet(frozenset({("COLUMN", "t_order.customer_id")}))).all_edges()
    assert not graph.without(StaleSet(frozenset({("EDGE", edge.id)}))).all_edges()
    assert graph.all_edges() == (edge,)
