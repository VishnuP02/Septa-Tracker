"""Unit tests for app.delay_tracker (uses a temp SQLite DB per test)."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import pytest

from app.delay_tracker import (
    delay_stats_by_line,
    init_db,
    record_snapshot,
)
from app.septa_client import TrainPosition


def make_train(train_number, line, late_minutes):
    return TrainPosition(
        train_number=train_number,
        line=line,
        consist="1",
        heading="0",
        late_minutes=late_minutes,
        source_station="A",
        destination="B",
        latitude=0.0,
        longitude=0.0,
        next_station="C",
        service="LOCAL",
    )


@pytest.fixture
def db_path(tmp_path: Path) -> Path:
    path = tmp_path / "test_delays.db"
    init_db(path)
    return path


def test_record_snapshot_writes_all_rows(db_path):
    trains = [
        make_train("1", "West Trenton", 5),
        make_train("2", "Airport", 0),
    ]
    written = record_snapshot(trains, db_path=db_path)
    assert written == 2


def test_delay_stats_by_line_aggregates_correctly(db_path):
    snapshot_1 = [
        make_train("1", "West Trenton", 5),
        make_train("2", "West Trenton", 15),
        make_train("3", "Airport", 0),
    ]
    snapshot_2 = [
        make_train("1", "West Trenton", 10),
        make_train("3", "Airport", 0),
    ]
    record_snapshot(snapshot_1, db_path=db_path, captured_at=datetime.now(timezone.utc))
    record_snapshot(snapshot_2, db_path=db_path, captured_at=datetime.now(timezone.utc))

    stats = delay_stats_by_line(db_path=db_path)
    by_line = {s.line: s for s in stats}

    west_trenton = by_line["West Trenton"]
    assert west_trenton.sample_count == 3
    assert west_trenton.average_late_minutes == pytest.approx(10.0)
    assert west_trenton.max_late_minutes == 15
    assert west_trenton.on_time_rate == 0.0  # none of the 3 samples were <= 0

    airport = by_line["Airport"]
    assert airport.sample_count == 2
    assert airport.average_late_minutes == 0.0
    assert airport.on_time_rate == 1.0

    # Results are ordered worst-average-delay first
    assert stats[0].line == "West Trenton"


def test_delay_stats_by_line_empty_db_returns_empty_list(db_path):
    assert delay_stats_by_line(db_path=db_path) == []


def test_record_snapshot_excludes_no_data_sentinel_records(db_path):
    """
    Trains with SEPTA's 999 'no data' sentinel must not be persisted --
    otherwise they'd silently inflate average/max delay stats with a fake
    999-minute delay. Regression test for the live-QA bug on trains
    #810/#805 showing '999 min late'.
    """
    trains = [
        make_train("1", "West Trenton", 5),
        make_train("810", "Chestnut Hill West", 999),  # sentinel, should be dropped
    ]
    written = record_snapshot(trains, db_path=db_path)

    assert written == 1  # only the real record was written

    stats = delay_stats_by_line(db_path=db_path)
    lines = {s.line for s in stats}
    assert "Chestnut Hill West" not in lines
    assert by_line_stat(stats, "West Trenton").average_late_minutes == 5.0


def by_line_stat(stats, line):
    return next(s for s in stats if s.line == line)
