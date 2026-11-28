"""
Aggregates repeated TrainView snapshots into delay-pattern statistics.

This is the "historical analysis" stretch feature: poll the live feed
on an interval, persist snapshots, and answer questions like "which
line is most delay-prone at rush hour?" over the collected window.

Storage is intentionally simple (SQLite) since the interesting part of
this project is the aggregation logic, not the storage engine.
"""

from __future__ import annotations

import os
import sqlite3
from collections import defaultdict
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from app.septa_client import TrainPosition

DEFAULT_DB_PATH = Path(__file__).resolve().parent.parent / "data" / "delays.db"
LOCAL_TZ = ZoneInfo("America/New_York")


def get_db_path() -> Path:
    """DATABASE_PATH lets a deployment point at a persistent volume."""
    return Path(os.environ.get("DATABASE_PATH", DEFAULT_DB_PATH))

SCHEMA = """
CREATE TABLE IF NOT EXISTS train_snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    captured_at TEXT NOT NULL,
    train_number TEXT NOT NULL,
    line TEXT NOT NULL,
    late_minutes INTEGER NOT NULL,
    next_station TEXT
);
CREATE INDEX IF NOT EXISTS idx_snapshots_line ON train_snapshots(line);
CREATE INDEX IF NOT EXISTS idx_snapshots_captured_at ON train_snapshots(captured_at);
"""


@dataclass(frozen=True)
class LineDelayStats:
    line: str
    sample_count: int
    average_late_minutes: float
    max_late_minutes: int
    on_time_rate: float  # fraction of samples with late_minutes <= 0


@contextmanager
def _connect(db_path: Path):
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    try:
        yield conn
    finally:
        conn.close()


def init_db(db_path: Path | None = None) -> None:
    with _connect(db_path or get_db_path()) as conn:
        conn.executescript(SCHEMA)
        conn.commit()


def record_snapshot(
    positions: list[TrainPosition],
    db_path: Path | None = None,
    captured_at: datetime | None = None,
) -> int:
    """
    Persist one polling snapshot. Returns number of rows written.

    Records with no real delay data (SEPTA's 999 sentinel -- see
    TrainPosition.has_delay_data) are skipped entirely rather than stored,
    since including them would silently wreck the average/max delay stats.
    """
    captured_at = captured_at or datetime.now(timezone.utc)
    timestamp = captured_at.isoformat()

    valid_positions = [p for p in positions if p.has_delay_data]

    with _connect(db_path or get_db_path()) as conn:
        conn.executemany(
            """
            INSERT INTO train_snapshots
                (captured_at, train_number, line, late_minutes, next_station)
            VALUES (?, ?, ?, ?, ?)
            """,
            [
                (timestamp, p.train_number, p.line, p.late_minutes, p.next_station)
                for p in valid_positions
            ],
        )
        conn.commit()
        return len(valid_positions)


def delay_stats_by_line(db_path: Path | None = None) -> list[LineDelayStats]:
    """Aggregate all recorded snapshots into per-line delay statistics."""
    with _connect(db_path or get_db_path()) as conn:
        rows = conn.execute(
            """
            SELECT
                line,
                COUNT(*) AS sample_count,
                AVG(late_minutes) AS avg_late,
                MAX(late_minutes) AS max_late,
                SUM(CASE WHEN late_minutes <= 0 THEN 1 ELSE 0 END) AS on_time_count
            FROM train_snapshots
            GROUP BY line
            ORDER BY avg_late DESC
            """
        ).fetchall()

    stats = []
    for line, sample_count, avg_late, max_late, on_time_count in rows:
        on_time_rate = (on_time_count / sample_count) if sample_count else 0.0
        stats.append(
            LineDelayStats(
                line=line,
                sample_count=sample_count,
                average_late_minutes=round(avg_late or 0.0, 2),
                max_late_minutes=int(max_late or 0),
                on_time_rate=round(on_time_rate, 3),
            )
        )
    return stats


@dataclass(frozen=True)
class HourDelayStats:
    hour: int  # 0-23, Philadelphia local time
    sample_count: int
    average_late_minutes: float
    on_time_rate: float


@dataclass(frozen=True)
class HistorySummary:
    sample_count: int
    first_captured_at: str | None
    last_captured_at: str | None


def delay_stats_by_hour(db_path: Path | None = None) -> list[HourDelayStats]:
    """
    Average delay by hour of day in Philadelphia local time.

    SQL groups readings into UTC hour buckets (cheap, bounded by retention);
    the buckets are then mapped to local hours in Python so daylight saving
    time is handled by zoneinfo instead of by hand.
    """
    with _connect(db_path or get_db_path()) as conn:
        rows = conn.execute(
            """
            SELECT
                substr(captured_at, 1, 13) AS utc_hour,
                COUNT(*),
                SUM(late_minutes),
                SUM(CASE WHEN late_minutes <= 0 THEN 1 ELSE 0 END)
            FROM train_snapshots
            GROUP BY utc_hour
            """
        ).fetchall()

    totals = defaultdict(lambda: [0, 0, 0])  # count, late_sum, on_time
    for utc_hour, count, late_sum, on_time in rows:
        bucket = datetime.fromisoformat(utc_hour + ":00:00").replace(tzinfo=timezone.utc)
        local_hour = bucket.astimezone(LOCAL_TZ).hour
        totals[local_hour][0] += count
        totals[local_hour][1] += late_sum or 0
        totals[local_hour][2] += on_time or 0

    return [
        HourDelayStats(
            hour=hour,
            sample_count=count,
            average_late_minutes=round(late_sum / count, 2),
            on_time_rate=round(on_time / count, 3),
        )
        for hour, (count, late_sum, on_time) in sorted(totals.items())
    ]


def history_summary(db_path: Path | None = None) -> HistorySummary:
    with _connect(db_path or get_db_path()) as conn:
        count, first, last = conn.execute(
            "SELECT COUNT(*), MIN(captured_at), MAX(captured_at) FROM train_snapshots"
        ).fetchone()
    return HistorySummary(sample_count=count, first_captured_at=first, last_captured_at=last)


def prune_old_snapshots(
    retention_days: int,
    db_path: Path | None = None,
    now: datetime | None = None,
) -> int:
    """Delete readings older than retention_days so the database stays bounded."""
    cutoff = ((now or datetime.now(timezone.utc)) - timedelta(days=retention_days)).isoformat()
    with _connect(db_path or get_db_path()) as conn:
        cursor = conn.execute("DELETE FROM train_snapshots WHERE captured_at < ?", (cutoff,))
        conn.commit()
        return cursor.rowcount
