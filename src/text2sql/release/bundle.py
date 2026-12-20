"""Cache immutable components only. Active pointers and STALE marks remain live."""

from collections import OrderedDict
from dataclasses import dataclass
from threading import Lock
from typing import Literal

from sqlalchemy import Engine
from sqlalchemy.orm import Session

from text2sql.core.errors import NO_ACTIVE_RELEASE, RELEASE_INCOMPLETE, AppError
from text2sql.graph.models import JoinGraph
from text2sql.graph.store import load_join_graph
from text2sql.metadata.catalog.repository import load_snapshot
from text2sql.metadata.release import get_active_release_id, get_release
from text2sql.metadata.snapshot import SchemaSnapshot
from text2sql.semantic.catalog import SemanticModel
from text2sql.semantic.store import load_semantic_model


@dataclass(frozen=True)
class ReleaseBundle:
    release_id: int
    datasource_id: str
    snapshot: SchemaSnapshot
    join_graph: JoinGraph
    semantic: SemanticModel
    db_dialect: Literal["mysql"]
    db_version: tuple[int, int, int]


# Separate databases can assign the same release ID. Never retain Session objects.
_cache: OrderedDict[tuple[Engine, int], ReleaseBundle] = OrderedDict()
_lock = Lock()


def load_bundle(session: Session, release_id: int) -> ReleaseBundle:
    key = (session.get_bind().engine, release_id)
    with _lock:
        if key in _cache:
            _cache.move_to_end(key)
            return _cache[key]
    release = get_release(session, release_id)
    if release.join_graph_version_id is None or release.semantic_version_id is None:
        raise AppError(RELEASE_INCOMPLETE, f"release {release_id} lacks graph or semantics", 409)
    snapshot = load_snapshot(session, release.snapshot_id)
    graph = load_join_graph(session, release.join_graph_version_id, snapshot)
    semantic = load_semantic_model(session, release.semantic_version_id, snapshot, graph)
    bundle = ReleaseBundle(
        release_id,
        release.datasource_id,
        snapshot,
        graph,
        semantic,
        "mysql",
        snapshot.server.version,
    )
    with _lock:
        _cache[key] = bundle
        if len(_cache) > 8:
            _cache.popitem(last=False)
    return bundle


def load_active_bundle(session: Session, datasource_id: str) -> ReleaseBundle:
    rid = get_active_release_id(session, datasource_id)
    if rid is None:
        raise AppError(NO_ACTIVE_RELEASE, f"no active release for {datasource_id}", 503)
    return load_bundle(session, rid)
