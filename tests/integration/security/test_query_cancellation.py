"""Verify same-account KILL against disposable MySQL instances."""

import time
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace

import pytest
from pydantic import SecretStr
from sqlalchemy import create_engine, make_url

from tests.demo_bundle import bundle as bundle
from tests.integration.conftest import require_env
from tests.unit.semantic.conftest import defs as defs
from tests.unit.semantic.conftest import graph as graph
from tests.unit.semantic.conftest import snapshot as snapshot
from text2sql.core.config import get_settings
from text2sql.evaluation.synthetic.fingerprint import Fingerprint
from text2sql.evaluation.synthetic.seed import tenant_url
from text2sql.execution.connection_pool import TenantPools
from text2sql.execution.cost_checker import CostChecker
from text2sql.execution.errors import GatewayError
from text2sql.metadata.stale import StaleSet
from text2sql.release.bundle import ReleaseBundle
from text2sql.security.principals import Principal
from text2sql.sql.validator.pipeline import ExecutionRequest, validate_sql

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


@pytest.mark.parametrize("target", ["mysql57", "mysql80"])
def test_waiting_explain_is_cancelled(
    target: str, demo_fingerprints: Mapping[str, Fingerprint], bundle: ReleaseBundle
) -> None:
    admin_url = make_url(require_env(f"T2S_TEST_{target.upper()}_ADMIN_URL"))
    settings = get_settings().model_copy(deep=True)
    settings.explain_timeout_s = 4
    settings.tenant_db_urls = {
        "1001": SecretStr(tenant_url(admin_url, 1001).render_as_string(hide_password=False))
    }
    settings.explain_db_url = SecretStr(
        admin_url.set(
            username="t2s_explain",
            password="t2s_explain_local_only",  # noqa: S106
            database="t2s_business",
        ).render_as_string(hide_password=False)
    )
    checker = CostChecker(settings)
    admin = create_engine(admin_url)
    try:
        with admin.connect() as locker, admin.connect() as observer:
            version = locker.dialect.server_version_info
            assert version is not None
            req = ExecutionRequest(
                "SELECT id FROM t_work_order",
                Principal(1, "fixture", 1001, "analyst"),
                replace(bundle, db_version=(int(version[0]), int(version[1]), int(version[2]))),
                StaleSet(frozenset()),
                "IR",
                "waiting-plan",
                10,
            )
            checked = validate_sql(req, settings)
            # Warm the cost pool and rule out grant or dialect failures before
            # starting the timed experiment. EXPLAIN need not evaluate SLEEP.
            assert checker.explain(checked, req).max_rows_product > 0
            with ThreadPoolExecutor(max_workers=1) as worker:
                locker.exec_driver_sql("LOCK TABLES t2s_business.t_work_order WRITE")
                try:
                    future = worker.submit(checker.explain, checked, req)
                    deadline = time.monotonic() + settings.explain_timeout_s + 1
                    observed: set[int] = set()
                    while not future.done() and time.monotonic() < deadline:
                        observed.update(
                            row[0]
                            for row in observer.exec_driver_sql("SHOW FULL PROCESSLIST")
                            if row[1] == "t2s_explain"
                            and row[3] == "t2s_t1001"
                            and (row[7] or "").startswith("EXPLAIN FORMAT=JSON ")
                            and "t_work_order" in row[7]
                        )
                        if observed:
                            break
                        time.sleep(0.02)
                    with pytest.raises(GatewayError) as exc:
                        future.result(timeout=settings.explain_timeout_s + 4)
                    assert exc.value.category == "TIMEOUT"
                    assert len(observed) == 1
                    # Keep the blocker in place so unlocking cannot masquerade
                    # as successful cancellation of the observed statement.
                    active = observer.exec_driver_sql("SHOW FULL PROCESSLIST")
                    assert not any(row[0] in observed and row[4] == "Query" for row in active)
                finally:
                    locker.exec_driver_sql("UNLOCK TABLES")
            assert checker.explain(checked, req).max_rows_product > 0
    finally:
        checker.close()
        admin.dispose()
