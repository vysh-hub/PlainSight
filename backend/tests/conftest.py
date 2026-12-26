"""Shared fixtures. Tests need a running MongoDB (see MONGO_URI in .env.example).

Each run uses its own `plainsight_test_<random>` database and drops only that one.
"""
import os
import uuid

import pytest
from fastapi.testclient import TestClient

# Set before the app is imported. Empty means "not set" and stops a developer's own
# .env from changing what the tests check.
for name in ("PLAINSIGHT_ENV", "PLAINSIGHT_API_TOKEN", "ALLOWED_EXTENSION_ID", "RENDER"):
    os.environ[name] = ""

from backend import app as api  # noqa: E402
from backend import db as store  # noqa: E402
from backend.config import load_settings  # noqa: E402


@pytest.fixture(autouse=True)
def never_use_the_real_database(monkeypatch):
    monkeypatch.setenv("MONGO_DB_NAME", "plainsight_test_unused")


@pytest.fixture(scope="session")
def test_db():
    client = store.get_client()
    name = f"plainsight_test_{uuid.uuid4().hex[:8]}"
    assert name != load_settings().mongo_db_name
    database = client[name]
    store.ping(database)
    store.init_db(database)
    yield database
    client.drop_database(name)


@pytest.fixture
def db(test_db):
    for name in (store.POLICY_COLLECTION, store.COOKIE_COLLECTION):
        test_db[name].delete_many({})
    return test_db


def reset_connection():
    store.get_ready_db.cache_clear()
    store.get_client.cache_clear()


@pytest.fixture
def client(monkeypatch):
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)  # never call the LLM
    return TestClient(api.app)


@pytest.fixture
def saving(db, monkeypatch):
    """Point the app at the test database through its normal configuration."""
    monkeypatch.setenv("MONGO_DB_NAME", db.name)
    store.get_ready_db.cache_clear()
    yield db
    store.get_ready_db.cache_clear()


@pytest.fixture
def outage(monkeypatch):
    monkeypatch.setenv("MONGO_URI", "mongodb://localhost:1")  # nothing listens here
    monkeypatch.setenv("MONGO_TIMEOUT_MS", "300")
    reset_connection()
    yield
    reset_connection()
