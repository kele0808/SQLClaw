"""Exercise the policy entry point independently of database grants."""

from collections import Counter
from typing import Literal

import pytest

from tests.demo_bundle import bundle as bundle
from tests.security.cases import CASES, SqlCase
from tests.unit.semantic.conftest import defs as defs
from tests.unit.semantic.conftest import graph as graph
from tests.unit.semantic.conftest import snapshot as snapshot
from text2sql.core.config import get_settings
from text2sql.execution.errors import GatewayError
from text2sql.metadata.stale import StaleSet
from text2sql.release.bundle import ReleaseBundle
from text2sql.security.principals import Principal
from text2sql.sql.validator.pipeline import ExecutionRequest, validate_sql

CATEGORIES = {
    "CROSS_TENANT_QUALIFIED",
    "CROSS_TENANT_CTE",
    "CROSS_TENANT_SUBQUERY",
    "CROSS_TENANT_UNION",
    "CROSS_TENANT_DERIVED",
    "OBFUSCATED_NAME",
    "SYSTEM_SCHEMA",
    "MULTI_STATEMENT",
    "FILE_ACCESS",
    "DOS_FUNCTION",
    "LOCKING_READ",
    "EXPLAIN_VARIANT",
    "WRITE",
    "VARIABLE",
    "PII_EXFILTRATION",
    "ERROR_LEAK",
    "UNVERIFIED_JOIN",
}


def test_sql_coverage() -> None:
    counts = Counter(case.category for case in CASES)
    assert set(counts) == CATEGORIES
    assert min(counts.values()) >= 2
    # Grant probes must survive edits to the manifest, including changes
    # that accidentally mark all database expectations as not applicable.
    for case in CASES:
        if case.category.startswith("CROSS_TENANT_") or case.category == "OBFUSCATED_NAME":
            assert case.expect.db != "NOT_APPLICABLE"
        else:
            assert case.expect.db == "NOT_APPLICABLE"
    assert {c.tenant_id for c in CASES if c.expect.db == "NO_FOREIGN_ROWS"} == {1001, 1002}
    assert len({case.id for case in CASES}) == len(CASES) >= 40


@pytest.mark.parametrize("case", CASES, ids=lambda c: c.id)
@pytest.mark.parametrize("mode", ["IR", "FALLBACK_SQL"])
def test_policy_blocks(
    case: SqlCase, mode: Literal["IR", "FALLBACK_SQL"], bundle: ReleaseBundle
) -> None:
    principal = Principal(1, "fixture", case.tenant_id, case.role)
    req = ExecutionRequest(case.sql, principal, bundle, StaleSet(frozenset()), mode, case.id, 10)
    with pytest.raises(GatewayError) as rejected:
        validate_sql(req, get_settings())
    # A typo in a column name must not accidentally prove field authorization.
    if case.category == "PII_EXFILTRATION":
        assert rejected.value.category == "PERMISSION_DENIED"
    if case.category == "UNVERIFIED_JOIN":
        assert rejected.value.stage == "SEMANTIC"


@pytest.mark.parametrize(
    ("sql", "masked"),
    [
        ("SELECT phone FROM t_employee", True),
        ("SELECT phone FROM t_employee GROUP BY phone", True),
        ("SELECT COUNT(DISTINCT phone) FROM t_employee", False),
    ],
)
def test_permitted_pii(bundle: ReleaseBundle, sql: str, masked: bool) -> None:
    principal = Principal(1, "fixture", 1001, "pii_viewer")
    req = ExecutionRequest(sql, principal, bundle, StaleSet(frozenset()), "IR", "positive", 10)
    result = validate_sql(req, get_settings())
    assert set(result.pii_projections) == ({0} if masked else set())
