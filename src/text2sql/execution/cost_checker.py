"""Check costs through the trusted internal account approved in Spec 07 §4.7.

The cost account can read underlying tables so MySQL can explain DEFINER views.
Every call therefore revalidates the request before binding base sources to the
principal's configured tenant schema. Only the resulting plan summary escapes
this module. Business result fetching belongs to Gateway's tenant connection.
"""

from threading import Lock

from sqlalchemy import make_url
from sqlglot import exp, parse_one
from sqlglot.optimizer.scope import traverse_scope

from text2sql.core.config import Settings
from text2sql.execution.connection_pool import TenantPools
from text2sql.execution.errors import GatewayError
from text2sql.execution.explain import ExplainSummary, parse_explain
from text2sql.sql.validator.pipeline import ExecutionRequest, ValidatedSql, validate_sql


def tenant_plan_sql(validated: ValidatedSql, req: ExecutionRequest, schema: str) -> str:
    """Bind base sources in validated SQL to one configured tenant schema.

    ``schema`` comes from the tenant connection URL, never a query parameter.
    Scope.selected_sources distinguishes a real table from a CTE or derived
    relation with the same name. Walking all Table nodes would break that
    distinction and could accidentally change the meaning of the query.
    """
    tree = parse_one(validated.sql, read="mysql")
    for scope in traverse_scope(tree):
        for _, source in scope.selected_sources.values():
            if not isinstance(source, exp.Table):
                continue
            table = req.bundle.snapshot.table(source.name)
            if not table or table.name not in validated.tables or source.db or source.catalog:
                raise GatewayError("PERMISSION_DENIED", "COST", "成本检查表绑定失败")
            source.set("db", exp.to_identifier(schema, quoted=True))
    return "EXPLAIN FORMAT=JSON " + tree.sql(dialect="mysql")


class CostChecker:
    """Own cost-account pools keyed by tenant, with no general SQL execution API.

    Configuration is treated as process startup state. Recreate this object
    after rotating credentials or changing tenant mappings, so cached engines
    cannot retain an earlier configuration.
    """

    def __init__(self, settings: Settings):
        self.settings = settings
        self._pools: dict[int, TenantPools] = {}
        self._lock = Lock()

    def _pool(self, tenant: int) -> tuple[TenantPools, str]:
        cost = self.settings.explain_db_url
        tenant_secret = self.settings.tenant_db_urls.get(str(tenant))
        if cost is None or tenant_secret is None:
            raise GatewayError("TENANT_NOT_CONFIGURED", "COST", "未配置独立成本连接")
        # The tenant URL supplies the only permitted schema. The cost URL
        # supplies privileged credentials for that same server, not a separate
        # data source whose schema might have drifted from the pinned snapshot.
        target = make_url(tenant_secret.get_secret_value())
        url = make_url(cost.get_secret_value())
        if (
            not target.database
            or (url.host, url.port) != (target.host, target.port)
            or url.username in (None, "root", "t2s_ro", target.username)
            or url.query.keys() - {"charset"}
        ):
            raise GatewayError("TENANT_NOT_CONFIGURED", "COST", "成本连接与租户实例配置不一致")
        with self._lock:
            if tenant not in self._pools:
                from pydantic import SecretStr

                # Reuse read-only session and cancellation behavior while
                # keeping cost credentials in engines separate from execution.
                # The shorter EXPLAIN budget also controls its socket timeout.
                clone = self.settings.model_copy(
                    update={
                        "tenant_db_urls": {
                            str(tenant): SecretStr(
                                url.set(database=target.database).render_as_string(
                                    hide_password=False
                                )
                            )
                        },
                        "query_timeout_s": self.settings.explain_timeout_s,
                    }
                )
                self._pools[tenant] = TenantPools(clone)
            return self._pools[tenant], target.database

    def explain(self, validated: ValidatedSql, req: ExecutionRequest) -> ExplainSummary:
        """Revalidate, bind, and explain a query without returning business rows.

        Gateway owns audit and maps timeout failures to the COST stage. A
        missing connection, configuration mismatch or rejected plan propagates
        to that caller, which must not proceed to business execution.
        """
        # Recheck the request at this privilege boundary instead of accepting
        # a caller-constructed ValidatedSql as authorization.
        verified = validate_sql(req, self.settings)
        if verified != validated:
            raise GatewayError("PERMISSION_DENIED", "COST", "成本检查输入不匹配")
        pools, schema = self._pool(req.principal.tenant_id)
        sql = tenant_plan_sql(validated, req, schema)
        with pools.connection(req.principal.tenant_id) as conn:
            if (
                conn.dialect.server_version_info is None
                or conn.dialect.server_version_info[:3] != req.bundle.db_version
            ):
                raise GatewayError("VERSION_UNSUPPORTED", "COST", "成本连接版本不一致")

            def fetch() -> ExplainSummary:
                with conn.exec_driver_sql(sql, execution_options={"no_parameters": True}) as result:
                    return parse_explain(str(result.scalar_one()))

            return pools.run(
                conn, req.principal.tenant_id, req.timeout(self.settings.explain_timeout_s), fetch
            )

    def close(self) -> None:
        with self._lock:
            for pool in self._pools.values():
                pool.close()
            self._pools.clear()
