"""Project the synthetic DDL into a small offline snapshot for validation tests."""

import re
from pathlib import Path
from uuid import uuid4

import pytest

from tests.metadata_factories import make_column, make_snapshot_data, make_table
from text2sql.graph.loader import build_join_graph, load_join_definitions
from text2sql.graph.models import JoinGraph
from text2sql.metadata.snapshot import (
    ColumnInfo,
    ForeignKeyInfo,
    IndexInfo,
    SchemaSnapshot,
    TableInfo,
)
from text2sql.semantic.loader import load_definitions
from text2sql.semantic.models import SemanticDefinitions

ROOT = Path(__file__).resolve().parents[3]
DEMO = ROOT / "semantic_definitions/ticket_demo"


@pytest.fixture(scope="module")
def snapshot() -> SchemaSnapshot:
    ddl = (ROOT / "deployment/mysql/ticket_demo/schema.sql").read_text()
    tables = []
    for name, body in re.findall(r"CREATE TABLE (\w+) \((.*?)\) ENGINE", ddl, re.S):
        columns = tuple(
            ColumnInfo(
                **make_column(col, i, data_type=dtype.lower()).model_dump(), object_uuid=uuid4()
            )
            for i, (col, dtype) in enumerate(re.findall(r"`(\w+)` (\w+)", body), 1)
        )
        indexes = []
        for key, cols in re.findall(r"(PRIMARY KEY|UNIQUE KEY \w+) \(([^)]+)\)", body):
            parts = tuple(cols.split(", "))
            indexes.append(
                IndexInfo(
                    name=key,
                    columns=parts,
                    is_primary=key == "PRIMARY KEY",
                    is_unique=True,
                    sub_parts=(None,) * len(parts),
                    index_type="BTREE",
                )
            )
        fks = tuple(
            ForeignKeyInfo(
                name=fk,
                columns=(col,),
                ref_table=dest,
                ref_columns=(ref,),
                on_update="RESTRICT",
                on_delete="RESTRICT",
            )
            for fk, col, dest, ref in re.findall(
                r"CONSTRAINT (\w+) FOREIGN KEY \((\w+)\) REFERENCES (\w+)\((\w+)\)", body
            )
        )
        table = make_table(name, columns, indexes=tuple(indexes), foreign_keys=fks)
        tables.append(
            TableInfo(**table.model_dump(exclude={"columns"}), columns=columns, object_uuid=uuid4())
        )
    base = make_snapshot_data((), datasource_id="ticket_demo")
    return SchemaSnapshot(
        **base.model_dump(exclude={"tables", "database_name"}),
        database_name="t2s_business",
        tables=tuple(tables),
        snapshot_id=1,
        content_hash="a" * 64,
    )


@pytest.fixture(scope="module")
def graph(snapshot: SchemaSnapshot) -> JoinGraph:
    return build_join_graph(load_join_definitions(DEMO / "joins.yaml"), snapshot)


@pytest.fixture
def defs() -> SemanticDefinitions:
    return load_definitions(DEMO)
