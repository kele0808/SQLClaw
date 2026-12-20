"""Content-addressed graph versions. The caller owns the transaction."""

import hashlib
import json

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from text2sql.graph.loader import build_join_graph
from text2sql.graph.models import JoinDefinitions, JoinGraph
from text2sql.graph.records import JoinGraphVersion
from text2sql.metadata.catalog.repository import load_snapshot
from text2sql.metadata.snapshot import SchemaSnapshot
from text2sql.observability.trace_context import get_trace_id


def save_join_graph_version(
    session: Session,
    *,
    datasource_id: str,
    snapshot_id: int,
    model_name: str,
    defs: JoinDefinitions,
    created_by: str,
) -> int:
    snapshot = load_snapshot(session, snapshot_id)
    if snapshot.datasource_id != datasource_id:
        raise ValueError("datasource mismatch")
    build_join_graph(defs, snapshot)
    # Never reorder the endpoint columns independently: they are positionally paired.
    payload = defs.model_dump(mode="json", by_alias=True)
    payload["bridge_tables"].sort()
    payload["edges"].sort(key=lambda e: e["id"])
    for edge in payload["edges"]:
        edge["evidence"].sort()
    digest = hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    key = dict(datasource_id=datasource_id, snapshot_id=snapshot_id, content_hash=digest)
    stmt = (
        insert(JoinGraphVersion)
        .values(
            **key,
            model_name=model_name,
            edges=payload,
            created_by=created_by,
            trace_id=get_trace_id(),
        )
        .on_conflict_do_nothing(index_elements=list(key))
        .returning(JoinGraphVersion.id)
    )
    version = session.scalar(stmt)
    if version is not None:
        return int(version)
    return session.scalars(select(JoinGraphVersion.id).filter_by(**key)).one()


def load_join_graph(session: Session, version_id: int, snapshot: SchemaSnapshot) -> JoinGraph:
    row = session.get(JoinGraphVersion, version_id)
    if (
        not row
        or row.snapshot_id != snapshot.snapshot_id
        or row.datasource_id != snapshot.datasource_id
    ):
        raise ValueError("join version does not belong to this snapshot")
    return build_join_graph(
        JoinDefinitions.model_validate(row.edges), snapshot, version_id=version_id
    )
