"""
Aggregates repeated TrainView snapshots into delay-pattern statistics.

This is the "historical analysis" stretch feature: poll the live feed
on an interval, persist snapshots, and answer questions like "which
line is most delay-prone at rush hour?" over the collected window.

Storage is intentionally simple (SQLite) since the interesting part of
this project is the aggregation logic, not the storage engine.
"""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from app.septa_client import TrainPosition

DEFAULT_DB_PATH = Path(__file__).resolve().parent.parent / "data" / "delays.db"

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


def init_db(db_path: Path = DEFAULT_DB_PATH) -> None:
    with _connect(db_path) as conn:
        conn.executescript(SCHEMA)
        conn.commit()


def record_snapshot(
    positions: list[TrainPosition],
    db_path: Path = DEFAULT_DB_PATH,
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

    with _connect(db_path) as conn:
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


def delay_stats_by_line(db_path: Path = DEFAULT_DB_PATH) -> list[LineDelayStats]:
    """Aggregate all recorded snapshots into per-line delay statistics."""
    with _connect(db_path) as conn:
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
