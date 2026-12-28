"""Admin CLI for the metadata catalog (Spec 02 4.9). HTTP endpoints come in Spec 09."""

import argparse
import sys
from collections.abc import Sequence

from sqlalchemy.orm import Session

from text2sql.core.config import get_settings
from text2sql.core.errors import (
    METADATA_OBJECT_NOT_FOUND,
    METADATA_SNAPSHOT_NOT_FOUND,
    RELEASE_INVALID,
    RELEASE_NOT_FOUND,
    VALUE_INDEX_NOT_FOUND,
    AppError,
)
from text2sql.db.system import session_scope
from text2sql.metadata.catalog.repository import latest_snapshot_id, list_snapshots, load_snapshot
from text2sql.metadata.catalog.value_store import latest_value_build, search_values, value_columns
from text2sql.metadata.comment_review import comment_hash, record_review, reviewed_comments
from text2sql.metadata.evolution import reconciliation
from text2sql.metadata.evolution.diff import RenameMapping
from text2sql.metadata.evolution.jobs import run_sync_and_diff
from text2sql.metadata.evolution.store import confirm_rename, reconcile
from text2sql.metadata.jobs import protect_database_errors, run_sync, run_value_index
from text2sql.metadata.release import (
    activate_release,
    create_release,
    get_active_release_id,
    get_release,
)
from text2sql.metadata.snapshot import SchemaSnapshot, TableInfo
from text2sql.metadata.structure import StructureSummary, summarize_structure
from text2sql.observability.logging import configure_logging
from text2sql.observability.trace_context import new_trace_id, reset_trace_id, set_trace_id


def _positive_id(value: str) -> int:
    number = int(value)
    if not 0 < number < 2**63:
        raise argparse.ArgumentTypeError("expected a positive database id")
    return number


def _snapshot_arg(value: str) -> str | int:
    return value if value == "latest" else _positive_id(value)


def _release_arg(value: str) -> str | int:
    return value if value == "active" else _positive_id(value)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m text2sql.metadata")
    commands = parser.add_subparsers(dest="command", required=True)

    check = commands.add_parser("reconcile", help="enqueue or inspect a schema check")
    action = check.add_mutually_exclusive_group(required=True)
    action.add_argument("--daily", action="store_true", help="one job per UTC day")
    action.add_argument("--request-id", help="idempotency key for a manual check")
    action.add_argument("--show", type=_positive_id, metavar="JOB_ID")
    commands.add_parser("sync-and-diff", help="collect and compare with the active release")
    commands.add_parser("diff", help="recompute changes from the active release")
    rename = commands.add_parser("rename", help="confirm a removed/added pair for this diff")
    rename.add_argument("--type", choices=["TABLE", "COLUMN"], required=True)
    for name in ("old", "new", "by"):
        rename.add_argument("--" + name, required=True)
    commands.add_parser("sync", help="collect and save a snapshot")
    commands.add_parser("snapshots", help="list the latest 20 snapshots")

    show = commands.add_parser("show", help="print a snapshot or one table")
    show.add_argument(
        "--snapshot", type=_snapshot_arg, default="latest", help="snapshot id or 'latest'"
    )
    show.add_argument("--table")

    flagged = commands.add_parser("flagged", help="flagged comments without a review")
    flagged.add_argument("--snapshot", type=_snapshot_arg, default="latest")

    review = commands.add_parser("review-comment", help="record a comment review")
    review.add_argument("--type", required=True, choices=["TABLE", "COLUMN"])
    review.add_argument("--key", required=True, help="table or table.column")
    review.add_argument("--decision", required=True, choices=["ALLOW", "REDACT"])
    review.add_argument("--reviewer", required=True)
    review.add_argument("--note", default="")

    release = commands.add_parser("release", help="create, activate or show releases")
    release_commands = release.add_subparsers(dest="release_command", required=True)
    create = release_commands.add_parser("create")
    create.add_argument("--snapshot", type=_snapshot_arg, default="latest")
    create.add_argument("--by", required=True)
    create.add_argument("--note", default="")
    activate = release_commands.add_parser("activate")
    activate.add_argument("release_id", type=_positive_id)
    activate.add_argument("--by", required=True)
    activate.add_argument("--reason", required=True)
    show_release = release_commands.add_parser("show")
    show_release.add_argument(
        "release", nargs="?", type=_release_arg, default="active", help="id or 'active'"
    )

    structure = commands.add_parser("structure", help="table families and common columns")
    structure.add_argument("--snapshot", type=_snapshot_arg, default="latest")

    values = commands.add_parser("values", help="build, show or search the value index")
    values_commands = values.add_subparsers(dest="values_command", required=True)
    build = values_commands.add_parser("build")
    build.add_argument("--include", nargs="*", default=[], help="table.column keys")
    build.add_argument("--exclude", nargs="*", default=[], help="table.column keys")
    values_commands.add_parser("show")
    search = values_commands.add_parser("search")
    search.add_argument("text")
    search.add_argument("--tenant", default=None, help="tenant key; omit for untenanted tables")
    return parser


def _resolve_snapshot(session: Session, datasource_id: str, value: str | int) -> int:
    if isinstance(value, int):
        return value
    snapshot_id = latest_snapshot_id(session, datasource_id)
    if snapshot_id is None:
        raise AppError(METADATA_SNAPSHOT_NOT_FOUND, f"no snapshot for {datasource_id}", 404)
    return snapshot_id


def _flags(flags: Sequence[str]) -> str:
    return ",".join(flags) if flags else "-"


def format_snapshot(snapshot: SchemaSnapshot) -> list[str]:
    lines = [
        f"snapshot {snapshot.snapshot_id}  datasource={snapshot.datasource_id}  "
        f"database={snapshot.database_name}  mysql={snapshot.server.server_version}  "
        f"collected_at={snapshot.collected_at.isoformat()}",
        f"sql_mode={snapshot.server.sql_mode}  time_zone={snapshot.server.time_zone}  "
        f"charset={snapshot.server.character_set}  "
        f"lower_case_table_names={snapshot.server.lower_case_table_names}",
    ]
    for table in snapshot.tables:
        lines.append(
            f"  {table.name:<32} {table.table_type:<10} columns={len(table.columns):<4} "
            f"rows~{table.row_estimate if table.row_estimate is not None else '-'}"
        )
    return lines


def format_table(table: TableInfo) -> list[str]:
    lines = [
        f"table {table.name} ({table.table_type})  comment={table.comment!r}  "
        f"flags={_flags(table.comment_flags)}",
        "columns:",
    ]
    for c in table.columns:
        keys = " ".join(k for k, on in (("PK", c.is_primary), ("UNIQUE", c.is_unique)) if on)
        null = "NULL" if c.is_nullable else "NOT NULL"
        lines.append(
            f"  {c.ordinal_position:>3} {c.name:<24} {c.column_type:<20} {null:<8} {keys:<9} "
            f"comment={c.comment!r} flags={_flags(c.comment_flags)}"
        )
    lines.append("indexes:")
    for i in table.indexes:
        kind = "PRIMARY" if i.is_primary else ("UNIQUE" if i.is_unique else "INDEX")
        lines.append(f"  {i.name:<24} {kind:<7} ({', '.join(i.columns)})")
    lines.append("foreign keys:")
    for fk in table.foreign_keys:
        lines.append(
            f"  {fk.name:<24} ({', '.join(fk.columns)}) -> "
            f"{fk.ref_table}({', '.join(fk.ref_columns)})"
        )
    if table.view is not None:
        definition = table.view.definition if table.view.definition_available else "<hidden>"
        lines.append(f"view definition: {definition}")
    return lines


def format_structure(summary: StructureSummary) -> list[str]:
    lines = [f"families={len(summary.families)}"]
    for family in summary.families:
        lines.append(
            f"  {family.stem:<32} representative={family.representative} "
            f"members={len(family.members)}: {', '.join(family.members)}"
        )
    lines.append(f"common columns: {', '.join(summary.common_columns) or '-'}")
    return lines


def _values(session: Session, datasource_id: str, args: argparse.Namespace) -> list[str]:
    build = latest_value_build(session, datasource_id)
    if build is None:
        raise AppError(VALUE_INDEX_NOT_FOUND, f"no value index for {datasource_id}", 404)
    if args.values_command == "show":
        lines = [
            f"build {build.build_id}  snapshot={build.snapshot_id}  "
            f"indexed={build.indexed_column_count} skipped={build.skipped_column_count} "
            f"values={build.value_count}  created_at={build.created_at.isoformat()}"
        ]
        lines += [
            f"  {key:<48} {reason or 'INDEXED':<16} values={count}"
            for key, reason, count in value_columns(session, build.build_id)
        ]
        return lines
    hits = search_values(
        session, datasource_id=datasource_id, text_value=args.text, tenant_key=args.tenant
    )
    return [
        f"{h.score:.2f} {'exact' if h.exact else 'fuzzy':<5} {h.column_key:<40} {h.value}"
        for h in hits
    ]


def _comment_of(snapshot: SchemaSnapshot, object_type: str, key: str) -> tuple[str, str]:
    """Keep the canonical object key even if the reviewer typed an uppercase column."""
    name, _, column_name = key.partition(".")
    table = snapshot.table(key if object_type == "TABLE" else name)
    if table is not None:
        if object_type == "TABLE":
            return table.name, table.comment
        column = snapshot.column(table.name, column_name)
        if column is not None:
            return f"{table.name}.{column.name}", column.comment
    raise AppError(METADATA_OBJECT_NOT_FOUND, f"{object_type} {key} not in snapshot", 404)


def _flagged(session: Session, snapshot: SchemaSnapshot) -> list[str]:
    reviewed = reviewed_comments(session, snapshot.datasource_id)
    lines = []
    for table in snapshot.tables:
        items = [("TABLE", table.name, table.comment, table.comment_flags)]
        items.extend(
            ("COLUMN", f"{table.name}.{c.name}", c.comment, c.comment_flags) for c in table.columns
        )
        for kind, key, comment, flags in items:
            if flags and (kind, key, comment_hash(comment)) not in reviewed:
                lines.append(f"{kind:<6} {key:<40} {_flags(flags):<30} {comment!r}")
    return lines


def _release(session: Session, datasource_id: str, args: argparse.Namespace) -> list[str]:
    if args.release_command == "create":
        rid = create_release(
            session,
            datasource_id=datasource_id,
            snapshot_id=_resolve_snapshot(session, datasource_id, args.snapshot),
            created_by=args.by,
            note=args.note,
        )
        return [f"release_id={rid}"]
    activate = args.release_command == "activate"
    rid = args.release_id if activate else args.release
    if rid == "active":
        active = get_active_release_id(session, datasource_id)
        if active is None:
            raise AppError(RELEASE_NOT_FOUND, f"no active release for {datasource_id}", 404)
        rid = active
    release = get_release(session, rid)
    if release.datasource_id != datasource_id:
        raise AppError(RELEASE_INVALID, f"release {rid} does not belong to {datasource_id}", 409)
    if activate:
        activate_release(session, rid, actor=args.by, reason=args.reason)
        return [f"active release for {datasource_id}: {rid}"]
    return [f"{key}={value}" for key, value in vars(release).items()]


def _run(args: argparse.Namespace) -> list[str]:
    datasource_id = get_settings().datasource_id
    if args.command == "reconcile":
        with session_scope() as session:
            if args.show is not None:
                return [reconciliation.describe(session, args.show)]
            job_id = reconciliation.submit(session, request_id=args.request_id)
            return [f"job_id={job_id}"]
    if args.command == "rename":
        with session_scope() as session:
            confirm_rename(
                session, datasource_id, RenameMapping(args.type, args.old, args.new), args.by
            )
        return ["rename recorded, run diff to recompute"]
    if args.command in ("sync-and-diff", "diff"):
        if args.command == "sync-and-diff":
            diff = run_sync_and_diff("cli")
        else:
            with session_scope() as session:
                diff = reconcile(session, datasource_id, "cli")
        return [
            f"snapshot_id={diff.snapshot_id} changes={len(diff.changes)} "
            f"stale={len(diff.impact.items)} examples={len(diff.impact.affected_examples)}",
            *(f"{c.kind} {c.object_key}" for c in diff.changes),
            *(
                f"example {key} depends on {reason}"
                for key, reason in diff.impact.affected_examples
            ),
        ]
    if args.command == "sync":
        result = run_sync("cli")
        return [
            f"snapshot_id={result.snapshot_id} unchanged={str(result.unchanged).lower()} "
            f"tables={result.table_count} columns={result.column_count} "
            f"flagged_comments={result.flagged_comment_count}"
        ]
    if args.command == "values" and args.values_command == "build":
        built = run_value_index("cli", include=args.include, exclude=args.exclude)
        return [
            f"build_id={built.build_id} snapshot_id={built.snapshot_id} "
            f"indexed_columns={built.indexed_column_count} "
            f"skipped_columns={built.skipped_column_count} values={built.value_count}"
        ]
    with session_scope() as session:
        if args.command == "snapshots":
            return [
                f"{s.snapshot_id:>6}  {s.collected_at.isoformat()}  mysql={s.server_version}  "
                f"tables={s.table_count} columns={s.column_count}  {s.content_hash[:12]}"
                for s in list_snapshots(session, datasource_id)
            ]
        if args.command == "values":
            return _values(session, datasource_id, args)
        if args.command == "release":
            return _release(session, datasource_id, args)

        snapshot_id = _resolve_snapshot(session, datasource_id, getattr(args, "snapshot", "latest"))
        snapshot = load_snapshot(session, snapshot_id)
        if snapshot.datasource_id != datasource_id:
            raise AppError(METADATA_SNAPSHOT_NOT_FOUND, f"snapshot {snapshot_id} not found", 404)
        if args.command == "structure":
            return format_structure(summarize_structure(snapshot.tables))
        if args.command == "flagged":
            return _flagged(session, snapshot)
        if args.command == "review-comment":
            key, comment = _comment_of(snapshot, args.type, args.key)
            record_review(
                session,
                datasource_id=datasource_id,
                object_type=args.type,
                object_key=key,
                comment=comment,
                decision=args.decision,
                reviewer=args.reviewer,
                note=args.note,
            )
            return [f"recorded {args.decision} for {args.type} {key}"]
        if args.table is None:
            return format_snapshot(snapshot)
        table = snapshot.table(args.table)
        if table is None:
            raise AppError(METADATA_OBJECT_NOT_FOUND, f"table {args.table} not found", 404)
        return format_table(table)


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    configure_logging(get_settings().log_level)
    token = set_trace_id(new_trace_id())
    try:
        with protect_database_errors():
            lines = _run(args)
        for line in lines:
            # Keep untrusted metadata and business values on one terminal line.
            print("".join(c if c.isprintable() else repr(c)[1:-1] for c in line))
    except AppError as exc:
        print(f"error {exc.code}: {exc.message}", file=sys.stderr)
        return 1
    finally:
        reset_trace_id(token)
    return 0
