"""Extract IR references without importing the query planner."""

from collections.abc import Iterator
from typing import Any

from text2sql.semantic.catalog import Key
from text2sql.semantic.models import DimensionDef, ExampleDef, SemanticIssue


def _references(
    ir: dict[str, Any], dimensions: dict[str, DimensionDef], issues: list[SemanticIssue], eid: str
) -> Iterator[Key]:
    for metric in ir.get("metrics", []):
        if isinstance(metric, str):
            yield "METRIC", metric
        else:
            for key in ("id", "numerator", "denominator"):
                yield "METRIC", metric[key]
    for dim in ir.get("dimensions", []):
        yield "DIMENSION", dim if isinstance(dim, str) else dim["id"]
    for condition in ir.get("filters", []):
        if condition.get("column"):
            yield "COLUMN", condition["column"]
        if name := condition.get("dimension"):
            yield "DIMENSION", name
            if name in dimensions and dimensions[name].entity_lookup and condition.get("values"):
                issues.append(SemanticIssue("EXAMPLE", eid, "EXAMPLE_ENTITY_VALUE", name))
    for item in [*ir.get("window", []), ir.get("top_n") or {}]:
        for name in item.get("partition_by", []):
            yield "DIMENSION", name
    if source := ir.get("source"):
        yield "DIMENSION", source["link_dimension"]
        yield from _references(source["ir"], dimensions, issues, eid)


def dependencies(
    example: ExampleDef,
    dimensions: dict[str, DimensionDef],
    known: dict[Key, set[Key]],
    columns: set[str],
    tenants: set[str],
    issues: list[SemanticIssue],
) -> set[Key]:
    result: set[Key] = set()
    try:
        for kind, name in _references(example.ir, dimensions, issues, example.id):
            if (kind, name) == ("DIMENSION", "time"):
                continue
            if kind == "COLUMN":
                if name in tenants:
                    issues.append(SemanticIssue("EXAMPLE", example.id, "EXAMPLE_TENANT_KEY", name))
                if name in columns:
                    result.update({("COLUMN", name), ("TABLE", name.split(".")[0])})
                    continue
            if (kind, name) not in known:
                issues.append(SemanticIssue("EXAMPLE", example.id, "EXAMPLE_REF", str(name)))
            else:
                result.add((kind, name))
                result.update(known[kind, name])
    except (KeyError, TypeError, AttributeError):
        issues.append(SemanticIssue("EXAMPLE", example.id, "EXAMPLE_REF", "invalid reference"))
    return result


def near_acceptance(question: str, acceptance: tuple[str, ...]) -> bool:
    def grams(text: str) -> set[str]:
        return {text[i : i + 2] for i in range(len(text) - 1)}

    source = grams(question)
    for text in acceptance:
        other = grams(text)
        if source and len(source & other) / len(source | other) >= 0.8:
            return True
    return False
