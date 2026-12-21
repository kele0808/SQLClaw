"""Provision the local ticket demo. Never called from a worker or web route."""

import logging
from itertools import batched
from pathlib import Path

from sqlalchemy import URL, Connection, create_engine, make_url, text

from text2sql.core.config import get_settings
from text2sql.evaluation.synthetic.fingerprint import Fingerprint, compute
from text2sql.evaluation.synthetic.generator import TABLES, GeneratorConfig, generate

logger = logging.getLogger(__name__)
SCHEMA = Path(__file__).resolve().parents[4] / "deployment/mysql/ticket_demo/schema.sql"
if not SCHEMA.exists():
    SCHEMA = Path(__file__).with_name("schema.sql")
DATABASE = "t2s_business"


def tenant_url(admin: URL, tenant: int) -> URL:
    name = f"t2s_t{tenant}"
    return admin.set(username=name, password=f"{name}_local_only", database=name)


def _views(conn: Connection, admin: URL, tenant: int) -> None:
    url = tenant_url(admin, tenant)
    schema = url.database
    conn.exec_driver_sql(f"CREATE DATABASE IF NOT EXISTS `{schema}` DEFAULT CHARACTER SET utf8mb4")
    for table in TABLES:
        key = "id" if table == "t_tenant" else "tenant_id"
        # Identifiers are fixed fixture constants. DEFINER views let the
        # tenant read only its rows without a grant on the shared base tables.
        conn.exec_driver_sql(
            f"CREATE OR REPLACE SQL SECURITY DEFINER VIEW `{schema}`.`{table}` AS "  # noqa: S608
            f"SELECT * FROM t2s_business.`{table}` WHERE {key} = {tenant}"
        )
    conn.execute(
        text(
            "CREATE USER IF NOT EXISTS :name@'%' IDENTIFIED WITH mysql_native_password BY :password"
        ),
        {"name": url.username, "password": url.password},
    )
    conn.execute(text(f"GRANT SELECT ON `{schema}`.* TO :name@'%'"), {"name": url.username})
    # MySQL EXPLAIN on a DEFINER view needs privileges on underlying objects.
    # Only the internal cost account receives these grants; tenant accounts
    # above retain SELECT on their own view schema for ordinary execution.
    conn.execute(
        text(
            "CREATE USER IF NOT EXISTS 't2s_explain'@'%' "
            "IDENTIFIED WITH mysql_native_password BY 't2s_explain_local_only'"
        )
    )
    conn.execute(text("GRANT SELECT ON t2s_business.* TO 't2s_explain'@'%'"))
    conn.execute(text(f"GRANT SELECT, SHOW VIEW ON `{schema}`.* TO 't2s_explain'@'%'"))


def _check_target(conn: Connection, target: str) -> None:
    version = str(conn.scalar(text("SELECT VERSION()")))
    if not version.startswith({"mysql57": "5.7.", "mysql80": "8.0."}[target]):
        raise ValueError("MySQL version does not match target")
    existing = set(conn.exec_driver_sql("SHOW TABLES").scalars())
    if "_t2s_probe" not in existing or (
        existing.intersection(TABLES) and "_t2s_fingerprint" not in existing
    ):
        raise ValueError("refusing to overwrite an unrecognized database")


def seed(target: str, admin_url: str | None = None) -> Fingerprint:
    settings = get_settings()
    if settings.env not in ("dev", "test"):
        raise ValueError("seed requires a dev or test environment")
    if target not in ("mysql57", "mysql80"):
        raise ValueError("unknown MySQL target")
    secret = (
        settings.seed_mysql57_admin_url if target == "mysql57" else settings.seed_mysql80_admin_url
    )
    if not admin_url and not secret:
        raise ValueError(f"configure T2S_SEED_{target.upper()}_ADMIN_URL")
    admin = make_url(admin_url or (secret.get_secret_value() if secret else ""))
    if admin.host not in {"127.0.0.1", "localhost", "::1", "mysql57", "mysql80"} or admin.query:
        raise ValueError("seed is limited to local Compose instances")
    ddl = SCHEMA.read_text(encoding="utf-8")
    cfg = GeneratorConfig()
    engine = create_engine(admin.set(database=DATABASE), hide_parameters=True)
    try:
        with engine.begin() as conn:
            _check_target(conn, target)
            conn.exec_driver_sql("""CREATE TABLE IF NOT EXISTS _t2s_fingerprint (
                table_name VARCHAR(64) PRIMARY KEY, row_count BIGINT, checksum DECIMAL(30,0))""")
            conn.exec_driver_sql("DELETE FROM _t2s_fingerprint")
            for name in reversed(TABLES):
                conn.exec_driver_sql(f"DROP TABLE IF EXISTS `{name}`")
            for statement in ddl.split(";"):
                if statement.strip():
                    conn.exec_driver_sql(statement)
        data = generate(cfg)
        with engine.begin() as conn:
            for name, rows in data.items():
                logger.info("seeding_table", extra={"table_name": name, "row_count": len(rows)})
                params = ", ".join(["%s"] * len(rows[0]))
                for batch in batched(rows, 1000):
                    conn.exec_driver_sql(f"INSERT INTO `{name}` VALUES ({params})", list(batch))  # noqa: S608
        with engine.begin() as conn:
            for tenant in cfg.tenants:
                _views(conn, admin, tenant)
            result = compute(conn)
            conn.exec_driver_sql(
                "INSERT INTO _t2s_fingerprint VALUES (%s,%s,%s)",
                [(table, *counts) for table, counts in result.items()],
            )
            return result
    finally:
        engine.dispose()
