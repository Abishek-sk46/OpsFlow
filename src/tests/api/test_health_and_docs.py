from unittest.mock import MagicMock, patch

import pytest
from rest_framework.test import APIClient


@pytest.mark.django_db
def test_health_check_ok_with_redis_url(settings):
    settings.REDIS_URL = "redis://localhost:6379/2"
    client = APIClient()

    mock_redis = MagicMock()
    mock_redis.ping.return_value = True

    with patch("ai.api.views.redis.from_url", return_value=mock_redis):
        resp = client.get("/health/")

    assert resp.status_code == 200
    assert resp.json() == {"status": "ok", "database": "ok", "redis": "ok"}


@pytest.mark.django_db
def test_health_check_503_when_db_fails(settings):
    settings.REDIS_URL = None
    client = APIClient()

    with patch("ai.api.views.connection.cursor", side_effect=RuntimeError("db down")):
        resp = client.get("/health/")

    assert resp.status_code == 503
    data = resp.json()
    assert data["status"] == "degraded"
    assert data["database"] == "error"
    assert data["redis"] == "ok"


@pytest.mark.django_db
def test_health_check_503_when_redis_fails(settings):
    settings.REDIS_URL = "redis://localhost:6379/2"
    client = APIClient()

    mock_redis = MagicMock()
    mock_redis.ping.side_effect = ConnectionError("redis down")

    with patch("ai.api.views.redis.from_url", return_value=mock_redis):
        resp = client.get("/health/")

    assert resp.status_code == 503
    data = resp.json()
    assert data["status"] == "degraded"
    assert data["database"] == "ok"
    assert data["redis"] == "error"


def test_openapi_schema_and_swagger_docs_are_public():
    client = APIClient()

    schema_resp = client.get("/api/schema/")
    assert schema_resp.status_code == 200

    docs_resp = client.get("/api/docs/")
    assert docs_resp.status_code == 200
