"""Synthetic verdicts exercise the gate only, never acceptance scoring."""

from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from tests.integration.metadata.conftest import MysqlFixture
from text2sql.core.errors import AppError
from text2sql.db.system import session_scope
from text2sql.evaluation.models import EvalResult, EvalRun
from text2sql.metadata import publisher
from text2sql.metadata.catalog.models import MetadataReleaseEvent, MetadataStaleMark
from text2sql.metadata.release import get_active_release_id, get_release
from text2sql.metadata.stale import mark_stale
from text2sql.release import runtime
from text2sql.release.builder import build_candidate_release

pytestmark = pytest.mark.integration


def evidence(
    session: Session, fixture: MysqlFixture, rid: int, verdict: str, match: bool = True
) -> int:
    release = get_release(session, rid)
    run = EvalRun(
        dataset_name="fixture",
        dataset_hash="a" * 64,
        data_fingerprint="b" * 64,
        target=fixture.target,
        datasource_id=fixture.datasource_id,
        release_id=rid,
        predictor="agent",
        status="COMPLETED",
        summary={
            "runtime": {
                "prompt_version": release.prompt_version,
                "model_version": release.model_version,
            }
        },
        verdict=verdict,
        requested_by="test",
    )
    session.add(run)
    session.flush()
    session.add(
        EvalResult(
            run_id=run.id,
            question_id="Q17",
            category="single",
            expected_behavior="ANSWER",
            actual_behavior="ANSWER",
            result_match=match,
            inflated=False,
            assumption_label_present=False,
            elapsed_ms=1,
            llm_input_tokens=0,
            llm_output_tokens=0,
            llm_calls=0,
            context_tokens=0,
        )
    )
    session.flush()
    return run.id


@pytest.fixture
def pair(mysql_fixture: MysqlFixture, ticket_schema: Path) -> tuple[int, int]:
    source = mysql_fixture.datasource_id
    with session_scope() as session:
        for key in ("t_customer", "t_employee"):
            mark_stale(
                session,
                datasource_id=source,
                object_type="TABLE",
                object_key=key,
                reason_code="DRIFT",
                detail="auto",
                source="EXECUTION_DRIFT",
                created_by="test",
            )
        mark_stale(
            session,
            datasource_id=source,
            object_type="TABLE",
            object_key="t_employee",
            reason_code="HOLD",
            detail="hold",
            source="MANUAL",
            created_by="ops",
        )
        first, second = [
            build_candidate_release(
                session, datasource_id=source, semantic_dir=ticket_schema, created_by="test"
            )
            for _ in range(2)
        ]
        evidence(session, mysql_fixture, first, "PASS")
        publisher.publish_release(session, first, actor="ops", reason="baseline")
        return first, second


def test_publish(
    mysql_fixture: MysqlFixture, pair: tuple[int, int], monkeypatch: pytest.MonkeyPatch
) -> None:
    first, second = pair
    with session_scope() as session:
        marks = session.scalars(select(MetadataStaleMark).filter_by(resolved_at=None)).all()
        assert [(m.object_key, m.source) for m in marks] == [("t_employee", "MANUAL")]

        def denied() -> None:
            with pytest.raises(AppError) as error:
                publisher.publish_release(
                    session, second, actor="ops", reason="upgrade", regression_note=" "
                )
            assert error.value.code == "RELEASE_GATE_FAILED" and error.value.status_code == 409
            assert get_active_release_id(session, mysql_fixture.datasource_id) == first
            assert get_release(session, second).eval_run_id is None
            assert len(session.scalars(select(MetadataReleaseEvent)).all()) == 1

        denied()
        evidence(session, mysql_fixture, second, "PASS")
        with monkeypatch.context() as patch:
            patch.setattr(runtime, "prompt_version", lambda: "different")
            denied()
        with monkeypatch.context() as patch:
            patch.setattr(
                runtime, "get_llm_provider", lambda _: SimpleNamespace(name="fake", model="other")
            )
            denied()
        stale_id = evidence(session, mysql_fixture, second, "PASS")
        stale = session.get(EvalRun, stale_id)
        assert stale
        stale.summary = {}
        denied()
        stale.summary = {
            "runtime": {
                "model_version": "fake:other",
                "prompt_version": get_release(session, second).prompt_version,
            }
        }
        denied()
        wrong_id = evidence(session, mysql_fixture, second, "PASS")
        wrong = session.get(EvalRun, wrong_id)
        assert wrong
        wrong.target = "mysql57" if mysql_fixture.target == "mysql80" else "mysql80"
        denied()
        evidence(session, mysql_fixture, second, "FAIL")
        denied()
        run = evidence(session, mysql_fixture, second, "PASS", False)
        denied()
        publisher.publish_release(
            session, second, actor="ops", reason="upgrade", regression_note="reviewed"
        )
        assert get_release(session, second).eval_run_id == run
        event = session.scalar(select(MetadataReleaseEvent).filter_by(to_release_id=second))
        assert (
            event
            and event.action == "PUBLISH"
            and "Q17" in event.reason
            and "reviewed" in event.reason
        )


def test_rollback(mysql_fixture: MysqlFixture, pair: tuple[int, int]) -> None:
    first, second = pair
    source = mysql_fixture.datasource_id
    with session_scope() as session:
        evidence(session, mysql_fixture, second, "PASS")
        publisher.publish_release(session, second, actor="ops", reason="upgrade")
        publisher.rollback_release(session, datasource_id=source, actor="ops", reason="restore")
        assert get_active_release_id(session, source) == first
    mysql_fixture.execute("ALTER TABLE t_work_order DROP COLUMN handler_id")
    with pytest.raises(AppError, match="t_work_order.handler_id"), session_scope() as session:
        publisher.rollback_release(session, datasource_id=source, actor="ops", reason="restore")
    with session_scope() as session:
        assert get_active_release_id(session, source) == first
        publisher.rollback_release(
            session, datasource_id=source, actor="ops", reason="emergency", force=True
        )
        assert get_active_release_id(session, source) == second
        assert session.scalar(
            select(MetadataStaleMark).filter_by(
                source="MANUAL", object_key="t_work_order.handler_id", resolved_at=None
            )
        )
        event = session.scalar(
            select(MetadataReleaseEvent).order_by(MetadataReleaseEvent.id.desc())
        )
        assert event and event.action == "ROLLBACK" and "t_work_order.handler_id" in event.reason


def test_release_management(mysql_fixture: MysqlFixture, ticket_schema: Path) -> None:
    from uuid import uuid4

    from fastapi.testclient import TestClient

    from text2sql.api.app import create_app
    from text2sql.core.config import get_settings
    from text2sql.db.models import Job
    from text2sql.release.cli import main
    from text2sql.security.authentication import create_principal

    settings = get_settings()
    settings.semantic_dir = ticket_schema
    with session_scope() as session:
        admin, key = create_principal(session, user_id=uuid4().hex, tenant_id=1001, role="admin")
        _, other = create_principal(session, user_id=uuid4().hex, tenant_id=1001, role="analyst")
    base = "/api/v1/metadata/releases"
    evaluate = "/api/v1/evaluation/run"
    with TestClient(create_app()) as client:
        for status in (401, 403):
            assert client.get(base).status_code == status
            for path in (base, base + "/1/publish", base + "/1/rollback", evaluate):
                assert client.post(path, json={}).status_code == status
            client.headers["Authorization"] = "Bearer " + other
        client.headers["Authorization"] = "Bearer " + key
        assert client.post(base, json={"actor": "forged"}).status_code == 422
        first, second = [client.post(base).json()["release_id"] for _ in range(2)]
        payload = {"predictor": "agent", "release_id": first}
        assert client.post(evaluate, json=payload | {"target": "mysql80"}).status_code == 422
        response = client.post(evaluate, json=payload)
        assert response.status_code == 202
        job_id = response.json()["job_id"]
        job_path = f"/api/v1/jobs/{job_id}"
        assert client.get(job_path).json()["kind"] == "evaluation.run"
        pub = f"{base}/{first}/publish"
        reason = {"reason": "upgrade"}
        assert client.post(pub, json=reason).status_code == 409
        with session_scope() as session:
            job = session.get(Job, job_id)
            assert job and job.payload == payload | {
                "target": mysql_fixture.target,
                "requested_by": admin.user_id,
            }
            for rid in (first, second):
                evidence(session, mysql_fixture, rid, "PASS")
        assert client.post(pub, json=reason).status_code == 200
        with session_scope() as session:
            event = session.scalar(select(MetadataReleaseEvent).filter_by(to_release_id=first))
            assert event and event.actor == admin.user_id
        args = ["--by", "ops", "--reason", "test"]
        assert main(["publish", str(second), *args]) == 0
        assert client.post(f"{base}/{first}/rollback", json=reason).status_code == 200
        assert main(["rollback", *args]) == 0
        rows = client.get(base).json()
        assert [r["release_id"] for r in rows if r["active"]] == [second]
        settings.datasource_id = "elsewhere"
        assert client.get(base).json() == []
        assert client.get(job_path).status_code == 404
        assert client.post(pub, json=reason).status_code == 404
        assert client.post(evaluate, json=payload).status_code == 404


def test_repeated_drift_after_build(mysql_fixture: MysqlFixture, ticket_schema: Path) -> None:
    source = mysql_fixture.datasource_id
    with session_scope() as session:

        def drift() -> int:
            return mark_stale(
                session,
                datasource_id=source,
                object_type="TABLE",
                object_key="t_customer",
                reason_code="DRIFT",
                detail="repeat",
                source="EXECUTION_DRIFT",
                created_by="gateway",
            )

        mid = drift()
        rid = build_candidate_release(
            session, datasource_id=source, semantic_dir=ticket_schema, created_by="ops"
        )
        evidence(session, mysql_fixture, rid, "PASS")
        assert drift() == mid
        report = publisher.publish_release(session, rid, actor="ops", reason="test")
        assert mid not in report.resolved_marks


def test_new_snapshot_invalidates_candidate(
    mysql_fixture: MysqlFixture, pair: tuple[int, int]
) -> None:
    from text2sql.metadata.evolution.jobs import run_sync_and_diff
    from text2sql.metadata.stale import load_open_stale

    first, second = pair
    source = mysql_fixture.datasource_id
    with session_scope() as session:
        evidence(session, mysql_fixture, second, "PASS")
    mysql_fixture.execute("ALTER TABLE t_work_order DROP COLUMN handler_id")
    run_sync_and_diff("ops")
    with pytest.raises(AppError, match="快照"), session_scope() as session:
        publisher.publish_release(session, second, actor="ops", reason="obsolete")
    with session_scope() as session:
        assert get_active_release_id(session, source) == first
        assert load_open_stale(session, source).is_stale("EDGE", "work_order_handler")


def test_production_rollback_requires_bound_publication(
    mysql_fixture: MysqlFixture, ticket_schema: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from text2sql.core.config import get_settings
    from text2sql.metadata.catalog.models import MetadataRelease
    from text2sql.metadata.release import activate_release, move_pointer

    source = mysql_fixture.datasource_id
    settings = get_settings()
    monkeypatch.setattr(settings, "llm_provider", "openai_compatible")
    monkeypatch.setattr(settings, "llm_base_url", "https://example.invalid")
    monkeypatch.setattr(settings, "llm_model", "fixture")
    with session_scope() as session:
        first, dev, last = [
            build_candidate_release(
                session, datasource_id=source, semantic_dir=ticket_schema, created_by="ops"
            )
            for _ in range(3)
        ]
        first_run = evidence(session, mysql_fixture, first, "PASS")
        last_run = evidence(session, mysql_fixture, last, "PASS")
        move_pointer(
            session,
            datasource_id=source,
            release_id=first,
            action="PUBLISH",
            actor="ops",
            reason="initial",
        )
        activate_release(session, dev, actor="ops", reason="development")
        publisher.publish_release(session, last, actor="ops", reason="upgrade")

    monkeypatch.setattr(settings, "env", "prod")
    with session_scope() as session:

        def denied(target: int) -> None:
            with pytest.raises(AppError) as error:
                publisher.rollback_release(
                    session,
                    datasource_id=source,
                    to_release_id=target,
                    actor="ops",
                    reason="emergency",
                    force=True,
                )
            assert error.value.code == "RELEASE_GATE_FAILED"
            assert get_active_release_id(session, source) == last
            assert len(session.scalars(select(MetadataReleaseEvent)).all()) == 3

        denied(dev)
        row = session.get(MetadataRelease, first)
        assert row and row.eval_run_id == first_run
        row.eval_run_id = last_run
        session.flush()
        denied(first)
        row.eval_run_id = first_run
        session.flush()
        move_pointer(
            session,
            datasource_id=source,
            release_id=first,
            action="ROLLBACK",
            actor="ops",
            reason="restore",
        )
        assert get_active_release_id(session, source) == first


def test_mismatched_worker_cannot_reuse_pass(
    mysql_fixture: MysqlFixture,
    pair: tuple[int, int],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from unittest.mock import patch

    from tests.integration.conftest import REPO_ROOT
    from text2sql.core.config import get_settings
    from text2sql.evaluation.predictors.agent import AgentPredictor
    from text2sql.evaluation.runner import run
    from text2sql.metadata.catalog.repository import load_snapshot

    first, second = pair
    with session_scope() as session:
        evidence(session, mysql_fixture, second, "PASS")
        target = load_snapshot(session, get_release(session, second).snapshot_id).target_key()
    settings = get_settings()
    with monkeypatch.context() as changed:
        changed.setattr(settings, "llm_provider", "openai_compatible")
        changed.setattr(settings, "llm_base_url", "https://example.invalid")
        changed.setattr(settings, "llm_model", "different")
        with (
            patch("text2sql.evaluation.runner.fingerprint", return_value="b" * 64),
            patch("text2sql.evaluation.runner.FixtureExecutor") as executor,
            patch.object(AgentPredictor, "predict") as predict,
            pytest.raises(ValueError, match="version mismatch"),
        ):
            run(
                target=target,
                release_id=second,
                predictor=AgentPredictor(),
                root=REPO_ROOT / "benchmarks/acceptance",
                questions=["acc_001"],
                output=tmp_path,
            )
        executor.assert_not_called()
        predict.assert_not_called()
    with session_scope() as session:
        latest = session.scalar(
            select(EvalRun).filter_by(release_id=second).order_by(EvalRun.id.desc())
        )
        assert latest and latest.status == "FAILED" and latest.verdict == "NOT_EVALUATED"
        with pytest.raises(AppError):
            publisher.publish_release(session, second, actor="ops", reason="upgrade")
        assert get_active_release_id(session, mysql_fixture.datasource_id) == first
