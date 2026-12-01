import pytest
from fastapi.testclient import TestClient

from app.main import app


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    """Every test: empty database, demo mode (no key can leak in from the shell)."""
    monkeypatch.setenv("VAR_DIR", str(tmp_path))
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)


@pytest.fixture
def client():
    return TestClient(app, base_url="http://127.0.0.1")
