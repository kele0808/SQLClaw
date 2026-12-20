"""Validate, explore and store verified join paths for the latest snapshot."""

import argparse
import sys
from collections.abc import Sequence

import yaml

from text2sql.core.config import get_settings
from text2sql.core.errors import AppError
from text2sql.db.system import session_scope
from text2sql.evaluation.dataset import load_dataset
from text2sql.graph.candidates import fk_candidates
from text2sql.graph.loader import JoinGraphLoadError, build_join_graph, load_join_definitions
from text2sql.graph.models import JoinDefinitions, JoinGraph
from text2sql.graph.path_finder import NotFound, connect_tables
from text2sql.graph.store import save_join_graph_version
from text2sql.metadata.catalog.repository import latest_snapshot_id, load_snapshot
from text2sql.metadata.jobs import protect_database_errors
from text2sql.observability.trace_context import new_trace_id, reset_trace_id, set_trace_id


def _acceptance(graph: JoinGraph) -> int:
    dataset = load_dataset(tables=graph.tables(), allow_partial=True)
    failed = []
    for q in dataset.questions:
        if q.required_tables:
            root, *targets = q.required_tables
            if isinstance(connect_tables(graph, root, targets), NotFound):
                failed.append(q.id)
    print(f"questions={len(dataset.questions)} unreachable={failed}")
    return int(bool(failed))


def _dispatch(args: argparse.Namespace) -> int:
    settings = get_settings()
    source = settings.datasource_id
    directory = settings.semantic_dir
    path = directory / "joins.yaml"
    with session_scope() as session:
        sid = latest_snapshot_id(session, source)
        if sid is None:
            raise ValueError("run metadata sync first")
        snap = load_snapshot(session, sid)
    if args.command == "candidates":
        existing = (
            load_join_definitions(path).edges if path.exists() and path.read_text().strip() else ()
        )
        candidates = JoinDefinitions(edges=tuple(fk_candidates(snap, existing)))
        directory.mkdir(parents=True, exist_ok=True)
        output = directory / "joins.candidates.yaml"
        output.write_text(
            yaml.safe_dump(
                candidates.model_dump(mode="json", by_alias=True),
                sort_keys=False,
                allow_unicode=True,
            ),
            encoding="utf-8",
        )
        print(f"candidates={len(candidates.edges)} path={output}")
        return 0
    defs = load_join_definitions(path)
    graph = build_join_graph(defs, snap)
    for issue in graph.warnings:
        print(f"warning {issue.edge_id} {issue.code} {issue.message}", file=sys.stderr)
    if args.command == "validate":
        print(f"snapshot_id={sid} verified={len(graph.all_edges())} warnings={len(graph.warnings)}")
    elif args.command == "path":
        result = connect_tables(graph, args.root, args.target, role_hints=args.role)
        print(result)
        return int(isinstance(result, NotFound))
    elif args.command == "check-acceptance":
        return _acceptance(graph)
    elif args.command == "publish-version":
        with session_scope() as session:
            version = save_join_graph_version(
                session,
                datasource_id=source,
                snapshot_id=sid,
                model_name=directory.name,
                defs=defs,
                created_by=args.by,
            )
        print(f"join_graph_version_id={version}")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m text2sql.graph")
    sub = parser.add_subparsers(dest="command", required=True)
    for cmd in ("candidates", "validate", "check-acceptance"):
        sub.add_parser(cmd)
    path = sub.add_parser("path")
    path.add_argument("root")
    path.add_argument("target", nargs="+")
    path.add_argument("--role", nargs="+", default=[])
    sub.add_parser("publish-version").add_argument("--by", required=True)
    args = parser.parse_args(argv)
    token = set_trace_id(new_trace_id())
    try:
        with protect_database_errors():
            return _dispatch(args)
    except JoinGraphLoadError as exc:
        for issue in exc.issues:
            print(f"{issue.edge_id} {issue.code} {issue.message}", file=sys.stderr)
    except (AppError, OSError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
    finally:
        reset_trace_id(token)
    return 1
