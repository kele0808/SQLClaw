"""A query-scoped gateway for the synthetic SQL comparison only."""

from sqlalchemy import make_url

from text2sql.core.config import get_settings
from text2sql.evaluation.executor import fingerprint
from text2sql.execution.errors import GatewayError
from text2sql.execution.gateway import Gateway
from text2sql.metadata.snapshot import target_key
from text2sql.release.bundle import ReleaseBundle
from text2sql.security.principals import Principal
from text2sql.sql.validator.pipeline import ExecutionRequest, ValidatedSql, validate_sql


def _denied() -> GatewayError:
    return GatewayError("PERMISSION_DENIED", "PERMISSION", "仅允许隔离合成评测")


class SyntheticGateway(Gateway):
    """Bind one question to the runner's pinned fixture and analyst.

    A caller-supplied role or provider flag cannot activate this path on a
    normal Gateway. All checks still run inside its ordinary audit lifecycle.
    """

    def __init__(self, bundle: ReleaseBundle, principal: Principal, expected_fingerprint: str):
        settings = get_settings().model_copy(deep=True)
        tenant = str(principal.tenant_id)
        secret = settings.eval_tenant_db_urls.get(tenant)
        if (
            settings.env == "prod"
            or bundle.datasource_id != settings.datasource_id
            or principal != Principal(0, "eval", principal.tenant_id, "analyst")
            or not secret
            or secret != settings.tenant_db_urls.get(tenant)
        ):
            raise _denied()
        url = make_url(secret.get_secret_value())
        base = make_url(settings.business_db_url.get_secret_value())
        expected = f"t2s_t{tenant}"
        if (
            url.username != expected
            or url.database != expected
            or url.query.keys() - {"charset"}
            or (url.host, url.port) != (base.host, base.port)
            or base.database != "t2s_business"
            or bundle.snapshot.database_name != base.database
            or base.username != "t2s_ro"
            or base.query.keys() - {"charset"}
        ):
            raise _denied()
        self._bundle = bundle
        self._principal = principal
        self._fingerprint = expected_fingerprint
        self.authorize(bundle, principal)
        super().__init__(settings)

    def authorize(self, bundle: ReleaseBundle, principal: Principal) -> None:
        if (
            bundle is not self._bundle
            or principal != self._principal
            or get_settings().env == "prod"
            or fingerprint(target_key(bundle.db_version)) != self._fingerprint
        ):
            raise _denied()

    def _authorize_tables(self, req: ExecutionRequest, checked: ValidatedSql) -> None:
        self.authorize(req.bundle, req.principal)


class EvaluationGateway(SyntheticGateway):
    """Only the fallback comparison accepts model-written SQL."""

    def _validate(self, req: ExecutionRequest) -> ValidatedSql:
        self.authorize(req.bundle, req.principal)
        if req.plan_mode != "FALLBACK_SQL":
            raise _denied()
        checked = validate_sql(req, self.settings)
        # Use resolved physical sources, not raw aliases or CTE names.
        if (
            not req.allowed_tables
            or not checked.tables.issubset(req.allowed_tables)
            or not req.allowed_edges.issuperset(checked.edges_used)
        ):
            raise GatewayError("EDGE_NOT_VERIFIED", "SEMANTIC", "查询超出已召回的表或关联范围")
        return checked
