import threading

import pytest
from sqlalchemy import Engine, select, text
from sqlalchemy.exc import DBAPIError

from tests.metadata_factories import make_snapshot_data
from text2sql.core.config import get_settings
from text2sql.core.errors import AppError
from text2sql.db.system import session_scope
from text2sql.metadata.catalog.models import (
    MetadataRelease,
    MetadataReleaseEvent,
    MetadataReleasePointer,
)
from text2sql.metadata.catalog.repository import save_snapshot
from text2sql.metadata.release import (
    PointerAction,
    activate_release,
    create_release,
    get_active_release_id,
    get_release,
    move_pointer,
)

pytestmark = pytest.mark.integration


@pytest.fixture
def snapshot_id(metadata_db: Engine) -> int:
    with session_scope() as session:
        return save_snapshot(session, make_snapshot_data()).snapshot_id


def _create(snapshot_id: int, datasource_id: str = "ds_test") -> int:
    with session_scope() as session:
        return create_release(
            session, datasource_id=datasource_id, snapshot_id=snapshot_id, created_by="dev"
        )


def _events() -> list[MetadataReleaseEvent]:
    with session_scope() as session:
        return list(session.scalars(select(MetadataReleaseEvent).order_by(MetadataReleaseEvent.id)))


def test_create_release_copies_snapshot_version(snapshot_id: int) -> None:
    release_id = _create(snapshot_id)
    with session_scope() as session:
        release = get_release(session, release_id)
    assert release.snapshot_id == snapshot_id
    assert (release.db_dialect, release.db_version) == ("mysql", "8.0.46")
    assert (release.status, release.evaluation_status) == ("CANDIDATE", "NOT_RUN")
    assert release.join_graph_version_id is None


def test_create_release_rejects_foreign_snapshot(snapshot_id: int) -> None:
    with pytest.raises(AppError) as excinfo:
        _create(snapshot_id, datasource_id="other_ds")
    assert excinfo.value.code == "RELEASE_INVALID"


def test_activate_moves_pointer_and_logs_event(snapshot_id: int) -> None:
    release_id = _create(snapshot_id)
    with session_scope() as session:
        assert get_active_release_id(session, "ds_test") is None
        activate_release(session, release_id, actor="dev", reason="week 1")
    with session_scope() as session:
        assert get_active_release_id(session, "ds_test") == release_id
        assert get_release(session, release_id).status == "PUBLISHED"
    events = _events()
    assert [(e.action, e.from_release_id, e.to_release_id) for e in events] == [
        ("ACTIVATE", None, release_id)
    ]


def test_second_activation_records_previous(snapshot_id: int) -> None:
    first, second = _create(snapshot_id), _create(snapshot_id)
    for release_id in (first, second):
        with session_scope() as session:
            activate_release(session, release_id, actor="dev", reason="r")
    with session_scope() as session:
        pointer = session.get(MetadataReleasePointer, "ds_test")
        assert pointer is not None
        assert (pointer.release_id, pointer.previous_release_id) == (second, first)


def test_activate_is_refused_in_prod(snapshot_id: int, monkeypatch: pytest.MonkeyPatch) -> None:
    release_id = _create(snapshot_id)
    monkeypatch.setenv("T2S_ENV", "prod")
    monkeypatch.setenv("T2S_LLM_PROVIDER", "openai_compatible")
    monkeypatch.setenv("T2S_LLM_BASE_URL", "https://example.invalid")
    monkeypatch.setenv("T2S_LLM_MODEL", "fixture")
    get_settings.cache_clear()
    with pytest.raises(AppError) as excinfo, session_scope() as session:
        activate_release(session, release_id, actor="dev", reason="r")
    assert (excinfo.value.code, excinfo.value.status_code) == ("RELEASE_GATE_REQUIRED", 409)


def test_rejected_release_cannot_be_activated(snapshot_id: int, metadata_db: Engine) -> None:
    release_id = _create(snapshot_id)
    with metadata_db.begin() as conn:
        conn.execute(
            text("UPDATE metadata_release SET status = 'REJECTED' WHERE id = :id"),
            {"id": release_id},
        )
    with pytest.raises(AppError) as excinfo, session_scope() as session:
        activate_release(session, release_id, actor="dev", reason="r")
    assert excinfo.value.code == "RELEASE_INVALID"


def test_release_snapshot_id_cannot_change(snapshot_id: int, metadata_db: Engine) -> None:
    release_id = _create(snapshot_id)
    with (
        pytest.raises(DBAPIError, match="release components are immutable"),
        metadata_db.begin() as conn,
    ):
        conn.execute(
            text("UPDATE metadata_release SET snapshot_id = snapshot_id + 1 WHERE id = :id"),
            {"id": release_id},
        )


def test_missing_release(snapshot_id: int) -> None:
    with pytest.raises(AppError) as excinfo, session_scope() as session:
        get_release(session, 99999)
    assert excinfo.value.code == "RELEASE_NOT_FOUND"


def test_concurrent_moves_serialize(snapshot_id: int) -> None:
    first, second = _create(snapshot_id), _create(snapshot_id)
    barrier = threading.Barrier(2)
    errors: list[BaseException] = []

    def move(release_id: int) -> None:
        try:
            barrier.wait()
            with session_scope() as session:
                move_pointer(
                    session,
                    datasource_id="ds_test",
                    release_id=release_id,
                    action="ACTIVATE",
                    actor=f"t{release_id}",
                    reason="race",
                )
        except BaseException as exc:  # surfaced in the main thread
            errors.append(exc)

    threads = [threading.Thread(target=move, args=(rid,)) for rid in (first, second)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)

    assert errors == []
    events = _events()
    assert len(events) == 2
    assert events[0].from_release_id is None
    assert events[1].from_release_id == events[0].to_release_id
    with session_scope() as session:
        assert get_active_release_id(session, "ds_test") == events[1].to_release_id


def test_low_level_activate_also_requires_gate_in_prod(
    snapshot_id: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    release_id = _create(snapshot_id)
    monkeypatch.setenv("T2S_ENV", "prod")
    monkeypatch.setenv("T2S_LLM_PROVIDER", "openai_compatible")
    monkeypatch.setenv("T2S_LLM_BASE_URL", "https://example.invalid")
    monkeypatch.setenv("T2S_LLM_MODEL", "fixture")
    get_settings.cache_clear()
    with pytest.raises(AppError) as excinfo, session_scope() as session:
        move_pointer(
            session,
            datasource_id="ds_test",
            release_id=release_id,
            action="ACTIVATE",
            actor="dev",
            reason="direct call",
        )
    assert excinfo.value.code == "RELEASE_GATE_REQUIRED"
    assert _events() == []


def test_activation_rechecks_cached_release_after_rejection(snapshot_id: int) -> None:
    release_id = _create(snapshot_id)
    with session_scope() as session:
        cached = session.get(MetadataRelease, release_id)
        assert cached is not None and cached.status == "CANDIDATE"
        with session_scope() as reviewer:
            reviewer.execute(
                text("UPDATE metadata_release SET status = 'REJECTED' WHERE id = :id"),
                {"id": release_id},
            )
        with pytest.raises(AppError) as excinfo:
            activate_release(session, release_id, actor="dev", reason="stale read")
        assert excinfo.value.code == "RELEASE_INVALID"
    assert _events() == []


@pytest.mark.parametrize("action", ["PUBLISH", "ROLLBACK"])
def test_direct_transition_cannot_skip_gates(
    snapshot_id: int, action: PointerAction, monkeypatch: pytest.MonkeyPatch
) -> None:
    rid = _create(snapshot_id)
    monkeypatch.setenv("T2S_ENV", "prod")
    monkeypatch.setenv("T2S_DATASOURCE_ID", "ds_test")
    monkeypatch.setenv("T2S_LLM_PROVIDER", "openai_compatible")
    monkeypatch.setenv("T2S_LLM_BASE_URL", "https://example.invalid")
    monkeypatch.setenv("T2S_LLM_MODEL", "fixture")
    get_settings.cache_clear()
    with session_scope() as session:
        with pytest.raises(AppError) as error:
            move_pointer(
                session,
                datasource_id="ds_test",
                release_id=rid,
                action=action,
                actor="ops",
                reason="missing evidence",
            )
        assert error.value.code == "RELEASE_GATE_FAILED"
        assert get_active_release_id(session, "ds_test") is None
        assert get_release(session, rid).status == "CANDIDATE"
    assert _events() == []
