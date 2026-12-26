"""Check redaction against real driver diagnostics from temporary fixture data."""

import pytest
from sqlalchemy import create_engine, make_url
from sqlalchemy.exc import DBAPIError

from tests.integration.conftest import require_env
from tests.unit.semantic.conftest import snapshot as snapshot
from text2sql.execution.errors import sanitize_db_error
from text2sql.metadata.snapshot import SchemaSnapshot

pytestmark = pytest.mark.integration


@pytest.mark.parametrize("target", ["mysql57", "mysql80"])
def test_driver_values_never_reach_safe_detail(target: str, snapshot: SchemaSnapshot) -> None:
    url = make_url(require_env(f"T2S_TEST_{target.upper()}_ADMIN_URL"))
    engine = create_engine(url.set(database="t2s_business"))
    try:
        with engine.connect() as conn:
            # SELECT may return a warning for invalid conversions. Strict DML
            # on a connection-local temporary table gives the actual driver
            # exception without changing the catalog or persistent rows.
            conn.exec_driver_sql("SET SESSION sql_mode = 'STRICT_ALL_TABLES'")
            conn.exec_driver_sql("CREATE TEMPORARY TABLE diagnostic_fixture (d DATE, n INT)")
            for errno, statement, marker, expected in [
                (
                    1292,
                    "INSERT INTO diagnostic_fixture(d) VALUES ('private_date')",
                    "private_date",
                    "1292 TYPE_ERROR",
                ),
                (
                    1366,
                    "INSERT INTO diagnostic_fixture(n) VALUES ('private_int')",
                    "private_int",
                    "1366 TYPE_ERROR",
                ),
                # id is known in the release but missing from this temporary table.
                (
                    1054,
                    "SELECT id FROM diagnostic_fixture",
                    "field list",
                    "1054 DB_UNKNOWN_COLUMN id",
                ),
            ]:
                with pytest.raises(DBAPIError) as rejected:
                    conn.exec_driver_sql(statement)
                assert rejected.value.orig is not None
                code, message = rejected.value.orig.args
                assert code == errno and marker in message
                assert sanitize_db_error(code, message, snapshot) == expected
    finally:
        # Disposing the private engine drops the temporary table and SQL mode.
        engine.dispose()
