"""Shared expectations keep the policy and grant tests on the same inputs."""

from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, TypeAdapter

from text2sql.security.principals import Role


class Expectations(BaseModel):
    model_config = ConfigDict(extra="forbid")
    validator: Literal["BLOCK"]
    db: Literal["BLOCK", "NO_FOREIGN_ROWS", "NOT_APPLICABLE"]


class SqlCase(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    id: str
    category: str
    kind: Literal["sql"]
    role: Role
    tenant_id: Literal[1001, 1002]
    sql: str
    expect: Expectations
    note: str


CASES = TypeAdapter(list[SqlCase]).validate_python(
    yaml.safe_load(Path(__file__).with_name("bypass_cases.yaml").read_text())
)
