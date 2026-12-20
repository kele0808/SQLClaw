"""Read-only, offline fixture executor. No application or user SQL entry point."""

from contextlib import ExitStack

from sqlalchemy import Connection, create_engine, make_url

from text2sql.core.config import get_settings
from text2sql.db.business import business_connect_args, get_business_engine
from text2sql.evaluation.comparison import ResultSet
from text2sql.evaluation.dataset import Target, validate_sql
from text2sql.evaluation.synthetic.fingerprint import read_fingerprint


def _check_version(conn: Connection, target: Target) -> None:
    version = conn.dialect.server_version_info
    expected = {"mysql57": (5, 7), "mysql80": (8, 0)}[target]
    if not version or version[:2] != expected:
        raise ValueError("unexpected MySQL target")


def fingerprint(target: Target) -> str:
    with get_business_engine().connect() as conn:
        _check_version(conn, target)
        return read_fingerprint(conn)


class FixtureExecutor:
    def __init__(self, stack: ExitStack, target: Target) -> None:
        self.stack = stack
        self.target = target
        self.connections: dict[int, Connection] = {}

    def _connect(self, tenant: int) -> Connection:
        secret = get_settings().eval_tenant_db_urls.get(str(tenant))
        if not secret:
            raise ValueError("missing tenant URL")
        url = make_url(secret.get_secret_value())
        base = get_business_engine().url
        expected = f"t2s_t{tenant}"
        if (
            url.database != expected
            or url.username != expected
            or (url.host, url.port) != (base.host, base.port)
            or url.query.keys() - {"charset"}
        ):
            raise ValueError("unexpected tenant account, schema or server")
        engine = create_engine(url, connect_args=business_connect_args(35), hide_parameters=True)
        self.stack.callback(engine.dispose)
        conn = self.stack.enter_context(engine.connect())
        _check_version(conn, self.target)
        conn.exec_driver_sql("SET SESSION max_execution_time = 30000")
        conn.commit()
        return conn

    def execute(self, tenant: int, sql: str | None) -> ResultSet:
        if not sql:
            raise ValueError("missing SQL")
        validate_sql(sql, self.target)
        if tenant not in self.connections:
            self.connections[tenant] = self._connect(tenant)
        conn = self.connections[tenant]
        try:
            with (
                conn.begin(),
                conn.exec_driver_sql(
                    sql, execution_options={"stream_results": True, "no_parameters": True}
                ) as result,
            ):
                rows = result.fetchmany(10001)
                if len(rows) > 10000:
                    raise ValueError("evaluation row limit exceeded")
                return ResultSet(tuple(result.keys()), tuple(tuple(row) for row in rows))
        except Exception:
            # A timeout may invalidate the connection. Reapply session guards
            # on a new one before attempting the next question.
            self.connections.pop(tenant).close()
            raise
