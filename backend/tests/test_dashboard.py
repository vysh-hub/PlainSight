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
    def get(url, params=None, timeout=None):
        answer = client.get(url.removeprefix("http://api.test"), params=params)
        response = requests.Response()
        response.status_code, response._content = answer.status_code, answer.content
        return response

    monkeypatch.setenv("PLAINSIGHT_API_URL", "http://api.test")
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
