"""Real queue claims, PostgreSQL evidence and disposable MySQL schemas for Spec 10."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

import pytest
from sqlalchemy import Engine, func, select, update

from tests.integration.metadata.conftest import MysqlFixture
from text2sql.db.models import Job
from text2sql.db.system import session_scope
from text2sql.jobs import worker
from text2sql.metadata.catalog.models import MetadataSnapshot, MetadataStaleMark
from text2sql.metadata.cli import main
from text2sql.metadata.collector.mysql import collect_snapshot
from text2sql.metadata.evolution.models import MetadataChangeEvent, MetadataReconciliation
from text2sql.metadata.evolution.reconciliation import submit
from text2sql.metadata.jobs import run_sync
from text2sql.metadata.release import activate_release
from text2sql.release.builder import build_candidate_release

pytestmark = pytest.mark.integration


@pytest.fixture(autouse=True)
def keep_pytest_logging(monkeypatch: pytest.MonkeyPatch) -> None:
    # Calling the CLI in-process must not replace pytest's log capture stream.
    monkeypatch.setattr("text2sql.metadata.cli.configure_logging", lambda level: None)


def test_daily_slot_and_manual_keys(metadata_db: Engine) -> None:
    barrier = Barrier(2, timeout=10)

    def schedule() -> int:
        with session_scope() as session:
            barrier.wait()
            return submit(session)

    with ThreadPoolExecutor(max_workers=2) as pool:
        tasks = [pool.submit(schedule) for _ in range(2)]
        first, second = (task.result(timeout=20) for task in tasks)
    assert first == second
    with session_scope() as session:
        manual = submit(session, request_id="audit-42")
        assert manual != first and submit(session, request_id="audit-42") == manual
        assert session.scalar(select(func.count()).select_from(Job)) == 2
        assert session.scalar(select(func.count()).select_from(MetadataReconciliation)) == 2
        check = session.get(MetadataReconciliation, manual)
        job = session.get(Job, manual)
        assert check and job and check.trace_id == job.trace_id


def test_recheck_unchanged_and_recover_ack(
    mysql_fixture: MysqlFixture, ticket_schema: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from text2sql.metadata import jobs

    source = mysql_fixture.datasource_id
    with session_scope() as session:
        rid = build_candidate_release(
            session, datasource_id=source, semantic_dir=ticket_schema, created_by="ops"
        )
        activate_release(session, rid, actor="ops", reason="fixture")
    mysql_fixture.execute("ALTER TABLE t_work_order DROP COLUMN handler_id")
    saved = run_sync("manual")
    assert main(["reconcile", "--daily"]) == 0
    worker.load_handler_modules()
    with session_scope() as session:
        key = submit(session)
    assert worker.run_once(lease_s=60)
    with session_scope() as session:
        check = session.get(MetadataReconciliation, key)
        assert check and check.outcome == "CHECKED" and check.release_id == rid
        assert check.to_snapshot_id == saved.snapshot_id and check.change_count == 1
        assert check.from_snapshot_id != saved.snapshot_id and check.example_count
        assert check.stale_count and check.mapping_ids == [] and check.trace_id
        finished = check.finished_at
        event = session.scalars(select(MetadataChangeEvent)).one()
        assert event.kind == "COLUMN_REMOVED"
        assert session.scalar(select(MetadataStaleMark).filter_by(object_key="work_order_handler"))
        assert session.scalar(select(func.count()).select_from(Job)) == 1
        session.execute(update(Job).where(Job.id == key).values(status="queued"))
    with monkeypatch.context() as replay:
        replay.setattr(jobs, "collect_snapshot", lambda *_: pytest.fail("duplicate collection"))
        assert worker.run_once(lease_s=60)
    with session_scope() as session:
        original = session.get(MetadataReconciliation, key)
        assert original and original.finished_at == finished
        job = session.get(Job, key)
        assert job and job.status == "succeeded" and job.attempts == 2
        repeat = submit(session, request_id="owner-review")
    assert worker.run_once(lease_s=60)
    with session_scope() as session:
        again = session.get(MetadataReconciliation, repeat)
        assert again and again.change_count == 1
        assert session.scalars(select(MetadataChangeEvent.id)).one() == event.id
        assert all(
            m.detail.count(f"#{event.id} ") == 1 for m in session.scalars(select(MetadataStaleMark))
        )


def test_lost_claim_rolls_back_collection(
    metadata_db: Engine, mysql_fixture: MysqlFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    from text2sql.metadata import jobs

    worker.load_handler_modules()
    with session_scope() as session:
        key = submit(session)

    def steal_attempt(engine: Engine, source: str) -> object:
        data = collect_snapshot(engine, source)
        with session_scope() as claimant:
            claimant.execute(update(Job).where(Job.id == key).values(attempts=2))
        return data

    monkeypatch.setattr(jobs, "collect_snapshot", steal_attempt)
    assert worker.run_once(lease_s=60)
    with session_scope() as session:
        check = session.get(MetadataReconciliation, key)
        assert check and check.finished_at is None
        assert not session.scalar(select(MetadataSnapshot))
        assert session.scalar(select(func.count()).select_from(Job)) == 1


def test_bootstrap_and_activation_during_collection(
    metadata_db: Engine,
    mysql_fixture: MysqlFixture,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from text2sql.metadata import jobs
    from text2sql.metadata.release import create_release

    worker.load_handler_modules()
    with session_scope() as session:
        key = submit(session)
    assert worker.run_once(lease_s=60)
    with session_scope() as session:
        check = session.get(MetadataReconciliation, key)
        assert check and check.outcome == "NO_ACTIVE_RELEASE"
        assert check.to_snapshot_id and check.change_count is None and check.finished_at
        baseline = check.to_snapshot_id
        followup = session.scalars(select(Job).filter_by(kind="metadata.value_index")).one()
        assert followup.payload["datasource_id"] == mysql_fixture.datasource_id
        # Simulate completion of the follow-up without processing business values.
        session.execute(update(Job).where(Job.id == followup.id).values(status="succeeded"))
        next_id = submit(session, request_id="after-activation")

    def activate_during_read(engine: Engine, source: str) -> object:
        data = collect_snapshot(engine, source)
        with session_scope() as writer:
            rid = create_release(
                writer, datasource_id=source, snapshot_id=baseline, created_by="ops"
            )
            activate_release(writer, rid, actor="ops", reason="activate during collection")
        return data

    monkeypatch.setattr(jobs, "collect_snapshot", activate_during_read)
    assert worker.run_once(lease_s=60)
    with session_scope() as session:
        result = session.get(MetadataReconciliation, next_id)
        assert result and result.outcome == "CHECKED" and result.release_id
        assert result.change_count == result.example_count == result.stale_count == 0
        assert result.from_snapshot_id == result.to_snapshot_id == baseline
        assert session.scalar(select(func.count()).select_from(Job)) == 3
    assert main(["reconcile", "--show", str(next_id)]) == 0
    assert "outcome=CHECKED" in capsys.readouterr().out


def test_rename_evidence_is_pinned_per_check(
    mysql_fixture: MysqlFixture, ticket_schema: Path
) -> None:
    from text2sql.metadata.evolution.diff import RenameMapping
    from text2sql.metadata.evolution.models import MetadataRenameMapping
    from text2sql.metadata.evolution.store import confirm_rename

    worker.load_handler_modules()
    source = mysql_fixture.datasource_id
    with session_scope() as session:
        rid = build_candidate_release(
            session, datasource_id=source, semantic_dir=ticket_schema, created_by="ops"
        )
        activate_release(session, rid, actor="ops", reason="fixture")
    mysql_fixture.execute(
        "ALTER TABLE t_work_order CHANGE handler_id owner_id INT NULL COMMENT '处理人编号'"
    )
    run_sync("manual")
    with session_scope() as session:
        before = submit(session)
    assert worker.run_once(lease_s=60)
    with session_scope() as session:
        confirm_rename(
            session,
            source,
            RenameMapping("COLUMN", "t_work_order.handler_id", "t_work_order.owner_id"),
            "ops",
        )
        after = submit(session, request_id="after-rename")
    assert worker.run_once(lease_s=60)
    with session_scope() as session:
        original = session.get(MetadataReconciliation, before)
        amended = session.get(MetadataReconciliation, after)
        mapping_id = session.scalars(select(MetadataRenameMapping.id)).one()
        assert original and original.mapping_ids == []
        assert amended and amended.mapping_ids == [mapping_id]
        assert original.change_count == 2 and amended.change_count == 1


def test_reject_invalid_requests_before_collection(
    metadata_db: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    from text2sql.core.config import get_settings
    from text2sql.jobs.queue import enqueue
    from text2sql.metadata import jobs
    from text2sql.metadata.evolution.reconciliation import KIND

    worker.load_handler_modules()
    source = get_settings().datasource_id
    monkeypatch.setattr(
        jobs, "collect_snapshot", lambda *_: pytest.fail("invalid request read MySQL")
    )
    assert main(["reconcile", "--request-id", "bad key"]) == 1
    with session_scope() as session:
        ids = [
            enqueue(session, KIND, payload)
            for payload in (
                {"datasource_id": "wrong-source"},
                {"datasource_id": source, "sql": "untrusted"},
                {"datasource_id": source},
            )
        ]
    for _ in ids:
        assert worker.run_once(lease_s=60)
    with session_scope() as session:
        for key in ids:
            job = session.get(Job, key)
            assert job and job.status == "failed" and job.attempts == 1
        assert not session.scalar(select(MetadataReconciliation))


def test_overlapping_daily_checks_share_evidence(
    mysql_fixture: MysqlFixture, ticket_schema: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from text2sql.metadata import jobs

    worker.load_handler_modules()
    source = mysql_fixture.datasource_id
    with session_scope() as session:
        rid = build_candidate_release(
            session, datasource_id=source, semantic_dir=ticket_schema, created_by="ops"
        )
        activate_release(session, rid, actor="ops", reason="fixture")
        old = submit(session)
        # An unclaimed request from a prior day can coexist with today's slot.
        session.execute(
            update(MetadataReconciliation)
            .where(MetadataReconciliation.job_id == old)
            .values(request_key="2000-01-01")
        )
        today = submit(session)
        assert today != old
    mysql_fixture.execute("ALTER TABLE t_work_order DROP COLUMN handler_id")
    run_sync("manual")
    barrier = Barrier(2, timeout=20)

    def read_together(engine: Engine, ds: str) -> object:
        data = collect_snapshot(engine, ds)
        barrier.wait()
        return data

    monkeypatch.setattr(jobs, "collect_snapshot", read_together)
    with ThreadPoolExecutor(max_workers=2) as pool:
        tasks = [pool.submit(worker.run_once, lease_s=60) for _ in range(2)]
        assert all(task.result(timeout=40) for task in tasks)
    with session_scope() as session:
        results = session.scalars(select(MetadataReconciliation)).all()
        assert len(results) == 2 and all(r.outcome == "CHECKED" for r in results)
        event = session.scalars(select(MetadataChangeEvent)).one()
        marks = session.scalars(select(MetadataStaleMark)).all()
        assert marks and all(m.detail.count(f"#{event.id} ") == 1 for m in marks)
