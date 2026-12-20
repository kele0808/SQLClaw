"""Inspect, validate and compare working-tree semantic definitions."""

import argparse
import shlex
import sys
from collections import Counter
from collections.abc import Callable, Sequence

from text2sql.core.config import get_settings
from text2sql.core.errors import AppError
from text2sql.db.system import session_scope
from text2sql.evaluation.dataset import load_dataset
from text2sql.graph.loader import JoinGraphLoadError, build_join_graph, load_join_definitions
from text2sql.metadata.catalog.repository import latest_snapshot_id, load_snapshot
from text2sql.metadata.jobs import protect_database_errors
from text2sql.metadata.stale import load_open_stale
from text2sql.observability.trace_context import new_trace_id, reset_trace_id, set_trace_id
from text2sql.semantic.loader import build_semantic_model, load_definitions
from text2sql.semantic.models import SemanticLoadError
from text2sql.semantic.review import read_base, stale_reviews


def _dispatch(args: argparse.Namespace) -> int:
    settings = get_settings()
    directory = settings.semantic_dir
    defs = load_definitions(directory)
    if args.command == "check-pr":
        stale = stale_reviews(read_base(directory, args.base), defs)
        print(f"stale_reviews={stale}")
        return int(bool(stale))
    with session_scope() as session:
        sid = latest_snapshot_id(session, settings.datasource_id)
        if sid is None:
            raise ValueError("run metadata sync first")
        snapshot = load_snapshot(session, sid)
        stale_set = load_open_stale(session, settings.datasource_id)
    graph = build_join_graph(load_join_definitions(directory / "joins.yaml"), snapshot)
    questions: tuple[str, ...] = ()
    if args.command == "validate" and defs.examples:
        dataset = load_dataset(tables=graph.tables(), allow_partial=True)
        questions = tuple(q.question for q in dataset.questions)
    model = build_semantic_model(defs, snapshot, graph, acceptance=questions)
    for warning in model.warnings:
        print(f"warning {warning.code} {warning.name}", file=sys.stderr)
    if args.command == "validate":
        print(f"model={model.name} snapshot={sid} sha256={model.content_hash}")
    elif args.command == "stats":
        for kind, objects in (
            ("metric", defs.metrics),
            ("dimension", defs.dimensions),
            ("enum", defs.enums),
            ("example", defs.examples),
        ):
            print(kind, dict(Counter(obj.status for obj in objects)))
    elif args.command == "show":
        item = model.metric(args.name) if args.kind == "metric" else model.dimension(args.name)
        print(item.model_dump_json(indent=2))
    elif args.command == "value-index-args":
        include, exclude = model.value_index_args()
        print(shlex.join(["--include", *include, "--exclude", *exclude]))
    elif args.command == "examples":
        for ex in defs.examples:
            reason = model.unavailable_reason(ex, stale_set)
            if args.all or not reason:
                print(ex.id, reason or "AVAILABLE")
    return 0


def invoke(dispatch: Callable[[argparse.Namespace], int], args: argparse.Namespace) -> int:
    token = set_trace_id(new_trace_id())
    try:
        with protect_database_errors():
            return dispatch(args)
    except (SemanticLoadError, JoinGraphLoadError) as exc:
        for issue in exc.issues:
            print(issue, file=sys.stderr)
    except (AppError, KeyError, ValueError, OSError) as exc:
        print(str(exc), file=sys.stderr)
    finally:
        reset_trace_id(token)
    return 1


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m text2sql.semantic")
    sub = parser.add_subparsers(dest="command", required=True)
    for cmd in ("validate", "stats", "value-index-args"):
        sub.add_parser(cmd)
    show = sub.add_parser("show")
    show.add_argument("kind", choices=("metric", "dimension"))
    show.add_argument("name")
    sub.add_parser("check-pr").add_argument("--base", required=True)
    sub.add_parser("examples").add_argument("--all", action="store_true")
    return invoke(_dispatch, parser.parse_args(argv))
