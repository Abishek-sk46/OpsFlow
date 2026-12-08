import os

import pytest
from django.contrib.auth import get_user_model
from django.core.cache import cache
from rest_framework.authtoken.models import Token
from rest_framework.test import APIClient


@pytest.hookimpl(tryfirst=True)
def pytest_configure(config):
    if os.getenv("USE_SQLITE_FOR_TESTS", "1") == "1":
        from django.conf import settings

        settings.DATABASES["default"] = {
            "ENGINE": "django.db.backends.sqlite3",
            "NAME": ":memory:",
        }
        settings.CACHES = {
            "default": {
                "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
            }
        }


@pytest.fixture(scope="session")
def django_db_modify_db_settings():
    if os.getenv("USE_SQLITE_FOR_TESTS", "1") == "1":
        from django.conf import settings
        from django.db import connections

        settings.DATABASES["default"] = {
            "ENGINE": "django.db.backends.sqlite3",
            "NAME": ":memory:",
            "TEST": {"NAME": ":memory:"},
        }
        connections.close_all()
        connections._settings = connections.configure_settings(settings.DATABASES)
        if hasattr(connections, "_connections"):
            connections._connections = type(connections._connections)()


@pytest.fixture(autouse=True)
def clear_cache_between_tests():
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def test_user(db):
    User = get_user_model()
    return User.objects.create_user(
        username="testuser",
        password="testpassword123",
    )


@pytest.fixture
def second_user(db):
    User = get_user_model()
    return User.objects.create_user(
        username="seconduser",
        password="testpassword123",
    )


@pytest.fixture
def auth_client(test_user):
    token, _ = Token.objects.get_or_create(user=test_user)
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Token {token.key}")
    return client


@pytest.fixture
def second_auth_client(second_user):
    token, _ = Token.objects.get_or_create(user=second_user)
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Token {token.key}")
    return client
