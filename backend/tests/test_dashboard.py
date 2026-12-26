"""Runs the real dashboard script against the real API and test database."""
from pathlib import Path

import pytest
import requests
from streamlit.testing.v1 import AppTest

from backend.tests.test_history import save_cookies, save_policy

DASHBOARD = str(Path(__file__).resolve().parents[2] / "dashboard.py")


@pytest.fixture
def dashboard(client, monkeypatch):
    """Route the dashboard's HTTP calls to the in-process API."""
    def get(url, params=None, headers=None, timeout=None):
        answer = client.get(url.removeprefix("https://api.test"), params=params, headers=headers)
        response = requests.Response()
        response.status_code, response._content = answer.status_code, answer.content
        return response

    monkeypatch.setenv("PLAINSIGHT_API_URL", "https://api.test")
    monkeypatch.setattr(requests, "get", get)
    return AppTest.from_file(DASHBOARD, default_timeout=30)


def metrics(app):
    return {metric.label: metric.value for metric in app.metric}


def test_shows_saved_policy_and_cookie_results(client, saving, dashboard):
    save_policy(client, "shop.com", text="We share data.")
    save_policy(client, "shop.com", text="We sell data.")
    save_cookies(client, "news.com")
    app = dashboard.run()

    assert not app.exception
    table = app.dataframe[0].value
    assert list(table["Website"]) == ["news.com", "shop.com", "shop.com"]
    assert list(table["Type"]) == ["Cookie", "Policy", "Policy"]
    assert list(table["Since last save"]) == ["First save", "Changed", "First save"]
    assert table["Saved"].str.endswith("UTC").all()
    assert metrics(app)["Sites Analyzed"] == "2"
    assert len(app.expander) == 3
    assert not any("alex@example.com" in m.value for m in app.markdown)


def test_filter_by_type(client, saving, dashboard):
    save_policy(client), save_cookies(client)
    app = dashboard.run()
    app.selectbox[0].select("Cookie").run()
    assert list(app.dataframe[0].value["Type"]) == ["Cookie"]


def test_empty_history(client, saving, dashboard):
    app = dashboard.run()
    assert not app.exception
    assert "Nothing saved yet" in app.info[0].value
    assert metrics(app)["Sites Analyzed"] == "0"


def test_database_outage(outage, dashboard):
    app = dashboard.run()
    assert not app.exception
    assert "database is down" in app.error[0].value


def test_backend_not_running(dashboard, monkeypatch):
    def refuse(*args, **kwargs):
        raise requests.ConnectionError

    monkeypatch.setattr(requests, "get", refuse)
    app = dashboard.run()
    assert not app.exception
    assert "Cannot reach" in app.error[0].value


def test_website_text_cannot_inject_markdown(client, saving, dashboard):
    save_policy(client)
    saving.policy_analyses.update_one({}, {"$set": {"summary_simple": "![x](http://evil.example/p.png)"}})
    app = dashboard.run()
    summary = next(m.value for m in app.markdown if m.value.startswith("**Summary:**"))
    assert "![" not in summary and "](" not in summary


# ---------------- Token and slow starts ----------------
TOKEN = "dashboard-test-token-" + "x" * 20


def everything_shown(app):
    return " ".join(str(e.value) for kind in (app.markdown, app.caption, app.error, app.warning, app.info)
                    for e in kind)


def test_sends_the_token_and_never_shows_it(client, saving, dashboard, monkeypatch):
    save_policy(client)
    monkeypatch.setenv("PLAINSIGHT_API_TOKEN", TOKEN)  # read by both the API and the dashboard
    app = dashboard.run()
    assert not app.exception
    assert metrics(app)["Sites Analyzed"] == "1"
    assert TOKEN not in everything_shown(app)


def test_token_can_come_from_streamlit_secrets(client, saving, dashboard, monkeypatch):
    monkeypatch.setenv("PLAINSIGHT_API_TOKEN", TOKEN)
    dashboard.secrets["PLAINSIGHT_API_TOKEN"] = "wrong"  # secrets win over the environment
    app = dashboard.run()
    assert not app.exception
    assert "rejected this dashboard's token" in app.error[0].value
    assert TOKEN not in everything_shown(app)


@pytest.mark.parametrize("status", [502, 503, 504])
def test_backend_starting_up(dashboard, monkeypatch, status):
    def starting(*args, **kwargs):
        response = requests.Response()
        response.status_code = status
        return response

    monkeypatch.setattr(requests, "get", starting)
    assert "starting up" in dashboard.run().warning[0].value


def test_slow_backend(dashboard, monkeypatch):
    def slow(*args, timeout, **kwargs):
        assert timeout[1] >= 60  # long enough for a cold start
        raise requests.ReadTimeout

    monkeypatch.setattr(requests, "get", slow)
    assert "waking up" in dashboard.run().warning[0].value


def test_refuses_to_send_the_token_without_https(dashboard, monkeypatch):
    monkeypatch.setenv("PLAINSIGHT_API_URL", "http://api.test")
    monkeypatch.setattr(requests, "get", lambda *a, **k: pytest.fail("request was sent"))
    app = dashboard.run()
    assert not app.exception
    assert "https" in app.error[0].value
