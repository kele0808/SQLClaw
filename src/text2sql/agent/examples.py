"""Export an operator-reviewed candidate, never a verified retrieval example."""

import re
from pathlib import Path
from typing import Any

import yaml

from text2sql.agent.records import QueryExecution
from text2sql.planner.query_ir import QueryIR
from text2sql.release.bundle import ReleaseBundle
from text2sql.semantic.models import ExampleDef


def _draft_ir(ir: QueryIR, bundle: ReleaseBundle) -> dict[str, Any]:
    # Resolve entity definitions against the original release. A newer model
    # might have renamed a dimension or removed its lookup designation.
    entities = {
        d.name: d.source
        for d in bundle.semantic.dimensions(include_deprecated=True)
        if d.entity_lookup
    }
    columns = {
        f"{s.table}.{field}"
        for s in entities.values()
        for field in (s.column, s.key_column)
        if field
    }
    current = ir
    data = ir.model_dump(mode="json", exclude_none=True)
    block = data
    while True:
        if current.plan_mode != "IR":
            raise ValueError("unsupported example mode")
        for key in ("assumptions", "clarification", "fallback"):
            block.pop(key, None)
        for condition in block["filters"]:
            if condition.get("dimension") in entities or condition.get("column") in columns:
                condition["values"] = []
            condition["labels"] = []
        if current.source is None:
            return data
        current = current.source.ir
        block = block["source"]["ir"]


def export_example(query: QueryExecution, bundle: ReleaseBundle, root: Path, owner: str) -> Path:
    """Write one new local draft. The operator must review question literals before sharing."""
    if (
        query.status != "completed"
        or query.plan_mode != "IR"
        or not query.auto_execute
        or query.release_id != bundle.release_id
        or query.datasource_id != bundle.datasource_id
        or not query.ir
        or not owner.strip()
        or not re.fullmatch(r"q_[0-9a-f]{32}", query.query_id)
    ):
        raise ValueError("ineligible example")
    draft = ExampleDef(
        id=f"ex_{query.query_id}",
        question=query.question,
        owner=owner.strip(),
        status="DRAFT",
        source_query_id=query.query_id,
        ir=_draft_ir(QueryIR.model_validate(query.ir), bundle),
    )
    content = yaml.safe_dump(
        {"example": draft.model_dump(mode="json", exclude_none=True)},
        allow_unicode=True,
        sort_keys=False,
    )
    path = root / "examples" / f"{draft.id}.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    # A second export must not replace a draft someone has already edited.
    with path.open("x", encoding="utf-8") as stream:
        stream.write(content)
    return path
