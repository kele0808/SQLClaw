"""MySQL version capabilities, independent of gateway authorization."""

from dataclasses import dataclass

from sqlglot import exp

from text2sql.metadata.snapshot import check_supported_version, target_key


@dataclass(frozen=True)
class Capabilities:
    cte: bool
    window_functions: bool
    max_execution_time: bool
    explain_analyze: bool


def capabilities_for(version: tuple[int, int, int]) -> Capabilities:
    check_supported_version(version)
    modern = target_key(version) == "mysql80"
    return Capabilities(modern, modern, True, modern and version >= (8, 0, 18))


def capability_violations(tree: exp.Expr, caps: Capabilities) -> list[str]:
    violations = []
    if not caps.cte and tree.find(exp.With):
        violations.append("CTE")
    if not caps.window_functions and tree.find(exp.Window):
        violations.append("WINDOW_FUNCTION")
    return violations
