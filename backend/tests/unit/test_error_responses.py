"""A 5xx must reach the browser as a 5xx, with CORS headers and copy a user can read.

Without Access-Control-Allow-Origin the browser hides the response, and both wizards told
the user to check their network when the server had answered 500 (2026-12-29).
"""

import pytest
from fastapi.testclient import TestClient

from app.exceptions import LLMServiceError
from app.factory import create_app

ORIGIN = "http://localhost:3010"


@pytest.fixture
def client(monkeypatch):
    from app import factory

    monkeypatch.setattr(factory.settings, "allowed_origins", ORIGIN)
    app = create_app()

    @app.get("/boom")
    async def boom():
        raise RuntimeError("secret detail")

    @app.get("/llm")
    async def llm():
        raise LLMServiceError("LLM provider unavailable: some/model is gone")

    return TestClient(app, raise_server_exceptions=False)


def test_an_unhandled_500_carries_the_cors_header(client):
    resp = client.get("/boom", headers={"Origin": ORIGIN})

    assert resp.status_code == 500
    assert resp.headers["access-control-allow-origin"] == ORIGIN
    assert resp.json()["detail"] == "Internal server error"


def test_an_unhandled_500_gives_no_cors_header_to_another_origin(client):
    resp = client.get("/boom", headers={"Origin": "http://evil.test"})

    assert resp.status_code == 500
    assert "access-control-allow-origin" not in resp.headers


def test_a_provider_failure_is_a_503_that_hides_the_cause(client):
    resp = client.get("/llm", headers={"Origin": ORIGIN})

    assert resp.status_code == 503
    assert resp.headers["access-control-allow-origin"] == ORIGIN
    assert resp.json()["code"] == "llm_unavailable"
    assert resp.json()["detail"] == LLMServiceError.public_message
