"""Trusted local operator entry point. HTTP callers must authenticate separately."""

import argparse
import sys
from collections.abc import Sequence
from datetime import date
from typing import cast

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from text2sql.agent.examples import export_example
from text2sql.agent.records import QueryExecution
from text2sql.agent.service import QueryOptions, QueryRequest, run_query
from text2sql.core.config import get_settings
from text2sql.core.errors import AppError
from text2sql.db.system import session_scope
from text2sql.release.bundle import load_bundle
from text2sql.security.principals import Principal, Role
from text2sql.security.records import PrincipalRecord


def _principal(user: str) -> Principal:
    # A local operator may select an existing identity, never its grants.
    with session_scope() as session:
        row = session.scalar(select(PrincipalRecord).filter_by(user_id=user))
        if row is None or not row.active or row.role not in ("analyst", "pii_viewer", "admin"):
            raise AppError("UNAUTHENTICATED", "身份不存在或已停用", 401)
        return Principal(row.id, row.user_id, row.tenant_id, cast(Role, row.role))


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m text2sql.agent")
    commands = parser.add_subparsers(dest="command", required=True)
    ask = commands.add_parser("ask", help="按已启用的用户身份发起分析查询")
    ask.add_argument("question")
    ask.add_argument("--user", required=True)
    ask.add_argument("--as-of", type=date.fromisoformat)
    ask.add_argument("--dry-run", action="store_true", help="只预检，不取数")
    export = commands.add_parser("export-example", help="导出需人工复核的本地草稿")
    export.add_argument("query_id")
    export.add_argument("--by", required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "export-example":
            settings = get_settings()
            with session_scope() as session:
                query = session.get(QueryExecution, args.query_id)
                if (
                    not query
                    or query.release_id is None
                    or query.datasource_id != settings.datasource_id
                ):
                    raise AppError("NOT_FOUND", "找不到可导出的查询", 404)
                bundle = load_bundle(session, query.release_id)
                path = export_example(query, bundle, settings.semantic_dir, args.by)
            print(f"已生成 {path}，请在共享前复核原始问题与过滤值")
            return 0
        request = QueryRequest(
            datasource_id=get_settings().datasource_id,
            question=args.question,
            options=QueryOptions(auto_execute=not args.dry_run),
        )
        response = run_query(request, _principal(args.user), as_of=args.as_of)
        # Limit only the terminal copy. Execution counters and the persisted
        # truncation flag describe the gateway result, not the CLI display.
        display = response.model_copy(update={"data": response.data[:20]})
        if len(response.data) > 20:
            display.warnings = [*response.warnings, "命令行仅展示前 20 行"]
        print(display.model_dump_json(indent=2))
        return 0 if response.status in ("completed", "needs_clarification") else 1
    except AppError as error:
        print(error.message, file=sys.stderr)
    except FileExistsError:
        print("样例文件已存在，未覆盖", file=sys.stderr)
    except (SQLAlchemyError, ValidationError, ValueError, OSError):
        print("查询参数无效或系统库不可用", file=sys.stderr)
    return 1
