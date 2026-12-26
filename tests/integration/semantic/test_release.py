import shutil
from collections.abc import Mapping
from pathlib import Path

import pytest
import yaml
from sqlalchemy import Engine, event, text
from sqlalchemy.exc import DBAPIError

from tests.integration.conftest import REPO_ROOT
from text2sql.core.config import get_settings
from text2sql.core.errors import AppError
from text2sql.db.business import get_business_engine
from text2sql.db.system import session_scope
from text2sql.evaluation.synthetic.fingerprint import Fingerprint
from text2sql.metadata.catalog.repository import save_snapshot
from text2sql.metadata.catalog.value_store import search_values
from text2sql.metadata.collector.mysql import collect_snapshot
from text2sql.metadata.jobs import run_value_index
from text2sql.metadata.release import activate_release, create_release, get_release
from text2sql.metadata.stale import StaleSet
from text2sql.release.builder import build_candidate_release
from text2sql.release.bundle import load_active_bundle, load_bundle
from text2sql.retrieval.keyword import retrieve
from text2sql.semantic.cli import main
from text2sql.semantic.models import SemanticLoadError

pytestmark = pytest.mark.integration


def test_bundle(
    migrated_db: Engine,
    mysql_target: str,
    mysql_url: str,
    demo_fingerprints: Mapping[str, Fingerprint],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    source = f"semantic_{mysql_target}"
    settings = get_settings()
    settings.datasource_id = source
    directory = REPO_ROOT / "semantic_definitions/ticket_demo"
    settings.semantic_dir = directory
    data = collect_snapshot(get_business_engine(), source)
    with session_scope() as session:
        sid = save_snapshot(session, data).snapshot_id
        partial = create_release(session, datasource_id=source, snapshot_id=sid, created_by="test")
        with pytest.raises(AppError) as exc:
            load_bundle(session, partial)
        assert exc.value.code == "RELEASE_INCOMPLETE"
        ids = [
            build_candidate_release(
                session, datasource_id=source, semantic_dir=directory, created_by="test"
            )
            for _ in range(2)
        ]
        first, second = [get_release(session, i) for i in ids]
        assert first.prompt_version and first.prompt_version.startswith("p_")
        assert first.model_version == second.model_version == "fake:scripted"
        assert first.status == "CANDIDATE" and first.release_id != second.release_id
        assert (
            first.join_graph_version_id
            and first.join_graph_version_id == second.join_graph_version_id
        )
        assert first.semantic_version_id and first.semantic_version_id == second.semantic_version_id
        activate_release(session, first.release_id, actor="test", reason="fixture")
    with session_scope() as session:
        bundle = load_active_bundle(session, source)
        assert bundle.snapshot.snapshot_id == sid
        assert bundle.semantic.anchor_table("avg_process_duration") == "t_work_order"
        with monkeypatch.context() as patch:
            patch.setattr(session, "get", lambda *args: pytest.fail("unexpected database read"))
            assert load_bundle(session, first.release_id) is bundle
    with pytest.raises(DBAPIError, match="immutable"), migrated_db.begin() as conn:
        conn.execute(
            text("DELETE FROM semantic_version WHERE id=:id"), {"id": first.semantic_version_id}
        )
    monkeypatch.chdir(REPO_ROOT)
    for args in (
        ["validate"],
        ["show", "metric", "work_order_count"],
        ["stats"],
        ["value-index-args"],
        ["examples", "--all"],
    ):
        assert main(args) == 0

    # A declared public value is available without scanning its business column.
    copy = tmp_path / "model"
    shutil.copytree(directory, copy)
    columns = copy / "columns.yaml"
    raw = yaml.safe_load(columns.read_text())
    raw["columns"]["t_industry.industry_name"] = {"values": ["制造", "金融"]}
    columns.write_text(yaml.safe_dump(raw))
    with session_scope() as session:
        rid = build_candidate_release(
            session, datasource_id=source, semantic_dir=copy, created_by="test"
        )
        activate_release(session, rid, actor="test", reason="fixture")
    queries: list[str] = []

    def capture(conn: object, cursor: object, statement: str, *args: object) -> None:
        queries.append(statement)

    event.listen(get_business_engine(), "before_cursor_execute", capture)
    try:
        run_value_index("test")
    finally:
        event.remove(get_business_engine(), "before_cursor_execute", capture)
    assert not any("`t_industry`" in sql for sql in queries)
    with session_scope() as session:
        for tenant in ("1001", "1002"):
            hits = search_values(
                session, datasource_id=source, text_value="制造行业", tenant_key=tenant
            )
            assert any(h.value == "制造" and h.exact for h in hits)
            result = retrieve(
                "制造行业",
                load_bundle(session, rid),
                StaleSet(frozenset()),
                tenant_key=tenant,
                session=session,
            )
            assert any(hit.value == "制造" for hit in result.value_hits)
        raw["columns"].pop("t_employee.tenant_id")
        columns.write_text(yaml.safe_dump(raw))
        count = session.scalar(text("SELECT COUNT(*) FROM metadata_release"))
        with pytest.raises(SemanticLoadError):
            build_candidate_release(
                session, datasource_id=source, semantic_dir=copy, created_by="test"
            )
        assert session.scalar(text("SELECT COUNT(*) FROM metadata_release")) == count
