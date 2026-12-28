"""Serve identical, same-origin assets in a checkout and an installed wheel."""

from pathlib import Path

from starlette.responses import Response
from starlette.staticfiles import StaticFiles
from starlette.types import Scope

_PACKAGED = Path(__file__).resolve().parents[1] / "frontend"
_SOURCE = Path(__file__).resolve().parents[3] / "apps" / "frontend"


class QueryUI(StaticFiles):
    def __init__(self) -> None:
        super().__init__(directory=_PACKAGED if _PACKAGED.is_dir() else _SOURCE, html=True)

    async def get_response(self, path: str, scope: Scope) -> Response:
        response = await super().get_response(path, scope)
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
        )
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response
