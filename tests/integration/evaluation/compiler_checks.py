"""Independent result checks for advanced compiler operators."""

from contextlib import ExitStack
from dataclasses import replace
from datetime import date

from text2sql.evaluation.dataset import Target
from text2sql.evaluation.executor import FixtureExecutor
from text2sql.metadata.stale import StaleSet
from text2sql.planner.context import CompileContext, Compiled
from text2sql.planner.query_ir import QueryIR
from text2sql.release.bundle import ReleaseBundle
from text2sql.sql.generator.compiler import compile_ir


def verify_windows_and_nested(bundle: ReleaseBundle, target: Target) -> None:
    ctx = CompileContext(bundle, StaleSet(frozenset()), date(2026, 6, 30), 1000)
    model = {
        "metrics": ["work_order_count"],
        "dimensions": ["channel", "priority"],
        "time_range": {"type": "ALL"},
    }
    windows = [
        {
            "name": "place",
            "func": "RANK",
            "order_by": [{"by": "work_order_count"}],
            "partition_by": ["channel"],
        },
        {
            "name": "dense_place",
            "func": "DENSE_RANK",
            "order_by": [{"by": "work_order_count"}],
            "partition_by": ["channel"],
        },
        {
            "name": "running",
            "func": "CUMULATIVE_SUM",
            "by": "work_order_count",
            "order_by": [{"by": "priority", "order": "ASC"}],
            "partition_by": ["channel"],
        },
    ]
    query = compile_ir(QueryIR.model_validate(model | {"window": windows}), ctx)
    assert isinstance(query, Compiled)
    top = compile_ir(
        QueryIR.model_validate(
            model
            | {
                "top_n": {
                    "n": 1,
                    "by": "work_order_count",
                    "scope": "PER_GROUP",
                    "partition_by": ["channel"],
                }
            }
        ),
        ctx,
    )
    assert isinstance(top, Compiled)
    source = {
        "ir": model | {"dimensions": ["channel"], "top_n": {"n": 1, "by": "work_order_count"}},
        "link_dimension": "channel",
    }
    nested = compile_ir(QueryIR.model_validate(model | {"source": source}), ctx)
    assert isinstance(nested, Compiled)
    with ExitStack() as stack:
        executor = FixtureExecutor(stack, target)
        counts = executor.execute(
            1001,
            "SELECT channel, priority, COUNT(*) FROM t_work_order WHERE is_deleted = 0 "
            "GROUP BY channel, priority",
        ).rows
        expected = []
        for channel, priority, count in counts:
            peers = [(p, n) for c, p, n in counts if c == channel]
            expected.append(
                (
                    channel,
                    priority,
                    count,
                    1 + sum(n > count for _, n in peers),
                    1 + len({n for _, n in peers if n > count}),
                    sum(n for p, n in peers if p <= priority),
                )
            )
        assert set(executor.execute(1001, query.query.sql).rows) == set(expected)
        assert set(executor.execute(1001, top.query.sql).rows) == {
            row[:3] for row in expected if row[3] == 1
        }
        totals = {
            channel: sum(count for c, _, count in counts if c == channel)
            for channel, _, _ in counts
        }
        leading = {channel for channel, total in totals.items() if total == max(totals.values())}
        assert set(executor.execute(1001, nested.query.sql).rows) == {
            row for row in counts if row[0] in leading
        }
    # Compiling the same IR for the other dialect must preserve projection metadata.
    other = (5, 7, 44) if target == "mysql80" else (8, 0, 46)
    equivalent = compile_ir(query.ir, replace(ctx, bundle=replace(bundle, db_version=other)))
    assert isinstance(equivalent, Compiled)
    assert equivalent.query.output_columns == query.query.output_columns
