import pytest

from tests.integration.metadata.conftest import MysqlFixture
from text2sql.db.business import get_business_engine
from text2sql.metadata.collector.mysql import collect_snapshot
from text2sql.metadata.collector.values import collect_values, live_row_estimates
from text2sql.metadata.value_index import plan_value_columns

pytestmark = pytest.mark.integration

ROWS = """
INSERT INTO t_customer (id, tenant_id, code, name) VALUES
  (1, 1001, 'C1', '华东精密有限公司'),
  (2, 1001, 'C2', '华南重工'),
  (3, 1002, 'C3', '北方机械'),
  (4, 1002, 'C4', '北方机械')
"""


def test_collects_distinct_values_with_tenant_keys(mysql_fixture: MysqlFixture) -> None:
    mysql_fixture.execute(ROWS)
    engine = get_business_engine()
    data = collect_snapshot(engine, mysql_fixture.datasource_id)
    decisions = plan_value_columns(data.tables, tenant_column="tenant_id", max_rows=1000)
    reasons = {d.key: d.skip_reason for d in decisions}
    assert reasons == {
        "t_customer.code": "NAME_PATTERN",
        "t_customer.name": None,
        "t_work_order.order_no": "NO_TENANT_KEY",
        "t_work_order.status": "NO_TENANT_KEY",
        "t_work_process.note": "NO_TENANT_KEY",
        "v_open_orders.order_no": "VIEW",
    }

    collected = collect_values(engine, decisions, max_distinct=10, max_length=128, timeout_ms=3000)
    assert [(c.key, c.skip_reason) for c in collected] == [("t_customer.name", None)]
    assert sorted(collected[0].values) == [
        ("1001", "华东精密有限公司"),
        ("1001", "华南重工"),
        ("1002", "北方机械"),
    ]

    too_many = collect_values(engine, decisions, max_distinct=2, max_length=128, timeout_ms=3000)
    assert [(c.key, c.skip_reason, c.values) for c in too_many] == [
        ("t_customer.name", "TOO_MANY_VALUES", ())
    ]


# Spec 02 acceptance 18: a 100 000-row table. `t_digit` x5 generates the rows in about a
# second; ANALYZE TABLE makes TABLE_ROWS accurate (and refreshes the 8.0 stats cache).
BIG_TABLE_SETUP = (
    "CREATE TABLE t_digit (d INT NOT NULL)",
    "INSERT INTO t_digit VALUES (0), (1), (2), (3), (4), (5), (6), (7), (8), (9)",
    """
    CREATE TABLE t_order_big (
      id INT NOT NULL AUTO_INCREMENT,
      tenant_id INT NOT NULL,
      status VARCHAR(16) NULL,
      channel VARCHAR(16) NULL,
      PRIMARY KEY (id),
      KEY ix_tenant_status (tenant_id, status)
    ) ENGINE=InnoDB
    """,
    # Even n -> tenant 1001 with PAID/NEW; odd n -> tenant 1002 with REFUND/NULL.
    """
    INSERT INTO t_order_big (tenant_id, status, channel)
    SELECT 1001 + (n % 2),
           ELT(1 + (n % 4), 'PAID', 'REFUND', 'NEW', NULL),
           ELT(1 + (n % 3), 'web', 'app', '')
    FROM (SELECT a.d + 10 * b.d + 100 * c.d + 1000 * e.d + 10000 * f.d AS n
          FROM t_digit a, t_digit b, t_digit c, t_digit e, t_digit f) AS nums
    """,
    "ANALYZE TABLE t_order_big",
)


def test_big_table_is_read_through_its_index(mysql_fixture: MysqlFixture) -> None:
    for sql in BIG_TABLE_SETUP:
        mysql_fixture.execute(sql)
    engine = get_business_engine()
    data = collect_snapshot(engine, mysql_fixture.datasource_id)
    live = live_row_estimates(engine, data.database_name, server_version=data.server.version)
    assert set(live) == {"t_customer", "t_digit", "t_order_big", "t_work_order", "t_work_process"}
    assert (live["t_order_big"] or 0) > 1000
    decisions = {
        d.key: d
        for d in plan_value_columns(
            data.tables, tenant_column="tenant_id", max_rows=1000, row_estimates=live
        )
    }
    status = decisions["t_order_big.status"]
    assert (status.skip_reason, status.path) == (None, "big_table")
    assert decisions["t_order_big.channel"].skip_reason == "BIG_TABLE_NO_INDEX"
    assert decisions["t_customer.name"].path == "normal"

    collected = collect_values(engine, [status], max_distinct=10, max_length=128, timeout_ms=3000)
    assert [(c.key, c.skip_reason) for c in collected] == [("t_order_big.status", None)]
    assert sorted(collected[0].values) == [
        ("1001", "NEW"),
        ("1001", "PAID"),
        ("1002", "REFUND"),
    ]


def test_null_tenant_is_not_a_single_tenant_value(mysql_fixture: MysqlFixture) -> None:
    mysql_fixture.execute("CREATE TABLE t_tags (tenant_id INT NULL, tag VARCHAR(32))")
    mysql_fixture.execute("INSERT INTO t_tags VALUES (NULL, 'unknown'), (1001, 'vip')")
    engine = get_business_engine()
    data = collect_snapshot(engine, mysql_fixture.datasource_id)
    decisions = plan_value_columns(data.tables, tenant_column="tenant_id", max_rows=1000)
    collected = collect_values(engine, decisions, max_distinct=10, max_length=128, timeout_ms=3000)
    assert next(c.values for c in collected if c.table == "t_tags") == (("1001", "vip"),)


def test_identifier_cannot_be_interpreted_as_a_bind_parameter(mysql_fixture: MysqlFixture) -> None:
    with mysql_fixture.admin.begin() as conn:
        conn.exec_driver_sql("CREATE TABLE t_unusual (tenant_id INT, `:region` VARCHAR(8))")
    mysql_fixture.execute("INSERT INTO t_unusual VALUES (42, 'east')")
    engine = get_business_engine()
    data = collect_snapshot(engine, mysql_fixture.datasource_id)
    decisions = plan_value_columns(data.tables, tenant_column="tenant_id", max_rows=1000)
    collected = collect_values(engine, decisions, max_distinct=5, max_length=16, timeout_ms=500)
    assert next(c.values for c in collected if c.table == "t_unusual") == (("42", "east"),)
