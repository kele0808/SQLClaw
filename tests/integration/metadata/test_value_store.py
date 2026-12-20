import pytest
from sqlalchemy import Engine, func, select
from sqlalchemy.orm import Session

from tests.metadata_factories import make_snapshot_data
from text2sql.metadata.catalog.models import MetadataValue, MetadataValueBuild
from text2sql.metadata.catalog.repository import save_snapshot
from text2sql.metadata.catalog.value_store import (
    latest_value_build,
    save_value_build,
    search_values,
    value_columns,
)
from text2sql.metadata.collector.values import CollectedColumn
from text2sql.metadata.value_index import ColumnDecision

pytestmark = pytest.mark.integration

DECISIONS = (
    ColumnDecision("t_customer", "name", "tenant_id", None),
    ColumnDecision("t_customer", "region", "tenant_id", None),
    ColumnDecision("t_customer", "level", "tenant_id", None),
    ColumnDecision("t_customer", "code", "tenant_id", "NAME_PATTERN"),
)
COLLECTED = (
    CollectedColumn(
        "t_customer",
        "name",
        (("1001", "华东精密有限公司"), ("1001", "华南重工"), ("1002", "北方机械")),
        None,
    ),
    CollectedColumn("t_customer", "region", (("1001", "华东区"), ("1002", "华东区")), None),
    CollectedColumn("t_customer", "level", (), "TOO_MANY_VALUES"),
)


def _build(session: Session, created_by: str = "test") -> int:
    snapshot_id = save_snapshot(session, make_snapshot_data()).snapshot_id
    return save_value_build(
        session,
        datasource_id="ds_test",
        snapshot_id=snapshot_id,
        decisions=DECISIONS,
        collected=COLLECTED,
        created_by=created_by,
    )


def test_save_records_every_column_and_counts(metadata_db: Engine) -> None:
    with Session(metadata_db) as session, session.begin():
        build_id = _build(session)
        summary = latest_value_build(session, "ds_test")
        assert summary is not None
        assert summary.build_id == build_id
        assert (summary.indexed_column_count, summary.skipped_column_count) == (2, 2)
        assert summary.value_count == 5
        assert value_columns(session, build_id) == [
            ("t_customer.code", "NAME_PATTERN", 0),
            ("t_customer.level", "TOO_MANY_VALUES", 0),
            ("t_customer.name", None, 3),
            ("t_customer.region", None, 2),
        ]


def test_exact_and_fuzzy_search_are_tenant_scoped(metadata_db: Engine) -> None:
    with Session(metadata_db) as session, session.begin():
        _build(session)
        hits = search_values(
            session,
            datasource_id="ds_test",
            text_value="华东区上月华东精密的工单",
            tenant_key="1001",
        )
        assert [(h.column_key, h.value, h.exact) for h in hits][:1] == [
            ("t_customer.region", "华东区", True)
        ]
        other = search_values(
            session, datasource_id="ds_test", text_value="华东精密", tenant_key="1001"
        )
        assert [(h.value, h.exact) for h in other] == [("华东精密有限公司", False)]
        assert other[0].score >= 0.6
        assert (
            search_values(
                session, datasource_id="ds_test", text_value="华东精密", tenant_key="1002"
            )
            == []
        )
        assert (
            search_values(session, datasource_id="ds_test", text_value="北方机械", tenant_key=None)
            == []
        )
        only_region = search_values(
            session,
            datasource_id="ds_test",
            text_value="华东区",
            tenant_key="1002",
            columns={"t_customer.name"},
        )
        assert only_region == []


def test_search_without_a_build_returns_nothing(metadata_db: Engine) -> None:
    with Session(metadata_db) as session:
        assert (
            search_values(session, datasource_id="ds_test", text_value="x", tenant_key=None) == []
        )
        assert latest_value_build(session, "ds_test") is None


def test_only_the_latest_two_builds_are_kept(metadata_db: Engine) -> None:
    with Session(metadata_db) as session, session.begin():
        first = _build(session, "first")
        second = _build(session, "second")
        third = _build(session, "third")
        builds = session.scalars(select(MetadataValueBuild.id).order_by(MetadataValueBuild.id))
        assert list(builds) == [second, third]
        assert first not in {
            row for row in session.scalars(select(MetadataValue.build_id).distinct())
        }
        assert session.scalar(select(func.count()).select_from(MetadataValue)) == 10


def test_column_scope_is_applied_before_fuzzy_limit(metadata_db: Engine) -> None:
    with Session(metadata_db) as session, session.begin():
        snapshot_id = save_snapshot(session, make_snapshot_data()).snapshot_id
        save_value_build(
            session,
            datasource_id="ds_test",
            snapshot_id=snapshot_id,
            decisions=DECISIONS[:2],
            collected=(
                CollectedColumn("t_customer", "name", (("1001", "华东精密有限公司"),), None),
                CollectedColumn("t_customer", "region", (("1001", "华东精密工业区"),), None),
            ),
            created_by="test",
        )
        hits = search_values(
            session,
            datasource_id="ds_test",
            text_value="华东精密",
            tenant_key="1001",
            columns={"t_customer.region"},
            limit=1,
        )
        assert [hit.value for hit in hits] == ["华东精密工业区"]


def test_build_rejects_cross_source_snapshot(metadata_db: Engine) -> None:
    with Session(metadata_db) as session, session.begin():
        first = _build(session)
        save_snapshot(session, make_snapshot_data(datasource_id="other"))
        summary = latest_value_build(session, "ds_test")
        assert summary and summary.build_id == first
        with pytest.raises(ValueError, match="snapshot"):
            save_value_build(
                session,
                datasource_id="other",
                snapshot_id=summary.snapshot_id,
                decisions=DECISIONS,
                collected=COLLECTED,
                created_by="test",
            )
        assert latest_value_build(session, "other") is None


def test_missing_column_result_cannot_publish_partial_build(metadata_db: Engine) -> None:
    with Session(metadata_db) as session, session.begin():
        snapshot_id = save_snapshot(session, make_snapshot_data()).snapshot_id
        with pytest.raises(ValueError, match="missing"):
            save_value_build(
                session,
                datasource_id="ds_test",
                snapshot_id=snapshot_id,
                decisions=DECISIONS,
                collected=COLLECTED[:1],
                created_by="test",
            )
        assert latest_value_build(session, "ds_test") is None


def test_declarations_are_shared_but_unscoped_samples_are_not(metadata_db: Engine) -> None:
    with Session(metadata_db) as session, session.begin():
        sid = save_snapshot(session, make_snapshot_data()).snapshot_id
        decision = ColumnDecision("t_order", "pay_channel", None, None)
        sample = CollectedColumn(
            "t_order", "pay_channel", ((None, "ALIPAY"), (None, "LOCAL_ONLY")), None
        )
        save_value_build(
            session,
            datasource_id="ds_test",
            snapshot_id=sid,
            created_by="fixture",
            decisions=[decision],
            collected=[sample],
            declared_values={decision.key: ("ALIPAY", "WECHAT")},
        )
        for tenant in ("1001", "1002", None):
            matches = search_values(
                session, datasource_id="ds_test", text_value="上月 ALIPAY 订单数", tenant_key=tenant
            )
            assert [(m.value, m.exact) for m in matches] == [("ALIPAY", True)]
        assert not search_values(
            session, datasource_id="ds_test", text_value="LOCAL_ONLY", tenant_key="1001"
        )
