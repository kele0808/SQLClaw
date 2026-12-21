"""Local administrative CLI for tenant-bound API identities."""

import argparse
import sys
from collections.abc import Sequence

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from text2sql.core.errors import AppError
from text2sql.db.system import session_scope
from text2sql.security.authentication import create_principal, disable_principal
from text2sql.security.records import PrincipalRecord


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m text2sql.security")
    commands = parser.add_subparsers(dest="group", required=True)
    principal = commands.add_parser("principals").add_subparsers(dest="action", required=True)
    create = principal.add_parser("create")
    create.add_argument("--user", required=True)
    create.add_argument("--tenant", required=True, type=int)
    create.add_argument("--role", required=True, choices=("analyst", "pii_viewer", "admin"))
    principal.add_parser("disable").add_argument("--user", required=True)
    principal.add_parser("list")
    args = parser.parse_args(argv)
    try:
        with session_scope() as session:
            if args.action == "create":
                _, key = create_principal(
                    session, user_id=args.user, tenant_id=args.tenant, role=args.role
                )
            elif args.action == "disable":
                disable_principal(session, args.user)
            else:
                rows = session.execute(
                    select(
                        PrincipalRecord.user_id,
                        PrincipalRecord.tenant_id,
                        PrincipalRecord.role,
                        PrincipalRecord.active,
                    ).order_by(PrincipalRecord.user_id)
                ).all()
        if args.action == "create":
            print(key)
        elif args.action == "list":
            for row in rows:
                print(*row)
        return 0
    except (AppError, ValueError, SQLAlchemyError) as exc:
        print(
            str(exc) if isinstance(exc, (AppError, ValueError)) else "identity database error",
            file=sys.stderr,
        )
        return 1
