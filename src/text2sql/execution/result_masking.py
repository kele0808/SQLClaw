"""Apply semantic masking rules to validated output positions before release."""

from collections.abc import Mapping, Sequence
from typing import Any


def _masked(value: Any, rule: str) -> str | None:
    if value is None:
        return None
    text = str(value)
    if rule == "PHONE":
        if len(text) < 7:
            return "*" * len(text)
        return text[:3] + "*" * (len(text) - 7) + text[-4:]
    if rule == "EMAIL":
        local, separator, domain = text.partition("@")
        if local and separator and domain and "@" not in domain:
            return local[0] + "***@" + domain
    return "******"


def mask_rows(
    rows: Sequence[Sequence[Any]],
    pii_projections: Mapping[int, tuple[str, str]],
) -> tuple[tuple[Any, ...], ...]:
    """Copy results and mask every protected cell. Invalid metadata fails closed."""
    for position, (_, rule) in pii_projections.items():
        if type(position) is not int or position < 0 or rule not in {"PHONE", "EMAIL", "FULL"}:
            raise ValueError("invalid masking metadata")
    output = []
    for row in rows:
        if any(position >= len(row) for position in pii_projections):
            raise ValueError("masking projection exceeds result width")
        values = list(row)
        for position, (_, rule) in pii_projections.items():
            values[position] = _masked(values[position], rule)
        output.append(tuple(values))
    return tuple(output)
