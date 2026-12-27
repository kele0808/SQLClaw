"""Tenant-only MySQL engines and bounded query cancellation."""

import logging
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from threading import Event, Lock, Timer
from typing import TypeVar

from sqlalchemy import Connection, Engine, create_engine, make_url
from sqlalchemy.exc import SQLAlchemyError

from text2sql.core.config import Settings
from text2sql.execution.errors import GatewayError, classify_db_error
from text2sql.metadata.snapshot import check_supported_version, target_key

T = TypeVar("T")


class TenantPools:
    """Own per-tenant engines and dispose them when the gateway shuts down.

    This class supplies connection mechanics only. Gateway must validate SQL,
    authorize the principal and enforce the row budget before using it.
    CostChecker uses a distinct instance with isolated cost credentials.
    """

    def __init__(self, settings: Settings):
        self.settings = settings
        self._engines: dict[str, Engine] = {}
        self._lock = Lock()

    def engine(self, tenant: int) -> Engine:
        secret = self.settings.tenant_db_urls.get(str(tenant))
        if secret is None:
            raise GatewayError("TENANT_NOT_CONFIGURED", "EXECUTION", "租户未配置连接")
        url = make_url(secret.get_secret_value())
        if (
            url.username in (None, "root", "t2s_ro")
            or not url.database
            or url.query.keys() - {"charset"}
        ):
            raise GatewayError("TENANT_NOT_CONFIGURED", "EXECUTION", "租户连接配置无效")
        key = str(tenant)
        with self._lock:
            if key not in self._engines:
                engine = create_engine(
                    url,
                    pool_size=2,
                    max_overflow=2,
                    pool_pre_ping=True,
                    hide_parameters=True,
                    connect_args={
                        "read_timeout": self.settings.query_timeout_s + 2,
                        "connect_timeout": 5,
                        "charset": "utf8mb4",
                        "init_command": "SET SESSION TRANSACTION READ ONLY",
                    },
                )
                self._engines[key] = engine
            return self._engines[key]

    @contextmanager
    def connection(self, tenant: int) -> Iterator[Connection]:
        with self.engine(tenant).connect() as conn:
            version = conn.dialect.server_version_info
            if version is None:
                raise GatewayError("DB_UNAVAILABLE", "EXECUTION", "数据库版本不可用")
            numeric = (int(version[0]), int(version[1]), int(version[2]))
            check_supported_version(numeric)
            target_key(numeric)
            conn.exec_driver_sql(
                f"SET SESSION max_execution_time = {self.settings.query_timeout_s * 1000}"
            )
            conn.commit()
            yield conn

    def run(self, conn: Connection, tenant: int, timeout: float, work: Callable[[], T]) -> T:
        """Run one bounded operation while retaining exclusive connection ownership.

        ``work`` includes fetching, not just submitting the SQL, so streaming
        cannot outlive the deadline. The connection ID is captured while this
        caller owns the checkout. Cancellation uses the same account to avoid
        granting PROCESS or cross-account thread termination privileges.
        """
        connection_id = int(conn.exec_driver_sql("SELECT CONNECTION_ID()").scalar_one())
        # A timer may wake just as work completes. The done flag avoids an
        # unnecessary KILL, and join below prevents a late timer from targeting
        # a connection already returned to the pool for another request.
        done = Event()
        expired = Event()
        engine = self.engine(tenant)

        def cancel() -> None:
            if done.is_set():
                return
            expired.set()
            try:
                # A fresh DBAPI connection avoids waiting behind the exhausted pool.
                raw = engine.dialect.connect(
                    *engine.dialect.create_connect_args(engine.url)[0],
                    **(
                        dict(engine.dialect.create_connect_args(engine.url)[1])
                        | {"connect_timeout": 5, "read_timeout": 5}
                    ),
                )
                try:
                    cursor = raw.cursor()
                    try:
                        cursor.execute(f"KILL QUERY {connection_id}")
                    finally:
                        cursor.close()
                finally:
                    raw.close()
            except Exception:
                # The original operation still fails closed as TIMEOUT.
                logging.getLogger(__name__).warning("query_cancellation_failed")

        timer = Timer(timeout, cancel)
        timer.daemon = True
        timer.start()
        try:
            result = work()
            if expired.is_set():
                raise GatewayError("TIMEOUT", "EXECUTION", "查询执行超时")
            return result
        except SQLAlchemyError as exc:
            # MySQL's statement deadline can fire before our timer. Treat both
            # paths identically, including retirement of the interrupted checkout.
            args = getattr(getattr(exc, "orig", None), "args", ())
            if args and isinstance(args[0], int) and classify_db_error(args[0]) == "TIMEOUT":
                expired.set()
            if expired.is_set():
                raise GatewayError("TIMEOUT", "EXECUTION", "查询执行超时") from None
            raise
        finally:
            done.set()
            timer.cancel()
            # Cancellation must finish before returning this connection to the
            # pool, otherwise a late KILL could interrupt its next borrower.
            timer.join()
            if expired.is_set():
                conn.invalidate()

    def close(self) -> None:
        with self._lock:
            for engine in self._engines.values():
                engine.dispose()
            self._engines.clear()
