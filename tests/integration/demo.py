import os
from collections.abc import Mapping

import pytest

from text2sql.core.config import get_settings
from text2sql.evaluation.synthetic.fingerprint import Fingerprint
from text2sql.evaluation.synthetic.seed import seed


@pytest.fixture(scope="session")
def demo_fingerprints() -> Mapping[str, Fingerprint]:
    # Capture admin URLs before function-level settings isolation. Never
    # promote an ordinary application connection to an admin connection.
    if os.getenv("T2S_TEST_SEED_DEMO") != "1":
        pytest.skip("ticket demo reset disabled")
    urls = {
        target: os.environ[f"T2S_TEST_{target.upper()}_ADMIN_URL"]
        for target in ("mysql57", "mysql80")
    }
    get_settings.cache_clear()
    try:
        return {target: seed(target, url) for target, url in urls.items()}
    finally:
        get_settings.cache_clear()
