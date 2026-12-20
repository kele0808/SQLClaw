from collections import Counter

import pytest

from tests.metadata_factories import make_column, make_table
from text2sql.evaluation.distractors import generate_tables
from text2sql.metadata.structure import table_families


@pytest.mark.parametrize("count", [100, 500])
def test_scale_fixture(count: int) -> None:
    original = make_table(
        "t_work_order",
        tuple(
            make_column(n, i, data_type="datetime" if n == "create_time" else "int")
            for i, n in enumerate(
                ("id", "tenant_id", "status", "priority", "create_time", "channel"), 1
            )
        ),
    )
    generated = generate_tables([original], count, seed=7)
    assert generated == generate_tables([original], count, seed=7)
    assert generated != generate_tables([original], count, seed=8)
    assert len({original.name, *(item.table.name for item in generated)}) == count + 1
    assert Counter(item.kind for item in generated) == {
        "family": count // 5,
        "near": count * 2 // 5,
        "other": count * 2 // 5,
    }
    for item in generated:
        assert "tenant_id" in {c.name for c in item.table.columns}
        assert item.table.comment
        if item.kind == "family":
            assert item.table.columns == original.columns
    families = table_families([original, *(item.table for item in generated)])
    assert len(next(f for f in families if f.stem == original.name).members) == 1 + count // 5
