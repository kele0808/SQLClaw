import pytest

from text2sql.execution.result_masking import mask_rows


@pytest.mark.parametrize(
    ("rule", "value", "expected"),
    [
        ("PHONE", "13800001234", "138****1234"),
        ("PHONE", "123456", "******"),
        ("EMAIL", "alice@example.com", "a***@example.com"),
        ("EMAIL", "malformed", "******"),
        ("FULL", "private", "******"),
        ("FULL", None, None),
    ],
)
def test_masking_rules(rule: str, value: str | None, expected: str | None) -> None:
    source = [(1, value, "public")]
    assert mask_rows(source, {1: ("employee.phone", rule)}) == ((1, expected, "public"),)
    assert source == [(1, value, "public")]


def test_invalid_projection_never_returns_unmasked_rows() -> None:
    with pytest.raises(ValueError):
        mask_rows([("private",)], {2: ("employee.phone", "PHONE")})
    with pytest.raises(ValueError):
        mask_rows([("private",)], {0: ("employee.phone", "unknown")})
