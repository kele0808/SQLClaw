from collections.abc import Mapping
from pathlib import Path

import pytest
from sqlalchemy import Engine

from tests.integration.conftest import REPO_ROOT
from text2sql.core.config import get_settings
from text2sql.db.business import get_business_engine
from text2sql.db.system import session_scope
from text2sql.evaluation.distractors import build_distractors
from text2sql.evaluation.synthetic.fingerprint import Fingerprint
from text2sql.metadata.catalog.repository import save_snapshot
from text2sql.metadata.collector.mysql import collect_snapshot
from text2sql.metadata.release import get_active_release_id, get_release
from text2sql.release.bundle import load_bundle

pytestmark = pytest.mark.integration


def test_derived_candidate(
    migrated_db: Engine,
    mysql_url: str,
    mysql_target: str,
    demo_fingerprints: Mapping[str, Fingerprint],
    tmp_path: Path,
) -> None:
    settings = get_settings()
    settings.datasource_id = "scale_" + mysql_target
    settings.semantic_dir = REPO_ROOT / "semantic_definitions/ticket_demo"
    base = collect_snapshot(get_business_engine(), settings.datasource_id)
    with session_scope() as session:
        save_snapshot(session, base)
        one = build_distractors(session, count=100, seed=7)
        two = build_distractors(session, count=100, seed=7)
        bundle = load_bundle(session, one)
        assert bundle.datasource_id == settings.datasource_id + "__d100"
        assert len(bundle.snapshot.tables) == len(base.tables) + 100
        assert len(bundle.semantic.metrics()) == 31 and len(bundle.semantic.dimensions()) == 20
        assert (
            get_release(session, two).semantic_version_id
            == get_release(session, one).semantic_version_id
        )
        assert get_active_release_id(session, bundle.datasource_id) is None
    assert (tmp_path / "build/distractors" / bundle.datasource_id / "columns.yaml").exists()
