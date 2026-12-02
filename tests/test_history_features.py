"""Tests for alerts, the poller, and the API routes."""

from __future__ import annotations

import pytest
import requests

from app import alerts, poller
from app.alerts import (
    AlertConfig,
    alert_config_from_env,
    dispatch_alerts,
    send_alert,
    topic_for,
)
from app.delay_tracker import (
    AlertTrip,
    history_summary,
    init_db,
    mark_alerted,
    pending_alerts,
)
from app.septa_client import SeptaApiError
from tests.test_delay_tracker import at, make_train, run_trip


@pytest.fixture
def db_path(tmp_path, monkeypatch):
    path = tmp_path / "history.db"
    monkeypatch.setenv("DATABASE_PATH", str(path))
    for name in ("ALERTS_ENABLED", "NTFY_TOPIC_PREFIX", "ENABLE_POLLER"):
        monkeypatch.delenv(name, raising=False)
    init_db(path)
    return path


CONFIG = AlertConfig(topic_prefix="secret", base_url="https://ntfy.example", threshold_minutes=15)


class TestAlertConfig:
    def test_off_by_default(self, db_path):
        assert alert_config_from_env() is None

    def test_needs_a_topic_prefix(self, db_path, monkeypatch):
        monkeypatch.setenv("ALERTS_ENABLED", "true")
        assert alert_config_from_env() is None

    def test_reads_settings_from_environment(self, db_path, monkeypatch):
        monkeypatch.setenv("ALERTS_ENABLED", "true")
        monkeypatch.setenv("NTFY_TOPIC_PREFIX", "mine")
        monkeypatch.setenv("ALERT_THRESHOLD_MINUTES", "20")
        monkeypatch.setenv("NTFY_BASE_URL", "https://ntfy.example/")
        config = alert_config_from_env()
        assert config == AlertConfig("mine", "https://ntfy.example", 20)

    def test_topic_names_are_url_safe(self):
        assert topic_for("Lansdale/Doylestown", "septa-x") == "septa-x-lansdale-doylestown"
        assert topic_for("Chestnut Hill West", "p") == "p-chestnut-hill-west"


class TestSendingAlerts:
    TRIP = AlertTrip(id=1, train_number="6360", line="West Trenton", destination="Center City",
                     current_delay=34)

    def test_posts_a_readable_message_to_the_line_topic(self, monkeypatch):
        calls = []

        class Ok:
            def raise_for_status(self):
                pass

        def fake_post(url, data, headers, timeout):
            calls.append((url, data.decode(), headers))
            return Ok()

        monkeypatch.setattr(alerts.requests, "post", fake_post)
        assert send_alert(self.TRIP, CONFIG) is True

        url, body, headers = calls[0]
        assert url == "https://ntfy.example/secret-west-trenton"
        assert "6360" in body and "34 minutes late" in body and "Center City" in body
        assert headers["Title"] == "West Trenton: delay of 34 min"

    def test_non_ascii_does_not_break_headers(self, monkeypatch):
        trip = AlertTrip(1, "1", "Café Line", None, 20)
        sent = {}

        class Ok:
            def raise_for_status(self):
                pass

        monkeypatch.setattr(
            alerts.requests, "post",
            lambda url, data, headers, timeout: sent.update(headers=headers) or Ok(),
        )
        assert send_alert(trip, CONFIG) is True
        sent["headers"]["Title"].encode("ascii")  # must not raise

    def test_network_failure_returns_false(self, monkeypatch):
        def boom(*args, **kwargs):
            raise requests.ConnectionError("down")

        monkeypatch.setattr(alerts.requests, "post", boom)
        assert send_alert(self.TRIP, CONFIG) is False


class TestDispatch:
    def delayed(self, db_path):
        start = at(2026, 2, 2, 13)
        run_trip(db_path, "6360", "West Trenton", [3, 20], start)
        return start

    def test_sends_once_then_stays_quiet(self, db_path, monkeypatch):
        start = self.delayed(db_path)
        monkeypatch.setattr(alerts, "pending_alerts",
                            lambda threshold: pending_alerts(threshold, db_path, at(2026, 2, 2, 13, 8)))
        monkeypatch.setattr(alerts, "send_alert", lambda trip, config: True)
        monkeypatch.setattr(alerts, "mark_alerted",
                            lambda ids: mark_alerted(ids, db_path))

        assert dispatch_alerts(CONFIG) == 1
        assert dispatch_alerts(CONFIG) == 0

    def test_failed_send_is_retried_next_cycle(self, db_path, monkeypatch):
        self.delayed(db_path)
        monkeypatch.setattr(alerts, "pending_alerts",
                            lambda threshold: pending_alerts(threshold, db_path, at(2026, 2, 2, 13, 8)))
        monkeypatch.setattr(alerts, "send_alert", lambda trip, config: False)
        monkeypatch.setattr(alerts, "mark_alerted",
                            lambda ids: mark_alerted(ids, db_path))

        assert dispatch_alerts(CONFIG) == 0
        assert len(pending_alerts(15, db_path, at(2026, 2, 2, 13, 8))) == 1  # still pending


class TestPoller:
    def test_poll_once_records_readings(self, db_path, monkeypatch):
        monkeypatch.setattr(poller, "fetch_train_positions", lambda: [make_train("1", "A", 3)])
        assert poller.poll_once(retention_days=30) == 1
        assert history_summary(db_path).reading_count == 1

    def test_poll_once_sends_alerts_when_configured(self, db_path, monkeypatch):
        monkeypatch.setattr(poller, "fetch_train_positions", lambda: [make_train("1", "A", 3)])
        seen = []
        monkeypatch.setattr(poller, "dispatch_alerts", lambda config: seen.append(config) or 0)
        poller.poll_once(30, CONFIG)
        assert seen == [CONFIG]

    def test_alert_failure_does_not_stop_recording(self, db_path, monkeypatch):
        monkeypatch.setattr(poller, "fetch_train_positions", lambda: [make_train("1", "A", 3)])

        def boom(config):
            raise RuntimeError("ntfy exploded")

        monkeypatch.setattr(poller, "dispatch_alerts", boom)
        assert poller.poll_once(30, CONFIG) == 1
        assert history_summary(db_path).reading_count == 1

    def test_survives_septa_outage(self, db_path, monkeypatch):
        def boom():
            raise SeptaApiError("down")

        monkeypatch.setattr(poller, "fetch_train_positions", boom)
        assert poller.poll_once(retention_days=30) == 0
        assert history_summary(db_path).reading_count == 0

    def test_survives_unexpected_errors(self, db_path, monkeypatch):
        def boom():
            raise RuntimeError("bug")

        monkeypatch.setattr(poller, "fetch_train_positions", boom)
        assert poller.poll_once(retention_days=30) == 0

    def test_only_one_poller_starts(self, monkeypatch):
        monkeypatch.setattr(poller, "_started", False)
        monkeypatch.setattr(poller, "poll_once", lambda retention_days, alert_config=None: 0)
        assert poller.start_poller(3600, 30) is True
        assert poller.start_poller(3600, 30) is False


class TestRoutes:
    @pytest.fixture
    def client(self, db_path):
        from app.main import create_app

        return create_app().test_client()

    def seed_week(self, db_path, count=10):
        for i in range(count):
            run_trip(db_path, f"T{i}", "Paoli", [2, 4], at(2026, 1, 15, 13))

    def test_healthz(self, client):
        assert client.get("/healthz").get_json() == {"status": "ok"}

    def test_history_empty(self, client):
        assert client.get("/api/history").get_json()["trip_count"] == 0

    def test_lines_and_stats(self, client, db_path):
        self.seed_week(db_path)
        assert client.get("/api/lines").get_json() == ["Paoli"]
        (line,) = client.get("/api/delays/by-line").get_json()
        assert line["line"] == "Paoli" and line["trip_count"] == 10
        (hour,) = client.get("/api/delays/by-hour").get_json()
        assert hour["hour"] == 8

    def test_reliability_with_enough_data(self, client, db_path):
        self.seed_week(db_path)
        data = client.get("/api/reliability?line=Paoli&day_type=weekday&hour=8").get_json()
        assert data["enough_data"] is True
        assert data["on_time_rate"] == 1.0

    def test_reliability_without_enough_data(self, client):
        data = client.get("/api/reliability?line=Paoli&day_type=weekday&hour=8").get_json()
        assert data["enough_data"] is False

    @pytest.mark.parametrize(
        "query",
        [
            "day_type=weekday&hour=8",                       # no line
            "line=Paoli&day_type=weekday&hour=abc",          # hour not a number
            "line=Paoli&day_type=weekday&hour=30",           # hour out of range
            "line=Paoli&day_type=someday&hour=8",            # bad day type
        ],
    )
    def test_reliability_rejects_bad_input(self, client, query):
        response = client.get(f"/api/reliability?{query}")
        assert response.status_code == 400
        assert "error" in response.get_json()

    def test_alerts_disabled_by_default(self, client):
        assert client.get("/api/alerts").get_json() == {"enabled": False, "topics": []}

    def test_alerts_list_topics_when_enabled(self, client, db_path, monkeypatch):
        self.seed_week(db_path)
        monkeypatch.setenv("ALERTS_ENABLED", "true")
        monkeypatch.setenv("NTFY_TOPIC_PREFIX", "secret")
        data = client.get("/api/alerts").get_json()
        assert data["enabled"] is True
        assert data["threshold_minutes"] == 15
        assert data["topics"][0]["topic"] == "secret-paoli"
        assert data["topics"][0]["subscribe_url"] == "https://ntfy.sh/secret-paoli"

    def test_dashboard_has_all_tabs(self, client):
        page = client.get("/").data
        for label in (b"Live map", b"Delay history", b"Plan a trip", b"Alerts"):
            assert label in page
