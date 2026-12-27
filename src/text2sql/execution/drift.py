"""Translate a sanitized server error into release-scoped metadata marks."""

import re

from sqlalchemy.orm import Session

from text2sql.execution.errors import GatewayError
from text2sql.metadata.snapshot import ObjectType
from text2sql.metadata.stale import mark_stale
from text2sql.release.bundle import ReleaseBundle


def record_drift(
    session: Session, bundle: ReleaseBundle, tables: frozenset[str], error: GatewayError
) -> None:
    """Never persist driver text or guess a column from an ambiguous bare name."""
    if error.category not in {"DB_UNKNOWN_COLUMN", "DB_UNKNOWN_TABLE"}:
        return
    # Distractor snapshots are evaluation overlays with no live schema.
    if any(
        re.search(r"__d[0-9]+$", source)
        for source in (bundle.datasource_id, bundle.snapshot.datasource_id)
    ):
        return
    fields = error.safe_detail.split()
    identifier = fields[2] if len(fields) == 3 else ""
    kind: ObjectType = "TABLE"
    keys = sorted(name for name in tables if bundle.snapshot.table(name))
    if error.category == "DB_UNKNOWN_TABLE" and identifier in keys:
        keys = [identifier]
    elif error.category == "DB_UNKNOWN_COLUMN" and identifier:
        matches = [
            f"{name}.{column.name}"
            for name in keys
            if (column := bundle.snapshot.column(name, identifier))
        ]
        if len(matches) == 1:
            kind = "COLUMN"
            keys = matches
    for key in keys:
        mark_stale(
            session,
            datasource_id=bundle.datasource_id,
            object_type=kind,
            object_key=key,
            reason_code=error.category,
            detail=f"release={bundle.release_id} {error.category}",
            source="EXECUTION_DRIFT",
            created_by="gateway",
        )
