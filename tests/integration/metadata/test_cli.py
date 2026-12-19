import pytest
from sqlalchemy import Engine

from tests.integration.metadata.conftest import MysqlFixture
from text2sql.metadata import cli

pytestmark = pytest.mark.integration


@pytest.fixture(autouse=True)
def _no_global_logging(monkeypatch: pytest.MonkeyPatch) -> None:
    # configure_logging swaps the root handlers for a stdout handler, which would
    # outlive capsys and break later tests.
    monkeypatch.setattr(cli, "configure_logging", lambda level: None)


def _run(capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, str, str]:
    code = cli.main(list(argv))
    out, err = capsys.readouterr()
    return code, out, err


def test_sync_show_review_and_release_flow(
    metadata_db: Engine, mysql_fixture: MysqlFixture, capsys: pytest.CaptureFixture[str]
) -> None:
    code, out, _ = _run(capsys, "sync")
    assert code == 0
    assert "unchanged=false tables=4" in out
    assert "flagged_comments=1" in out

    code, out, _ = _run(capsys, "show", "--table", "t_work_order")
    assert code == 0
    assert "table t_work_order (BASE TABLE)" in out
    assert "uk_order_no" in out
    assert "fk_work_order_customer   (customer_id) -> t_customer(id)" in out
    assert "flags=INSTRUCTION_OVERRIDE" in out

    code, out, _ = _run(capsys, "flagged")
    assert "COLUMN t_work_order.status" in out

    code, out, _ = _run(
        capsys,
        "review-comment",
        "--type",
        "COLUMN",
        "--key",
        "t_work_order.status",
        "--decision",
        "ALLOW",
        "--reviewer",
        "dba",
    )
    assert code == 0
    code, out, _ = _run(capsys, "flagged")
    assert out == ""

    code, out, _ = _run(capsys, "release", "create", "--by", "dev")
    assert code == 0
    release_id = out.strip().removeprefix("release_id=")
    code, out, _ = _run(capsys, "release", "activate", release_id, "--by", "dev", "--reason", "w1")
    assert code == 0
    code, out, _ = _run(capsys, "release", "show")
    assert f"release_id={release_id}" in out
    assert "status=PUBLISHED" in out

    code, out, _ = _run(capsys, "snapshots")
    assert len(out.strip().splitlines()) == 1


def test_errors_are_reported_with_code(
    metadata_db: Engine, mysql_fixture: MysqlFixture, capsys: pytest.CaptureFixture[str]
) -> None:
    code, _, err = _run(capsys, "show")
    assert code == 1
    assert "error METADATA_SNAPSHOT_NOT_FOUND" in err
    _run(capsys, "sync")
    code, _, err = _run(capsys, "show", "--table", "missing")
    assert (code, "error METADATA_OBJECT_NOT_FOUND" in err) == (1, True)


def test_structure_and_values_commands(
    metadata_db: Engine, mysql_fixture: MysqlFixture, capsys: pytest.CaptureFixture[str]
) -> None:
    code, _, err = _run(capsys, "values", "show")
    assert (code, err.strip()) == (
        1,
        f"error VALUE_INDEX_NOT_FOUND: no value index for {mysql_fixture.datasource_id}",
    )
    mysql_fixture.execute(
        "INSERT INTO t_customer (id, tenant_id, code, name) "
        "VALUES (1, 1001, 'C1', '华东精密有限公司')"
    )
    mysql_fixture.execute("CREATE TABLE t_customer_bak LIKE t_customer")
    assert _run(capsys, "sync")[0] == 0

    code, out, _ = _run(capsys, "structure")
    assert code == 0
    assert "representative=t_customer members=2: t_customer, t_customer_bak" in out

    code, out, _ = _run(capsys, "values", "build", "--exclude", "t_customer_bak.name")
    assert code == 0
    assert "indexed_columns=1" in out and "values=1" in out

    code, out, _ = _run(capsys, "values", "show")
    assert "t_customer.name" in out and "INDEXED" in out
    assert "t_customer_bak.name" in out and "EXCLUDED" in out

    code, out, _ = _run(capsys, "values", "search", "华东精密", "--tenant", "1001")
    assert "fuzzy t_customer.name" in out and "华东精密有限公司" in out
    code, out, _ = _run(capsys, "values", "search", "华东精密", "--tenant", "1002")
    assert (code, out) == (0, "")


def test_explicit_ids_cannot_cross_datasources(
    metadata_db: Engine, capsys: pytest.CaptureFixture[str]
) -> None:
    from tests.metadata_factories import make_snapshot_data
    from text2sql.db.system import session_scope
    from text2sql.metadata.catalog.repository import save_snapshot
    from text2sql.metadata.release import create_release, get_active_release_id

    with session_scope() as session:
        saved = save_snapshot(session, make_snapshot_data(datasource_id="other"))
        rid = create_release(
            session, datasource_id="other", snapshot_id=saved.snapshot_id, created_by="dev"
        )
    for command in ("show", "structure", "flagged"):
        code, out, err = _run(capsys, command, "--snapshot", str(saved.snapshot_id))
        assert code == 1 and not out and "METADATA_SNAPSHOT_NOT_FOUND" in err
    assert _run(capsys, "release", "show", str(rid))[0] == 1
    result = _run(capsys, "release", "activate", str(rid), "--by", "dev", "--reason", "r")
    assert result[0] == 1 and "RELEASE_INVALID" in result[2]
    with session_scope() as session:
        assert get_active_release_id(session, "other") is None
