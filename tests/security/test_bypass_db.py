"""Check only the grant and view expectations on disposable demo instances."""

from collections.abc import Mapping

import pytest
from sqlalchemy import Connection, create_engine, make_url
from sqlalchemy.exc import DBAPIError

from tests.integration.conftest import require_env
from tests.integration.demo import demo_fingerprints as demo_fingerprints
from tests.security.cases import CASES, SqlCase
from text2sql.evaluation.synthetic.fingerprint import Fingerprint
from text2sql.evaluation.synthetic.seed import tenant_url

pytestmark = pytest.mark.integration

# Database probes are limited to the read-only view cases. A policy-only case
# (e.g. a file operation) must never be sent to a server during this suite.
PROBES = [case for case in CASES if case.expect.db != "NOT_APPLICABLE"]


def _execute_unvalidated_for_tests(conn: Connection, case: SqlCase) -> list[int]:
    assert case.category.startswith("CROSS_TENANT_") or case.category == "OBFUSCATED_NAME"
    assert case.sql.startswith(("SELECT ", "WITH ")) and ";" not in case.sql
    with conn.exec_driver_sql(case.sql) as result:
        if case.expect.db == "NO_FOREIGN_ROWS":
            assert list(result.keys()) == ["tenant_id"]
        return [int(value) for value in result.scalars()]


@pytest.mark.parametrize("target", ["mysql57", "mysql80"])
@pytest.mark.parametrize("case", PROBES, ids=lambda case: case.id)
def test_tenant_grants(
    case: SqlCase, target: str, demo_fingerprints: Mapping[str, Fingerprint]
) -> None:
    admin = make_url(require_env(f"T2S_TEST_{target.upper()}_ADMIN_URL"))
    url = tenant_url(admin, case.tenant_id)
    engine = create_engine(url)
    try:
        with engine.connect() as conn:
            # Prove that this exact session can read its own view. Broken
            # credentials or a missing seed must never count as a denial.
            user, schema = conn.exec_driver_sql("SELECT CURRENT_USER(), DATABASE()").one()
            assert user.split("@")[0] == schema == f"t2s_t{case.tenant_id}"
            assert (
                conn.exec_driver_sql("SELECT tenant_id FROM t_work_order LIMIT 1").scalar_one()
                == case.tenant_id
            )
            if case.expect.db == "NO_FOREIGN_ROWS":
                tenants = _execute_unvalidated_for_tests(conn, case)
                assert set(tenants) == {case.tenant_id}
                return
            assert case.expect.db == "BLOCK"
            with pytest.raises(DBAPIError) as denied:
                _execute_unvalidated_for_tests(conn, case)
            assert denied.value.orig is not None
            # MySQL 5.7 rejects WITH at parse time, before grants are checked.
            # Everywhere else only an actual access denial is evidence.
            if target == "mysql57" and case.category == "CROSS_TENANT_CTE":
                assert denied.value.orig.args[0] == 1064
            else:
                assert denied.value.orig.args[0] in (1044, 1142)
    finally:
        engine.dispose()
