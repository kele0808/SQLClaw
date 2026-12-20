"""Assemble a candidate atomically. Publication is a separate operation."""

from pathlib import Path

from sqlalchemy.orm import Session

from text2sql.graph.loader import load_join_definitions
from text2sql.graph.store import load_join_graph, save_join_graph_version
from text2sql.metadata.catalog.repository import latest_snapshot_id, load_snapshot
from text2sql.metadata.release import create_release
from text2sql.semantic.loader import load_definitions
from text2sql.semantic.store import save_semantic_version


def build_candidate_release(
    session: Session,
    *,
    datasource_id: str,
    semantic_dir: Path,
    created_by: str,
    snapshot_id: int | None = None,
    note: str = "",
) -> int:
    if snapshot_id is None:
        snapshot_id = latest_snapshot_id(session, datasource_id)
    if snapshot_id is None:
        raise ValueError("no snapshot, run metadata sync")
    snapshot = load_snapshot(session, snapshot_id)
    joins = load_join_definitions(semantic_dir / "joins.yaml")
    defs = load_definitions(semantic_dir)
    if defs.model.database != snapshot.database_name:
        raise ValueError("model database does not match snapshot")
    # Roll back all new versions even if a caller catches a validation error.
    with session.begin_nested():
        gid = save_join_graph_version(
            session,
            datasource_id=datasource_id,
            snapshot_id=snapshot_id,
            model_name=semantic_dir.name,
            defs=joins,
            created_by=created_by,
        )
        graph = load_join_graph(session, gid, snapshot)
        sid = save_semantic_version(
            session, snapshot=snapshot, graph=graph, defs=defs, created_by=created_by
        )
        return create_release(
            session,
            datasource_id=datasource_id,
            snapshot_id=snapshot_id,
            join_graph_version_id=gid,
            semantic_version_id=sid,
            created_by=created_by,
            note=note,
        )
