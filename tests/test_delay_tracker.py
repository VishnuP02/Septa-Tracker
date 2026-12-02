"""Tests for per-trip recording and statistics (temp SQLite DB per test)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from app.delay_tracker import (
    history_summary,
    init_db,
    list_lines,
    mark_alerted,
    pending_alerts,
    prune_old_data,
    record_snapshot,
    reliability,
    trip_stats_by_hour,
    trip_stats_by_line,
)
from app.septa_client import TrainPosition


def make_train(train_number, line, late_minutes, destination="B"):
    return TrainPosition(
        train_number=train_number,
        line=line,
        consist="1",
        heading="0",
        late_minutes=late_minutes,
        source_station="A",
        destination=destination,
        latitude=0.0,
        longitude=0.0,
        next_station="C",
        service="LOCAL",
    )


def at(year, month, day, hour, minute=0):
    return datetime(year, month, day, hour, minute, tzinfo=timezone.utc)


def run_trip(db_path, train, line, delays, start, step=5):
    """Record one trip: one reading every `step` minutes with the given delays."""
    for i, late in enumerate(delays):
        record_snapshot(
            [make_train(train, line, late)], db_path, start + timedelta(minutes=step * i)
        )


@pytest.fixture
def db_path(tmp_path: Path, monkeypatch) -> Path:
    path = tmp_path / "test_delays.db"
    monkeypatch.setenv("DATABASE_PATH", str(path))
    init_db(path)
    return path


LATER = at(2026, 3, 1, 0)  # "now" for stats, well after the trips below finished


class TestRecording:
    def test_returns_number_of_readings_written(self, db_path):
        trains = [make_train("1", "West Trenton", 5), make_train("2", "Airport", 0)]
        assert record_snapshot(trains, db_path, at(2026, 2, 2, 13)) == 2

    def test_sentinel_records_are_dropped(self, db_path):
        """SEPTA's 999 'no data' value must never become a fake 999-minute delay."""
        trains = [make_train("1", "West Trenton", 5), make_train("810", "Chestnut Hill West", 999)]
        assert record_snapshot(trains, db_path, at(2026, 2, 2, 13)) == 1
        assert list_lines(db_path) == ["West Trenton"]

    def test_readings_of_one_train_become_one_trip(self, db_path):
        run_trip(db_path, "6360", "West Trenton", [2, 9, 20, 14], at(2026, 2, 2, 13))
        assert history_summary(db_path).trip_count == 1
        (stats,) = trip_stats_by_line(db_path, LATER)
        assert stats.trip_count == 1
        assert stats.average_final_delay == 14      # last delay seen, not the average
        assert stats.worst_delay == 20              # worst moment of the trip

    def test_long_gap_starts_a_new_trip(self, db_path):
        run_trip(db_path, "6360", "West Trenton", [1, 1], at(2026, 2, 2, 13))
        run_trip(db_path, "6360", "West Trenton", [1, 1], at(2026, 2, 2, 18))  # 5 hours later
        assert history_summary(db_path).trip_count == 2

    def test_different_trains_are_different_trips(self, db_path):
        record_snapshot(
            [make_train("1", "A", 1), make_train("2", "A", 1)], db_path, at(2026, 2, 2, 13)
        )
        assert history_summary(db_path).trip_count == 2


class TestTripStats:
    def test_unfinished_and_one_off_trips_are_ignored(self, db_path):
        run_trip(db_path, "1", "A", [3], at(2026, 2, 2, 13))            # seen once only
        run_trip(db_path, "2", "A", [3, 3], at(2026, 2, 2, 13))         # finished, counts
        now = at(2026, 2, 2, 13, 12)                                     # trip 2 still running
        assert trip_stats_by_line(db_path, now) == []
        assert trip_stats_by_line(db_path, LATER)[0].trip_count == 1

    def test_line_stats_use_finishing_delay(self, db_path):
        run_trip(db_path, "1", "Paoli", [0, 0], at(2026, 2, 2, 13))     # on time
        run_trip(db_path, "2", "Paoli", [3, 5], at(2026, 2, 2, 14))     # 5 min: still on time
        run_trip(db_path, "3", "Paoli", [10, 8], at(2026, 2, 2, 15))    # 8 min: late
        run_trip(db_path, "4", "Paoli", [20, 18], at(2026, 2, 2, 16))   # 18 min: severe
        run_trip(db_path, "5", "Airport", [0, 0], at(2026, 2, 2, 13))

        stats = {s.line: s for s in trip_stats_by_line(db_path, LATER)}
        paoli = stats["Paoli"]
        assert paoli.trip_count == 4
        assert paoli.on_time_rate == 0.5
        assert paoli.severe_rate == 0.25
        assert paoli.average_final_delay == pytest.approx((0 + 5 + 8 + 18) / 4)
        assert paoli.worst_delay == 20
        assert stats["Airport"].on_time_rate == 1.0
        assert trip_stats_by_line(db_path, LATER)[0].line == "Paoli"  # least reliable first

    def test_empty_database(self, db_path):
        assert trip_stats_by_line(db_path, LATER) == []
        assert trip_stats_by_hour(db_path, LATER) == []

    def test_hour_uses_philadelphia_time_and_respects_dst(self, db_path):
        # 13:00 UTC is 8 AM in January (UTC-5) but 9 AM in July (UTC-4).
        run_trip(db_path, "1", "A", [2, 2], at(2026, 1, 15, 13))
        run_trip(db_path, "2", "A", [4, 4], at(2026, 7, 15, 13))
        hours = {h.hour: h for h in trip_stats_by_hour(db_path, at(2026, 8, 1, 0))}
        assert set(hours) == {8, 9}

    def test_same_local_hour_across_seasons_is_merged(self, db_path):
        run_trip(db_path, "1", "A", [2, 2], at(2026, 1, 15, 13))   # 8 AM EST
        run_trip(db_path, "2", "A", [6, 6], at(2026, 7, 15, 12))   # 8 AM EDT
        (hour,) = trip_stats_by_hour(db_path, at(2026, 8, 1, 0))
        assert hour.hour == 8
        assert hour.trip_count == 2
        assert hour.average_final_delay == 4.0
        assert hour.on_time_rate == 0.5


class TestReliability:
    def seed(self, db_path, delays, day=(2026, 1, 15), hour_utc=13, line="Paoli"):
        for i, late in enumerate(delays):
            run_trip(db_path, f"T{i}", line, [late, late], at(*day, hour_utc))

    def test_not_enough_data(self, db_path):
        self.seed(db_path, [0] * 9)
        result = reliability("Paoli", "weekday", 8, db_path, LATER)
        assert result.enough_data is False
        assert result.trip_count == 9
        assert result.on_time_rate is None

    def test_enough_data_reports_rates_and_plan_for_minutes(self, db_path):
        # 10 trips: 6 on time, 4 late; sorted delays -> 80th percentile is the 8th value.
        self.seed(db_path, [0, 0, 1, 2, 3, 4, 7, 9, 12, 20])
        result = reliability("Paoli", "weekday", 8, db_path, LATER)
        assert result.enough_data is True
        assert result.trip_count == 10
        assert result.on_time_rate == 0.6
        assert result.late_rate == 0.4
        assert result.severe_rate == 0.1
        assert result.plan_for_minutes == 9
        assert result.first_trip_date == "2026-01-15"

    def test_weekend_and_weekday_are_separate(self, db_path):
        self.seed(db_path, [0] * 10)                              # Thursday
        assert reliability("Paoli", "weekday", 8, db_path, LATER).enough_data is True
        assert reliability("Paoli", "weekend", 8, db_path, LATER).trip_count == 0

    def test_other_lines_and_hours_do_not_leak_in(self, db_path):
        self.seed(db_path, [0] * 10)
        assert reliability("Airport", "weekday", 8, db_path, LATER).trip_count == 0
        assert reliability("Paoli", "weekday", 9, db_path, LATER).trip_count == 0

    @pytest.mark.parametrize("day_type,hour", [("monday", 8), ("weekday", 24), ("weekday", -1)])
    def test_rejects_bad_input(self, db_path, day_type, hour):
        with pytest.raises(ValueError):
            reliability("Paoli", day_type, hour, db_path, LATER)


class TestRetentionAndAlertsData:
    def test_summary(self, db_path):
        run_trip(db_path, "1", "A", [1, 1], at(2026, 3, 1, 10))
        summary = history_summary(db_path)
        assert summary.trip_count == 1
        assert summary.reading_count == 2
        assert summary.first_captured_at.startswith("2026-03-01")

    def test_summary_of_empty_database(self, db_path):
        summary = history_summary(db_path)
        assert (summary.trip_count, summary.reading_count) == (0, 0)
        assert summary.first_captured_at is None

    def test_prune_removes_old_readings_and_trips_only(self, db_path):
        now = at(2026, 3, 31, 12)
        run_trip(db_path, "old", "A", [1, 1], now - timedelta(days=40))
        run_trip(db_path, "new", "A", [1, 1], now - timedelta(days=5))
        # The old trip's 2 readings and its 1 trip row are removed.
        assert prune_old_data(30, db_path, now) == 3
        summary = history_summary(db_path)
        assert summary.trip_count == 1
        assert summary.reading_count == 2

    def test_pending_alerts_fire_once_per_trip(self, db_path):
        start = at(2026, 2, 2, 13)
        run_trip(db_path, "6360", "West Trenton", [3, 16, 20], start)
        now = start + timedelta(minutes=12)

        (alert,) = pending_alerts(15, db_path, now)
        assert (alert.train_number, alert.line, alert.current_delay) == ("6360", "West Trenton", 20)

        mark_alerted([alert.id], db_path)
        assert pending_alerts(15, db_path, now) == []

    def test_pending_alerts_ignore_small_delays_and_stale_trips(self, db_path):
        start = at(2026, 2, 2, 13)
        run_trip(db_path, "1", "A", [3, 4], start)                      # not late enough
        run_trip(db_path, "2", "A", [30, 30], start)                    # late, but long gone
        assert pending_alerts(15, db_path, start + timedelta(hours=3)) == []
