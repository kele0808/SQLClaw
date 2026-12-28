from functools import lru_cache
from pathlib import Path
from typing import Literal, Self

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Process-wide settings from T2S_* environment variables and `.env`."""

    model_config = SettingsConfigDict(
        env_prefix="T2S_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    env: Literal["dev", "test", "prod"] = "dev"
    ui_enabled: bool = True
    llm_provider: Literal["fake", "openai_compatible"] = "fake"
    llm_base_url: str | None = None
    llm_model: str | None = Field(default=None, max_length=142)
    llm_api_key: SecretStr | None = None
    llm_timeout_s: int = Field(default=60, gt=0)
    llm_max_output_tokens: int = Field(default=2048, gt=0)
    llm_max_tokens_per_query: int = Field(default=60000, gt=0)
    max_repair_attempts: int = Field(default=1, ge=0)
    agent_deadline_s: int = Field(default=90, gt=0)
    llm_explain_results: bool = False
    understanding_samples: int = Field(default=1, ge=1, le=5)
    understanding_samples_on_signal: int = Field(default=3, ge=1, le=5)
    understanding_temperature: float = Field(default=0.7, ge=0, le=1.5)
    retrieval_example_k: int = Field(default=3, ge=0, le=5)
    log_level: str = "INFO"
    system_db_url: SecretStr
    business_db_url: SecretStr
    seed_mysql57_admin_url: SecretStr | None = None
    seed_mysql80_admin_url: SecretStr | None = None
    explain_db_url: SecretStr | None = None
    tenant_db_urls: dict[str, SecretStr] = Field(default_factory=dict)
    query_timeout_s: int = Field(default=10, gt=0)
    explain_timeout_s: int = Field(default=3, gt=0)
    datasource_max_concurrency: int = Field(default=4, gt=0)
    eval_tenant_db_urls: dict[str, SecretStr] = Field(default_factory=dict)
    # Connect/read timeout of the t2s_ro connection only (metadata collection,
    # /readyz). Gateway query and EXPLAIN timeouts are separate (Spec 07).
    business_db_timeout_s: int = 5
    business_timezone: str = "Asia/Shanghai"
    max_rows: int = Field(default=1000, gt=0)
    max_sql_length: int = Field(default=20000, gt=0)
    max_join_tables: int = Field(default=10, gt=0)
    max_subquery_depth: int = Field(default=5, ge=0)
    cost_full_scan_rows: int = Field(default=1_000_000, gt=0)
    cost_max_rows_product: int = Field(default=100_000_000, gt=0)
    job_poll_interval_s: float = 1.0
    job_lease_s: int = Field(default=300, gt=0)
    job_heartbeat_s: int = Field(default=60, gt=0)
    # One process serves one business data source (Spec 02 4.1).
    datasource_id: str = Field(default="local", pattern=r"^[a-z0-9_]{1,64}$")
    semantic_dir: Path = Path("semantic_definitions/ticket_demo")
    # Value index (Spec 02 M10): distinct values of low-cardinality text columns.
    value_index_max_distinct: int = Field(default=5000, ge=1)
    value_index_max_rows: int = Field(default=2_000_000, ge=1)
    value_index_max_value_length: int = Field(default=128, ge=1, le=512)
    # Must stay below business_db_timeout_s, the client read timeout.
    value_index_timeout_ms: int = Field(default=3000, ge=100)
    # Tables without this column are skipped so values never cross tenants.
    # Empty string disables the check (single-tenant databases).
    value_index_tenant_column: str = "tenant_id"

    @model_validator(mode="after")
    def validate_provider(self) -> Self:
        if self.llm_provider == "fake":
            if self.env == "prod":
                raise ValueError("fake LLM is prohibited in production")
        elif not (self.llm_base_url or "").strip() or not (self.llm_model or "").strip():
            raise ValueError("openai_compatible requires llm_base_url and llm_model")
        return self

    @model_validator(mode="after")
    def validate_timeouts(self) -> Self:
        if self.job_heartbeat_s * 2 >= self.job_lease_s:
            raise ValueError("job_heartbeat_s must be less than half of job_lease_s")
        # Let MySQL cancel a slow column before the client discards the connection.
        if self.value_index_timeout_ms >= 1000 * self.business_db_timeout_s:
            raise ValueError("value_index_timeout_ms must be shorter than business_db_timeout_s")
        return self


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg, unused-ignore]
