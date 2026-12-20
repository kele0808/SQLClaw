"""Persist validated definitions, rebind them only to their original inputs."""

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from text2sql.core.revision import git_commit
from text2sql.graph.models import JoinGraph
from text2sql.metadata.snapshot import SchemaSnapshot
from text2sql.observability.trace_context import get_trace_id
from text2sql.semantic.catalog import SemanticModel, content_hash
from text2sql.semantic.models import SemanticDefinitions
from text2sql.semantic.records import SemanticVersion
from text2sql.semantic.validation import build_semantic_model


def save_semantic_version(
    session: Session,
    *,
    snapshot: SchemaSnapshot,
    graph: JoinGraph,
    defs: SemanticDefinitions,
    created_by: str,
) -> int:
    if graph.version_id is None:
        raise ValueError("save the graph first")
    model = build_semantic_model(defs, snapshot, graph)
    key = dict(
        datasource_id=snapshot.datasource_id,
        snapshot_id=snapshot.snapshot_id,
        join_graph_version_id=graph.version_id,
        content_hash=model.content_hash,
    )
    stmt = (
        insert(SemanticVersion)
        .values(
            **key,
            model_name=defs.model.name,
            definitions=defs.model_dump(mode="json"),
            created_by=created_by,
            git_commit=git_commit(),
            trace_id=get_trace_id(),
        )
        .on_conflict_do_nothing(index_elements=list(key))
        .returning(SemanticVersion.id)
    )
    version = session.scalar(stmt)
    if version is not None:
        return int(version)
    return session.scalars(select(SemanticVersion.id).filter_by(**key)).one()


def load_semantic_model(
    session: Session, version_id: int, snapshot: SchemaSnapshot, graph: JoinGraph
) -> SemanticModel:
    row = session.get(SemanticVersion, version_id)
    if not row or (row.datasource_id, row.snapshot_id, row.join_graph_version_id) != (
        snapshot.datasource_id,
        snapshot.snapshot_id,
        graph.version_id,
    ):
        raise ValueError("semantic version mismatch")
    defs = SemanticDefinitions.model_validate(row.definitions)
    if content_hash(defs) != row.content_hash:
        raise ValueError("semantic content hash mismatch")
    return build_semantic_model(defs, snapshot, graph)
