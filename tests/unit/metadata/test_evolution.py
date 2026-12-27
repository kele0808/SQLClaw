import pytest

from tests.demo_bundle import bundle as bundle
from tests.unit.semantic.conftest import defs as defs
from tests.unit.semantic.conftest import graph as graph
from tests.unit.semantic.conftest import snapshot as snapshot
from text2sql.jobs import worker
from text2sql.jobs.queue import NonRetryableJobError
from text2sql.metadata.cli import build_parser
from text2sql.metadata.snapshot import SchemaSnapshot
from text2sql.release.bundle import ReleaseBundle


def test_worker_and_cli_entry_points() -> None:
    worker.load_handler_modules()
    assert "metadata.sync_and_diff" in worker.registered_kinds()
    with pytest.raises(NonRetryableJobError):
        worker._HANDLERS["metadata.sync_and_diff"]({"datasource_id": "wrong"})
    for command in ("diff", "sync-and-diff"):
        assert build_parser().parse_args([command]).command == command


def test_rename_requires_confirmation_and_keeps_other_changes(snapshot: SchemaSnapshot) -> None:
    from text2sql.metadata.evolution.diff import RenameMapping, diff_snapshots

    t = snapshot.table("t_work_order")
    assert t
    old = snapshot.model_copy(update={"tables": (t,)})
    cols = tuple(
        c.model_copy(
            update={
                "name": "assignee_id",
                "is_nullable": True,
                "default_value": "1",
                "comment": "test",
                "comment_flags": ("INSTRUCTION_OVERRIDE",),
            }
        )
        if c.name == "handler_id"
        else c
        for c in t.columns
    )
    new = old.model_copy(update={"tables": (t.model_copy(update={"columns": cols}),)})
    assert {c.kind for c in diff_snapshots(old, new)} == {"COLUMN_REMOVED", "COLUMN_ADDED"}
    changes = diff_snapshots(
        old, new, [RenameMapping("COLUMN", "t_work_order.handler_id", "t_work_order.assignee_id")]
    )
    assert {c.kind for c in changes} == {
        "COLUMN_RENAMED",
        "COLUMN_NULLABILITY_CHANGED",
        "COLUMN_DEFAULT_CHANGED",
        "COMMENT_CHANGED",
    }
    assert any(c.after and c.after.get("review_required") for c in changes)


def test_removed_column_and_unique_key_propagate(bundle: ReleaseBundle) -> None:
    from text2sql.metadata.evolution.diff import diff_snapshots
    from text2sql.metadata.evolution.impact import analyze_impact

    old = bundle.snapshot
    tables = []
    for t in old.tables:
        if t.name == "t_work_order":
            t = t.model_copy(
                update={"columns": tuple(c for c in t.columns if c.name != "handler_id")}
            )
        if t.name == "t_sla_policy":
            t = t.model_copy(update={"indexes": tuple(i for i in t.indexes if i.is_primary)})
        tables.append(t)
    report = analyze_impact(
        diff_snapshots(old, old.model_copy(update={"tables": tuple(tables)})), bundle
    )
    reasons = {i.object_key: i.reason_code for i in report.items}
    assert reasons["work_order_sla_policy"] == "UNIQUENESS_LOST"
    assert reasons["work_order_handler"] == "COLUMN_REMOVED"
    assert reasons["department"] == reasons["employee"] == "DEPENDS_ON_STALE"
    assert ("ex_process_department", "department") in report.affected_examples


@pytest.mark.parametrize(("dtype", "breaking"), [("bigint", False), ("varchar", True)])
def test_type_family_controls_breakage(bundle: ReleaseBundle, dtype: str, breaking: bool) -> None:
    from text2sql.metadata.evolution.diff import diff_snapshots
    from text2sql.metadata.evolution.impact import analyze_impact

    t = bundle.snapshot.table("t_customer")
    assert t
    old = bundle.snapshot.model_copy(update={"tables": (t,)})
    cols = tuple(
        c.model_copy(update={"data_type": dtype, "column_type": dtype})
        if c.name == "industry_id"
        else c
        for c in t.columns
    )
    new = old.model_copy(update={"tables": (t.model_copy(update={"columns": cols}),)})
    changes = diff_snapshots(old, new)
    assert [c.kind for c in changes] == ["COLUMN_TYPE_CHANGED"]
    assert bool(analyze_impact(changes, bundle).items) == breaking


@pytest.mark.parametrize("level", ["TABLE", "COLUMN"])
def test_same_name_different_identity_is_a_replacement(
    snapshot: SchemaSnapshot, level: str
) -> None:
    from uuid import uuid4

    from text2sql.metadata.evolution.diff import diff_snapshots

    table = snapshot.tables[0]
    if level == "TABLE":
        changed = table.model_copy(update={"object_uuid": uuid4()})
    else:
        column = table.columns[0].model_copy(update={"object_uuid": uuid4()})
        changed = table.model_copy(update={"columns": (column, *table.columns[1:])})
    new = snapshot.model_copy(update={"tables": (changed, *snapshot.tables[1:])})
    events = diff_snapshots(snapshot, new)
    assert [e.kind for e in events] == [level + "_REMOVED", level + "_ADDED"]


def test_equivalent_unique_proof_survives_index_drop(bundle: ReleaseBundle) -> None:
    from text2sql.metadata.evolution.diff import diff_snapshots
    from text2sql.metadata.evolution.impact import impact_by_event

    old = bundle.snapshot
    table = old.table("t_sla_policy")
    assert table
    unique = next(i for i in table.indexes if i.is_unique and not i.is_primary)
    duplicate = unique.model_copy(update={"name": "uk_second"})
    expanded = table.model_copy(update={"indexes": (*table.indexes, duplicate)})
    before = old.model_copy(
        update={"tables": tuple(expanded if t == table else t for t in old.tables)}
    )
    reports = impact_by_event(diff_snapshots(before, old), before, bundle)
    assert len(reports) == 1 and not reports[0].items
