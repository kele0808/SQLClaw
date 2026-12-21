"""Immutable authenticated identity used by the gateway and API policies."""

from dataclasses import dataclass
from typing import Literal

Role = Literal["analyst", "pii_viewer", "admin"]


@dataclass(frozen=True)
class Principal:
    principal_id: int
    user_id: str
    tenant_id: int
    role: Role
