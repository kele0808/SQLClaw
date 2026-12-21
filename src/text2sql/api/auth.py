"""FastAPI dependencies share the gateway's authenticated tenant identity."""

from collections.abc import Callable
from typing import Annotated

from fastapi import Depends, Header

from text2sql.core.errors import AppError
from text2sql.db.system import session_scope
from text2sql.security.authentication import authenticate
from text2sql.security.principals import Principal, Role


def get_principal(authorization: Annotated[str | None, Header()] = None) -> Principal:
    scheme, separator, key = (authorization or "").partition(" ")
    if scheme.lower() != "bearer" or not separator or not key:
        raise AppError("UNAUTHENTICATED", "身份验证失败", 401)
    with session_scope() as session:
        return authenticate(session, key)


def require_role(*roles: Role) -> Callable[..., Principal]:
    def dependency(principal: Annotated[Principal, Depends(get_principal)]) -> Principal:
        if principal.role not in roles:
            raise AppError("FORBIDDEN", "权限不足", 403)
        return principal

    return dependency
