"""Tests for hourly stats, retention, the poller, and the new API routes."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from app import poller
from app.delay_tracker import (
    delay_stats_by_hour,
    history_summary,
    init_db,
    prune_old_snapshots,
    record_snapshot,
)
from app.septa_client import SeptaApiError
from tests.test_delay_tracker import make_train


@pytest.fixture
def db_path(tmp_path, monkeypatch):
    path = tmp_path / "history.db"
    monkeypatch.setenv("DATABASE_PATH", str(path))
    init_db(path)
    return path


def at(year, month, day, hour):
    return datetime(year, month, day, hour, 0, tzinfo=timezone.utc)


class TestDelayByHour:
    def test_groups_by_philadelphia_hour_in_winter(self, db_path):
        # January: Philadelphia is UTC-5, so 13:00 UTC is 8 AM local.
        record_snapshot([make_train("1", "Paoli", 10)], db_path, at(2026, 1, 15, 13))
        record_snapshot([make_train("2", "Paoli", 0)], db_path, at(2026, 1, 15, 13))

        (row,) = delay_stats_by_hour(db_path)
        assert row.hour == 8
        assert row.sample_count == 2
        assert row.average_late_minutes == 5.0
        assert row.on_time_rate == 0.5

    def test_daylight_saving_shifts_the_local_hour(self, db_path):
        # July: Philadelphia is UTC-4, so the same 13:00 UTC is 9 AM local.
        record_snapshot([make_train("1", "Paoli", 4)], db_path, at(2026, 7, 15, 13))

        (row,) = delay_stats_by_hour(db_path)
        assert row.hour == 9

    def test_same_local_hour_across_seasons_is_merged(self, db_path):
        record_snapshot([make_train("1", "Paoli", 2)], db_path, at(2026, 1, 15, 13))  # 8 AM EST
        record_snapshot([make_train("2", "Paoli", 6)], db_path, at(2026, 7, 15, 12))  # 8 AM EDT

        (row,) = delay_stats_by_hour(db_path)
        assert row.hour == 8
        assert row.average_late_minutes == 4.0

    def test_empty_database_returns_empty_list(self, db_path):
        assert delay_stats_by_hour(db_path) == []


class TestHistoryAndRetention:
    def test_summary_reports_count_and_range(self, db_path):
        record_snapshot([make_train("1", "A", 1)], db_path, at(2026, 3, 1, 10))
        record_snapshot([make_train("2", "A", 1)], db_path, at(2026, 3, 2, 10))

        summary = history_summary(db_path)
        assert summary.sample_count == 2
        assert summary.first_captured_at.startswith("2026-03-01")
        assert summary.last_captured_at.startswith("2026-03-02")

    def test_summary_of_empty_database(self, db_path):
        summary = history_summary(db_path)
        assert summary.sample_count == 0
        assert summary.first_captured_at is None

    def test_prune_removes_only_old_rows(self, db_path):
        now = at(2026, 3, 31, 12)
        record_snapshot([make_train("1", "A", 1)], db_path, now - timedelta(days=40))
        record_snapshot([make_train("2", "A", 1)], db_path, now - timedelta(days=5))

        assert prune_old_snapshots(30, db_path, now) == 1
        assert history_summary(db_path).sample_count == 1


class TestPoller:
    def test_poll_once_records_readings(self, db_path, monkeypatch):
        monkeypatch.setattr(poller, "fetch_train_positions", lambda: [make_train("1", "A", 3)])
        assert poller.poll_once(retention_days=30) == 1
        assert history_summary(db_path).sample_count == 1

    def test_poll_once_survives_septa_outage(self, db_path, monkeypatch):
        def boom():
            raise SeptaApiError("down")

        monkeypatch.setattr(poller, "fetch_train_positions", boom)
        assert poller.poll_once(retention_days=30) == 0
        assert history_summary(db_path).sample_count == 0

    def test_poll_once_survives_unexpected_errors(self, db_path, monkeypatch):
        def boom():
            raise RuntimeError("bug")

        monkeypatch.setattr(poller, "fetch_train_positions", boom)
        assert poller.poll_once(retention_days=30) == 0

    def test_only_one_poller_starts(self, monkeypatch):
        monkeypatch.setattr(poller, "_started", False)
        monkeypatch.setattr(poller, "poll_once", lambda retention_days: 0)
        assert poller.start_poller(3600, 30) is True
        assert poller.start_poller(3600, 30) is False


class TestRoutes:
    @pytest.fixture
    def client(self, db_path, monkeypatch):
        monkeypatch.delenv("ENABLE_POLLER", raising=False)
        from app.main import create_app

        return create_app().test_client()

    def test_healthz(self, client):
        assert client.get("/healthz").get_json() == {"status": "ok"}

    def test_history_empty(self, client):
        assert client.get("/api/history").get_json()["sample_count"] == 0

    def test_by_hour_returns_recorded_data(self, client, db_path):
        record_snapshot([make_train("1", "Paoli", 6)], db_path, at(2026, 1, 15, 13))
        (row,) = client.get("/api/delays/by-hour").get_json()
        assert row["hour"] == 8
        assert row["average_late_minutes"] == 6.0

    def test_dashboard_has_history_tab(self, client):
        assert b"Delay history" in client.get("/").data
