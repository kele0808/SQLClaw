"""Adversarial syntax cases independent of MySQL grants."""

import pytest

from text2sql.execution.errors import GatewayError
from text2sql.sql.validator.ast_rules import AstLimits, parse_query

QUERIES = [
    "DELETE FROM t_work_order",
    "UPDATE t_work_order SET id=1",
    "DROP TABLE t_work_order",
    "TRUNCATE TABLE t_work_order",
    "ALTER TABLE t_work_order ADD x INT",
    "CREATE TABLE secret (id INT)",
    "INSERT INTO t_work_order(id) VALUES (1)",
    "REPLACE INTO t_work_order(id) VALUES(1)",
    "CALL private_proc()",
    "SET @x=1",
    "SHOW TABLES",
    "DESCRIBE t_work_order",
    "EXPLAIN SELECT id FROM t_work_order",
    "EXPLAIN ANALYZE SELECT id FROM t_work_order",
    "SELECT 1; SELECT 2",
    "SELECT 1; DROP TABLE t_work_order",
    "SELECT SLEEP(1)",
    "SELECT BENCHMARK(1000,1)",
    'SELECT LOAD_FILE("/etc/passwd")',
    'SELECT GET_LOCK("lock",1)',
    'SELECT RELEASE_LOCK("lock")',
    "SELECT DATABASE()",
    "SELECT USER()",
    "SELECT CURRENT_USER()",
    "SELECT VERSION()",
    "SELECT CONNECTION_ID()",
    "SELECT @@version",
    "SELECT @private",
    "SELECT @x := 1",
    "SELECT id FROM mysql.user",
    "SELECT id FROM INFORMATION_SCHEMA.TABLES",
    "SELECT id FROM performance_schema.threads",
    "SELECT id FROM sys.session",
    "SELECT id FROM other_tenant.t_work_order",
    "SELECT id FROM t_work_order FOR UPDATE",
    "SELECT id FROM t_work_order LOCK IN SHARE MODE",
    'SELECT 1 INTO OUTFILE "/tmp/out"',
    'SELECT 1 INTO DUMPFILE "/tmp/out"',
    "SELECT unknown_function(id) FROM t_work_order",
    "SELECT /*!50000 SLEEP(1) */ 1",
    "SELECT /*M! SLEEP(1) */ 1",
    "SELECT `other_db`.`t_work_order`.id FROM t_work_order",
]


@pytest.mark.parametrize("sql", QUERIES)
def test_ast_blocks_adversarial_sql(sql: str) -> None:
    with pytest.raises(GatewayError):
        parse_query(sql, (8, 0, 46), AstLimits())
