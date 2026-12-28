import logging
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import pytest

from tests.metadata_factories import make_snapshot_data
from text2sql.jobs import worker
from text2sql.jobs.queue import NonRetryableJobError
from text2sql.metadata import jobs
from text2sql.metadata.catalog.repository import SaveResult
from text2sql.metadata.snapshot import SnapshotData


def test_handler_is_registered_by_worker_loader() -> None:
    worker.load_handler_modules()
    assert "metadata.sync" in worker.registered_kinds()
    assert worker._HANDLERS["metadata.sync"] is jobs.handle_sync
    assert worker._HANDLERS["metadata.value_index"] is jobs.handle_value_index


def test_mismatched_datasource_is_not_retried(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("T2S_DATASOURCE_ID", "local_mysql80")
    called: list[str] = []
    monkeypatch.setattr(jobs, "run_sync", lambda requested_by: called.append(requested_by))
    with pytest.raises(NonRetryableJobError, match="local_mysql57"):
        jobs.handle_sync({"datasource_id": "local_mysql57", "requested_by": "ops"})
    assert called == []


def test_matching_datasource_runs_sync(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("T2S_DATASOURCE_ID", "local_mysql80")
    called: list[str] = []
    monkeypatch.setattr(jobs, "run_sync", lambda requested_by: called.append(requested_by))
    jobs.handle_sync({"datasource_id": "local_mysql80", "requested_by": "ops"})
    assert called == ["ops"]


def test_run_sync_counts_and_logs(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    data = make_snapshot_data()
    flagged_column = (
        data.tables[1].columns[2].model_copy(update={"comment_flags": ("INSTRUCTION_OVERRIDE",)})
    )
    order = data.tables[1].model_copy(
        update={"columns": (*data.tables[1].columns[:2], flagged_column)}
    )
    data = data.model_copy(update={"tables": (data.tables[0], order)})
    saved: list[SnapshotData] = []

    @contextmanager
    def fake_scope() -> Iterator[object]:
        yield object()

    def fake_save(
        session: Any, snapshot: SnapshotData, *, expected_latest: int | None
    ) -> SaveResult:
        assert expected_latest == 6
        saved.append(snapshot)
        return SaveResult(snapshot_id=7, unchanged=False)

    monkeypatch.setattr(jobs, "get_business_engine", lambda: object())
    monkeypatch.setattr(jobs, "collect_snapshot", lambda engine, ds: data)
    monkeypatch.setattr(jobs, "session_scope", fake_scope)
    monkeypatch.setattr(jobs, "latest_snapshot_id", lambda session, ds: 6)
    monkeypatch.setattr(jobs, "save_snapshot", fake_save)
    with caplog.at_level(logging.INFO):
        result = jobs.run_sync("tester")
    assert result == jobs.SyncResult(
        snapshot_id=7, unchanged=False, table_count=2, column_count=5, flagged_comment_count=1
    )
    assert saved == [data]
    finished = [r for r in caplog.records if r.getMessage() == "metadata_sync_finished"]
    assert len(finished) == 1
    assert finished[0].snapshot_id == 7  # type: ignore[attr-defined]
    assert finished[0].unchanged is False  # type: ignore[attr-defined]
    assert finished[0].elapsed_ms >= 0  # type: ignore[attr-defined]


def test_value_index_job_checks_datasource_and_passes_lists(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("T2S_DATASOURCE_ID", "local_mysql80")
    calls: list[tuple[str, tuple[str, ...], tuple[str, ...]]] = []

    def fake_run(requested_by: str, *, include: Any, exclude: Any) -> None:
        calls.append((requested_by, tuple(include), tuple(exclude)))

    monkeypatch.setattr(jobs, "run_value_index", fake_run)
    with pytest.raises(NonRetryableJobError):
        jobs.handle_value_index({"datasource_id": "local_mysql57"})
    jobs.handle_value_index(
        {"datasource_id": "local_mysql80", "requested_by": "ops", "exclude": ["t.c"]}
    )
    assert calls == [("ops", (), ("t.c",))]


@pytest.mark.parametrize("bad", [{"include": "t.c"}, {"exclude": [3]}, {"requested_by": ""}])
def test_invalid_value_payload_is_not_retried(bad: dict[str, Any]) -> None:
    with pytest.raises(NonRetryableJobError):
        jobs.handle_value_index({"datasource_id": "local", "requested_by": "ops", **bad})


def test_value_job_does_not_copy_sql_parameters_into_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import traceback

    from sqlalchemy.exc import StatementError

    from text2sql.core.errors import AppError

    def fail_build(*args: object, **kwargs: object) -> None:
        raise StatementError("write failed", "INSERT", {"value": "private-fixture"}, Exception())

    monkeypatch.setattr(jobs, "run_value_index", fail_build)
    with pytest.raises(AppError) as exc:
        jobs.handle_value_index({"datasource_id": "local", "requested_by": "test"})
    assert "private-fixture" not in "".join(traceback.format_exception(exc.value))
    assert exc.value.code == "INTERNAL_ERROR"
