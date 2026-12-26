"""Tests for the API token, production start-up checks and allowed origins."""
import os
import subprocess
import sys
from pathlib import Path

import pytest

from backend.app import app
from backend.auth import PUBLIC_PATHS
from backend.config import load_settings
from backend.tests.test_api import cookie_body, policy_body

ROOT = Path(__file__).resolve().parents[2]
TOKEN = "test-token-" + "x" * 32
GOOD = {"Authorization": f"Bearer {TOKEN}"}
EXTENSION_ID = "abcdefghijklmnop" * 2
MISSING_ID = "0" * 24

PROTECTED = [
    ("POST", "/policy/analyze"), ("POST", "/cookies/analyze"), ("GET", "/analyses"),
    ("GET", f"/analyses/{MISSING_ID}"), ("DELETE", f"/analyses/{MISSING_ID}"), ("GET", "/stats"),
]


@pytest.fixture
def locked(monkeypatch):
    monkeypatch.setenv("PLAINSIGHT_API_TOKEN", TOKEN)


# ---------------- Who gets in ----------------
@pytest.mark.parametrize("header", [
    None, "", "Bearer", "Bearer ", "Bearer wrong", f"Bearer {TOKEN}x", f"Bearer {TOKEN[:-1]}",
    f"Basic {TOKEN}", TOKEN,
])
@pytest.mark.parametrize("method, path", PROTECTED)
def test_missing_or_wrong_token_is_rejected(client, saving, locked, method, path, header):
    response = client.request(method, path, headers={"Authorization": header} if header else {})
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"
    assert response.json() == {"detail": "Missing or invalid API token"}


def test_a_non_ascii_token_is_rejected_cleanly(client, locked):
    response = client.get("/stats", headers={"Authorization": "Bearer t\u00f6ken".encode("latin-1")})
    assert response.status_code == 401


def test_every_other_route_is_protected(client, saving, locked):
    paths = {path for route in app.routes if (path := getattr(route, "path", None))}
    for path in paths - PUBLIC_PATHS:
        assert client.get(path).status_code == 401, path
    assert client.get("/no-such-page").status_code == 401


def test_public_routes_need_no_token(client, saving, locked):
    assert client.get("/").status_code == 200
    assert client.get("/health").json() == {"ok": True, "database": "up"}


def test_full_workflow_with_the_token(client, saving, locked):
    policy = client.post("/policy/analyze", json=policy_body(save=True), headers=GOOD).json()
    cookies = client.post("/cookies/analyze", json=cookie_body(save=True), headers=GOOD).json()
    assert policy["saved"] and cookies["saved"]
    assert client.get("/analyses", headers=GOOD).json()["total"] == 2
    assert client.get("/stats", headers=GOOD).json()["sites"] == 2

    path = f"/analyses/{policy['record_id']}"
    assert client.delete(path).status_code == 401
    assert client.get(path, headers=GOOD).status_code == 200  # still there
    assert client.delete(path, headers=GOOD).status_code == 204


def test_rejected_requests_store_nothing(client, saving, locked):
    client.post("/policy/analyze", json=policy_body(save=True))
    assert saving.policy_analyses.count_documents({}) == 0


def test_database_outage_with_the_token(client, outage, locked):
    assert client.get("/analyses").status_code == 401  # checked before the database
    assert client.get("/analyses", headers=GOOD).status_code == 503
    response = client.post("/policy/analyze", json=policy_body(save=True), headers=GOOD)
    assert response.status_code == 200 and response.json()["saved"] is False


def test_development_without_a_token_stays_open(client, saving):
    assert client.get("/analyses").status_code == 200


# ---------------- The token stays secret ----------------
def test_token_is_never_logged_or_returned(client, saving, locked, caplog, capfd):
    caplog.set_level("DEBUG")
    replies = [client.get("/stats", headers=GOOD), client.get("/stats", headers={"Authorization": f"Bearer {TOKEN}x"})]
    seen = "".join(r.text + str(r.headers) for r in replies) + caplog.text + "".join(capfd.readouterr())
    assert TOKEN not in seen
    assert TOKEN not in repr(load_settings())


# ---------------- Start-up (settings are read when the app is imported) ----------------
def start(code="", **env):
    clean = {k: v for k, v in os.environ.items() if k not in {"PLAINSIGHT_ENV", "RENDER"}}
    return subprocess.run(
        [sys.executable, "-c", f"import backend.app as a\n{code}"], cwd=ROOT, text=True,
        capture_output=True, timeout=60, env={**clean, "PLAINSIGHT_ENV": "", "RENDER": "", **env},
    )


@pytest.mark.parametrize("env, problem", [
    ({"PLAINSIGHT_ENV": "production"}, "PLAINSIGHT_API_TOKEN"),
    ({"RENDER": "true"}, "PLAINSIGHT_API_TOKEN"),
    ({"PLAINSIGHT_ENV": "production", "PLAINSIGHT_API_TOKEN": "tooshort"}, "PLAINSIGHT_API_TOKEN"),
    ({"PLAINSIGHT_ENV": "prod"}, "PLAINSIGHT_ENV"),
    ({"ALLOWED_EXTENSION_ID": "chrome-extension://abc"}, "ALLOWED_EXTENSION_ID"),
])
def test_unsafe_settings_stop_the_server(env, problem):
    result = start(**env)
    assert result.returncode != 0
    assert problem in result.stderr
    assert "tooshort" not in result.stderr


CHECK_ORIGINS = f"""
from fastapi.testclient import TestClient
c = TestClient(a.app)
for origin in ("chrome-extension://{EXTENSION_ID}", "chrome-extension://{'a' * 32}", "https://evil.example"):
    r = c.options("/stats", headers={{"Origin": origin, "Access-Control-Request-Method": "GET",
                                      "Access-Control-Request-Headers": "authorization"}})
    print(r.status_code, end=" ")
print(c.get("/docs").status_code, c.get("/openapi.json").status_code)
"""


@pytest.mark.parametrize("env, expected", [
    # Our extension, another extension, a website, /docs, /openapi.json
    ({}, "200 200 400 200 200"),
    ({"ALLOWED_EXTENSION_ID": EXTENSION_ID}, "200 400 400 200 200"),
    ({"PLAINSIGHT_ENV": "production", "PLAINSIGHT_API_TOKEN": TOKEN,
      "ALLOWED_EXTENSION_ID": EXTENSION_ID}, "200 400 400 401 401"),
    ({"PLAINSIGHT_ENV": "production", "PLAINSIGHT_API_TOKEN": TOKEN}, "400 400 400 401 401"),
])
def test_allowed_origins_and_docs(env, expected):
    result = start(CHECK_ORIGINS, **env)
    assert result.stdout.strip() == expected, result.stderr
