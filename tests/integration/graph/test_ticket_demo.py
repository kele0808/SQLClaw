from collections.abc import Mapping
from pathlib import Path

import pytest
from sqlalchemy import Engine, text
from sqlalchemy.exc import DBAPIError

from tests.integration.conftest import REPO_ROOT
from text2sql.core.config import get_settings
from text2sql.db.business import get_business_engine
from text2sql.db.system import session_scope
from text2sql.evaluation.synthetic.fingerprint import Fingerprint
from text2sql.graph.candidates import fk_candidates
from text2sql.graph.cardinality import analyze_fanout
from text2sql.graph.cli import main
from text2sql.graph.loader import load_join_definitions
from text2sql.graph.path_finder import Ambiguous, Found, NotFound, connect_tables, tree_from_edges
from text2sql.graph.store import load_join_graph, save_join_graph_version
from text2sql.metadata.catalog.repository import load_snapshot, save_snapshot
from text2sql.metadata.collector.mysql import collect_snapshot
from text2sql.metadata.stale import StaleSet

pytestmark = pytest.mark.integration


def test_demo_graph(
    migrated_db: Engine,
    mysql_target: str,
    mysql_url: str,
    demo_fingerprints: Mapping[str, Fingerprint],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    source = f"graph_{mysql_target}"
    settings = get_settings()
    settings.datasource_id = source
    path = REPO_ROOT / "semantic_definitions/ticket_demo/joins.yaml"
    settings.semantic_dir = tmp_path
    (tmp_path / "joins.yaml").write_bytes(path.read_bytes())
    defs = load_join_definitions(path)
    data = collect_snapshot(get_business_engine(), source)
    with session_scope() as session:
        sid = save_snapshot(session, data).snapshot_id
        snap = load_snapshot(session, sid)
        version = save_join_graph_version(
            session,
            datasource_id=source,
            snapshot_id=sid,
            model_name="ticket_demo",
            defs=defs,
            created_by="test",
        )
        assert (
            save_join_graph_version(
                session,
                datasource_id=source,
                snapshot_id=sid,
                model_name="ticket_demo",
                defs=defs.model_copy(update={"edges": defs.edges[::-1]}),
                created_by="test",
            )
            == version
        )
        graph = load_join_graph(session, version, snap)
        assert graph.version_id == version
    with pytest.raises(DBAPIError, match="immutable"), migrated_db.begin() as conn:
        conn.execute(
            text("UPDATE join_graph_version SET created_by='other' WHERE id=:id"), {"id": version}
        )
    assert len(graph.all_edges()) == 15
    assert not graph.warnings
    assert len(fk_candidates(snap, [])) == 3
    assert not fk_candidates(snap, defs.edges)
    assert graph.is_bridge("t_work_order_tag")
    assert len(graph.edges_between("t_work_order", "t_employee")) == 2
    cols = ["priority", "tenant_id"]
    step = graph.find_edge_by_columns("t_sla_policy", cols, "t_work_order", cols)
    assert step and step.direction == "REVERSE" and step.edge_id == "work_order_sla_policy"
    assert graph.find_edge_by_columns("t_sla_policy", cols, "t_work_order", cols[::-1]) is None
    root = "t_work_order"
    result = connect_tables(graph, root, ["t_employee"])
    assert isinstance(result, Ambiguous)
    assert set(result.differing_roles) == {"WORK_ORDER_HANDLER", "WORK_ORDER_CREATOR"}
    handler = connect_tables(graph, root, ["t_employee"], role_hints={"WORK_ORDER_HANDLER"})
    assert isinstance(handler, Found) and handler.trees[0].steps[0].edge_id == "work_order_handler"
    stale = graph.without(StaleSet(frozenset({("COLUMN", "t_work_order.handler_id")})))
    assert len(stale.edges_between(root, "t_employee")) == 1
    assert not graph.step("process_work_order", "t_work_process").fans_out
    assert graph.step("process_work_order", root).fans_out
    assert not graph.step("satisfaction_work_order", root).fans_out
    assert not graph.step("satisfaction_work_order", "t_satisfaction").fans_out
    found = connect_tables(graph, root, ["t_work_process", "t_work_order_status_log"])
    assert isinstance(found, Found) and analyze_fanout(found.trees[0]).chasm
    assert isinstance(connect_tables(graph, root, ["t_tenant"]), NotFound)
    assert isinstance(connect_tables(graph, root, ["t_tag"], max_steps=1), NotFound)
    direct = connect_tables(graph, root, ["t_industry"])
    assert isinstance(direct, Found) and len(direct.trees[0].steps) == 1
    chain = tree_from_edges(graph, "t_customer", ["work_order_customer", "process_work_order"])
    assert len(analyze_fanout(chain).fanout_steps) == 2 and not analyze_fanout(chain).chasm
    with pytest.raises(ValueError):
        tree_from_edges(graph, "t_customer", ["process_work_order"])
    loop = connect_tables(graph, "t_department", ["t_department"], role_hints=["DEPARTMENT_PARENT"])
    assert isinstance(loop, Found) and len(loop.trees[0].steps) == 1
    monkeypatch.chdir(REPO_ROOT)
    for args in (
        ["validate"],
        ["check-acceptance"],
        ["publish-version", "--by", "test"],
        ["path", root, "t_employee"],
        ["candidates"],
    ):
        assert main(args) == 0
    assert (tmp_path / "joins.candidates.yaml").is_file()
    assert (tmp_path / "joins.yaml").read_bytes() == path.read_bytes()
