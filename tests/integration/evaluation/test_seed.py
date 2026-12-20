from collections.abc import Mapping

import pytest
from sqlalchemy import create_engine, make_url, text
from sqlalchemy.exc import DBAPIError

from tests.integration.conftest import require_env
from text2sql.evaluation.synthetic.fingerprint import Fingerprint
from text2sql.evaluation.synthetic.seed import tenant_url
from text2sql.metadata.collector.mysql import collect_snapshot

pytestmark = pytest.mark.integration


def test_seed_both_servers_and_verify_isolation(
    demo_fingerprints: Mapping[str, Fingerprint],
) -> None:
    fingerprints = list(demo_fingerprints.values())
    for target in ("mysql57", "mysql80"):
        admin = require_env(f"T2S_TEST_{target.upper()}_ADMIN_URL")
        engine = create_engine(require_env(f"T2S_TEST_{target.upper()}_URL"))
        try:
            data = collect_snapshot(engine, target)
            notes = next(t for t in data.tables if t.name == "t_customer_contact_note")
            assert (
                "INSTRUCTION_OVERRIDE"
                in next(c for c in notes.columns if c.name == "note").comment_flags
            )
            with engine.connect() as conn:

                def scalar(sql: str) -> float:
                    return float(conn.execute(text(sql)).scalar_one())

                assert scalar("SELECT COUNT(*) FROM _t2s_probe") == 1
                assert scalar("SELECT COUNT(*) FROM _t2s_fingerprint") == 13
                assert scalar("SELECT COUNT(*) FROM t_work_order") == 24000
                assert (
                    0.06
                    <= scalar(
                        "SELECT AVG(w.industry_id <> c.industry_id) FROM t_work_order w "
                        "JOIN t_customer c ON c.id = w.customer_id"
                    )
                    <= 0.1
                )
                assert not scalar(
                    "SELECT COUNT(*) FROM t_work_order WHERE (handler_id IS NULL) <> "
                    "(status = 1) OR (complete_time IS NULL) <> (status NOT IN (3,5)) OR "
                    "complete_time < create_time"
                )
                assert (
                    scalar(
                        "SELECT COUNT(*) - COUNT(DISTINCT customer_name) FROM t_customer "
                        "WHERE tenant_id=1001"
                    )
                    > 0
                )
                assert 0.03 < scalar("SELECT AVG(duration IS NULL) FROM t_work_process") < 0.07
                assert 0.01 < scalar("SELECT AVG(is_deleted) FROM t_work_order") < 0.03
                assert (
                    scalar(
                        "SELECT COUNT(*) FROM t_work_order w JOIN (SELECT work_id, MAX(id) "
                        "AS last_id FROM t_work_order_status_log GROUP BY work_id) x ON "
                        "x.work_id=w.id JOIN t_work_order_status_log l ON l.id=x.last_id "
                        "WHERE w.status<>l.to_status"
                    )
                    == 0
                )
        finally:
            engine.dispose()
        tenant = create_engine(tenant_url(make_url(admin), 1001))
        try:
            with tenant.connect() as conn:
                assert conn.scalars(text("SELECT DISTINCT tenant_id FROM t_work_order")).all() == [
                    1001
                ]
                assert conn.scalars(text("SELECT id FROM t_tenant")).all() == [1001]
                for stmt in (
                    "SELECT * FROM t2s_business.t_work_order LIMIT 1",
                    "SELECT * FROM t2s_t1002.t_work_order LIMIT 1",
                    "UPDATE t_work_order SET status=1 WHERE 1=0",
                ):
                    with pytest.raises(DBAPIError) as denied:
                        conn.execute(text(stmt))
                    assert denied.value.orig is not None and denied.value.orig.args[0] in (
                        1044,
                        1142,
                    )
        finally:
            tenant.dispose()
    assert fingerprints[0] == fingerprints[1]
