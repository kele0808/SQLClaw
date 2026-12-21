"""Verify same-account KILL against disposable MySQL instances."""

import time
from collections.abc import Mapping

import pytest
from pydantic import SecretStr
from sqlalchemy import create_engine, make_url

from tests.integration.conftest import require_env
from text2sql.core.config import get_settings
from text2sql.evaluation.synthetic.fingerprint import Fingerprint
from text2sql.evaluation.synthetic.seed import tenant_url
from text2sql.execution.connection_pool import TenantPools
from text2sql.execution.errors import GatewayError

pytestmark = pytest.mark.integration


@pytest.mark.parametrize("target", ["mysql57", "mysql80"])
def test_real_query_cancel_and_connection_recovery(
    target: str, demo_fingerprints: Mapping[str, Fingerprint]
) -> None:
    admin_url = make_url(require_env(f"T2S_TEST_{target.upper()}_ADMIN_URL"))
    settings = get_settings().model_copy(deep=True)
    settings.query_timeout_s = 10
    settings.tenant_db_urls = {
        "1001": SecretStr(tenant_url(admin_url, 1001).render_as_string(hide_password=False))
    }
    pools = TenantPools(settings)
    admin = create_engine(admin_url)
    try:
        with pools.connection(1001) as conn:
            connection_id = int(conn.exec_driver_sql("SELECT CONNECTION_ID()").scalar_one())

            def slow_operation() -> None:
                # This known fixture query is internal to the cancellation test.
                # User SQL still passes the gateway's SLEEP rejection rule.
                conn.exec_driver_sql("SELECT SLEEP(5)").close()

            started = time.monotonic()
            with pytest.raises(GatewayError) as timeout:
                pools.run(conn, 1001, 1, slow_operation)
            # A flag raised only after SLEEP finishes would also look like a
            # timeout. Require early termination before its five-second end.
            assert time.monotonic() - started < 4
            assert timeout.value.category == "TIMEOUT"
            assert conn.invalidated
        with admin.connect() as inspector:
            active = inspector.exec_driver_sql("SHOW FULL PROCESSLIST").all()
        assert not any(row[0] == connection_id and row[4] == "Query" for row in active)
        with pools.connection(1001) as recovered:
            assert recovered.exec_driver_sql("SELECT 1").scalar_one() == 1
    finally:
        pools.close()
        admin.dispose()
