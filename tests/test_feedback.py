"""Tests of the feedback form and the forwarding job."""

from __future__ import annotations

import psycopg
import pytest

from app import feedback
from neckar.jobs import notify
from test_pipeline import database, needs_db  # noqa: F401  (fixture)


def test_validation_messages():
    assert feedback.validate(None, "Pegel falsch", None) is not None
    assert feedback.validate("other", "  ", None) is not None
    assert feedback.validate("other", "x" * (feedback.MAX_COMMENT + 1), None) is not None
    assert feedback.validate("other", "Pegel falsch", "keine-mail") is not None
    assert feedback.validate("forecast_wrong", "Pegel falsch", "") is None
    assert feedback.validate("forecast_wrong", "Pegel falsch", "ruderer@example.org") is None


def test_honeypot_is_acknowledged_but_not_saved(monkeypatch):
    monkeypatch.setenv("NECKAR_DB_HOST", "unreachable.invalid")
    result = feedback.submit("other", "Kaufen Sie jetzt", None, "http://spam", "1.2.3.4", {})
    assert result.ok  # no database call was made, otherwise this would fail


def test_client_hash_is_salted(monkeypatch):
    monkeypatch.setenv("NECKAR_FEEDBACK_SALT", "a")
    first = feedback.client_hash("1.2.3.4")
    monkeypatch.setenv("NECKAR_FEEDBACK_SALT", "b")
    assert feedback.client_hash("1.2.3.4") != first and "1.2.3.4" not in first


def _use_dashboard_user(monkeypatch, database):
    target = database["dashboard"]
    for key, value in {"HOST": target.host, "PORT": str(target.port), "NAME": target.dbname,
                       "USER": target.user, "PASSWORD": target.password}.items():
        monkeypatch.setenv(f"NECKAR_DB_{key}", value)


@needs_db
def test_submit_saves_and_limits_per_client(database, monkeypatch):
    _use_dashboard_user(monkeypatch, database)
    context = {"observed_cm": 115.0}
    results = [feedback.submit("forecast_wrong", f"Meldung {i}", "a@b.de", "", "1.2.3.4", context) for i in range(6)]
    other_client = feedback.submit("other", "Andere Person", None, "", "5.6.7.8", None)
    assert [r.ok for r in results] == [True] * 5 + [False]
    assert other_client.ok
    with psycopg.connect(database["admin"].conninfo()) as conn:
        rows = conn.execute("SELECT category, contact_email, context, client_hash FROM ops.feedback ORDER BY feedback_id").fetchall()
    assert len(rows) == 6
    assert rows[0][:3] == ("forecast_wrong", "a@b.de", {"observed_cm": 115.0})
    assert rows[5][1] is None and rows[0][3] != rows[5][3]


@needs_db
def test_notify_forwards_without_email(database, monkeypatch):
    with psycopg.connect(database["pipeline"].conninfo()) as conn:
        conn.execute(
            "INSERT INTO ops.feedback (category, comment, contact_email, context) VALUES "
            "('forecast_wrong', 'Am Steg deutlich niedriger', 'geheim@example.org', '{\"observed_cm\": 115}')"
        )
        conn.commit()

        monkeypatch.delenv("NECKAR_GITHUB_TOKEN", raising=False)
        assert notify.run(conn, poster=lambda *a: pytest.fail("must not post without a token")) == 0

        sent = []
        monkeypatch.setenv("NECKAR_GITHUB_REPO", "team/repo")
        monkeypatch.setenv("NECKAR_GITHUB_TOKEN", "t")
        assert notify.run(conn, poster=lambda repo, token, issue: sent.append(issue) or "https://github.com/x/1") == 1
        assert notify.run(conn, poster=lambda *a: pytest.fail("already forwarded")) == 0
        notified = conn.execute("SELECT notified_at IS NOT NULL FROM ops.feedback").fetchone()[0]
    assert notified
    assert "Am Steg deutlich niedriger" in sent[0]["body"] and "geheim@example.org" not in sent[0]["body"]
    assert sent[0]["title"].startswith("Feedback: Vorhersage stimmt nicht")


def test_dashboard_layout_builds():
    """Importing the app builds the whole layout: invalid component arguments fail here, not on the server."""
    import app.main

    assert app.main.app.layout is not None
