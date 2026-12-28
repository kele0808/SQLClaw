from fastapi import APIRouter, FastAPI

from text2sql import __version__
from text2sql.api.errors import register_error_handlers
from text2sql.api.middleware import TraceIdMiddleware
from text2sql.api.routes import access, changes, health, history, operations, query, releases

API_V1_PREFIX = "/api/v1"


def build_api_v1_router() -> APIRouter:
    router = APIRouter(prefix=API_V1_PREFIX)
    router.include_router(access.router)
    router.include_router(changes.router)
    router.include_router(query.router)
    router.include_router(history.router)
    router.include_router(operations.router)
    router.include_router(releases.router)
    return router


def create_app() -> FastAPI:
    app = FastAPI(title="text2sql", version=__version__)
    app.add_middleware(TraceIdMiddleware)
    register_error_handlers(app)
    app.include_router(health.router)
    app.include_router(build_api_v1_router())
    return app
