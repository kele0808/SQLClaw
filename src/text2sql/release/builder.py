"""Assemble a candidate atomically. Publication is a separate operation."""

from pathlib import Path

from pydantic import ValidationError
from sqlalchemy.orm import Session

from text2sql.core.config import get_settings
from text2sql.graph.loader import load_join_definitions
from text2sql.graph.store import load_join_graph, save_join_graph_version
from text2sql.llm.base import get_llm_provider
from text2sql.llm.prompts import prompt_version
from text2sql.metadata.catalog.repository import latest_snapshot_id, load_snapshot
from text2sql.metadata.release import create_release
from text2sql.metadata.stale import StaleSet
from text2sql.planner.context import CompileContext, Compiled
from text2sql.planner.query_ir import QueryIR
from text2sql.planner.time_planner import business_today
from text2sql.release.bundle import ReleaseBundle
from text2sql.semantic.loader import build_semantic_model, load_definitions
from text2sql.semantic.models import SemanticIssue, SemanticLoadError
from text2sql.semantic.store import save_semantic_version
from text2sql.sql.generator.compiler import compile_ir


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
        if defs.examples:
            semantic = build_semantic_model(defs, snapshot, graph)
            bundle = ReleaseBundle(
                0, datasource_id, snapshot, graph, semantic, "mysql", snapshot.server.version
            )
            ctx = CompileContext(bundle, StaleSet(frozenset()), business_today(), 1000)
            issues = []
            for example in defs.examples:
                if example.status != "VERIFIED":
                    continue
                try:
                    outcome = compile_ir(QueryIR.model_validate(example.ir), ctx)
                except ValidationError:
                    outcome = None
                if not isinstance(outcome, Compiled):
                    issues.append(
                        SemanticIssue("EXAMPLE", example.id, "EXAMPLE_PLAN_FAILED", "IR 编译失败")
                    )
            if issues:
                raise SemanticLoadError(tuple(issues))
        sid = save_semantic_version(
            session, snapshot=snapshot, graph=graph, defs=defs, created_by=created_by
        )
        # Constructing the adapter reads configuration only. Release creation
        # never sends catalog data or test questions to an external model.
        provider = get_llm_provider(get_settings())
        return create_release(
            session,
            datasource_id=datasource_id,
            snapshot_id=snapshot_id,
            join_graph_version_id=gid,
            semantic_version_id=sid,
            prompt_version=prompt_version(),
            model_version=f"{provider.name}:{provider.model}",
            created_by=created_by,
            note=note,
        )
