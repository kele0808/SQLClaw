"""Build, inspect or explicitly activate development releases."""

import argparse
from collections.abc import Sequence

from text2sql.core.config import get_settings
from text2sql.db.system import session_scope
from text2sql.metadata.release import activate_release, get_active_release_id, get_release
from text2sql.release.builder import build_candidate_release
from text2sql.semantic.cli import invoke


def _dispatch(args: argparse.Namespace) -> int:
    settings = get_settings()
    source = settings.datasource_id
    rid: int | None
    with session_scope() as session:
        if args.command == "build":
            rid = build_candidate_release(
                session,
                datasource_id=source,
                semantic_dir=settings.semantic_dir,
                created_by=args.by,
                snapshot_id=args.snapshot,
                note=args.note,
            )
        else:
            rid = get_active_release_id(session, source) if args.id == "active" else int(args.id)
        if rid is None:
            raise ValueError("no active release")
        release = get_release(session, rid)
        if release.datasource_id != source:
            raise ValueError("release belongs to a different datasource")
        if args.command == "activate":
            activate_release(session, rid, actor=args.by, reason=args.reason)
            release = get_release(session, rid)
    print(release)
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m text2sql.release")
    sub = parser.add_subparsers(dest="command", required=True)
    build = sub.add_parser("build")
    build.add_argument("--by", required=True)
    build.add_argument("--snapshot", type=int)
    build.add_argument("--note", default="")
    activate = sub.add_parser("activate")
    activate.add_argument("id", type=int)
    activate.add_argument("--by", required=True)
    activate.add_argument("--reason", required=True)
    sub.add_parser("show").add_argument("id", nargs="?", default="active")
    return invoke(_dispatch, parser.parse_args(argv))
