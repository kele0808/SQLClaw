"""Check the same assets that FastAPI serves, independent of the working directory."""

from fastapi.testclient import TestClient

from text2sql.api.app import create_app
from text2sql.core.config import get_settings


def test_ui_assets_and_policy() -> None:
    with TestClient(create_app()) as client:
        for path in ("/ui/", "/ui/app.js", "/ui/style.css"):
            response = client.get(path)
            assert response.status_code == 200
            assert response.headers["Content-Security-Policy"].startswith("default-src 'self'")
            assert response.headers["X-Content-Type-Options"] == "nosniff"
        script = client.get("/ui/app.js").text
        for unsafe in ("innerHTML", "outerHTML", "insertAdjacentHTML", "eval", "localStorage"):
            assert unsafe not in script
        assert "sessionStorage" in script and "textContent" in script
        assert client.get("/ui/../pyproject.toml").status_code == 404


def test_disabled_ui() -> None:
    get_settings().ui_enabled = False
    with TestClient(create_app()) as client:
        assert client.get("/ui/").status_code == 404
        assert client.get("/ui/app.js").status_code == 404
        assert client.get("/healthz").status_code == 200
