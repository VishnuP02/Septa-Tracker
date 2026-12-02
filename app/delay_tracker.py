"""
Records live readings and turns them into per-trip reliability statistics.

A *trip* is one run of one train: consecutive readings of the same train number,
ended when the train has not been seen for TRIP_GAP. Statistics are computed per
trip (using the last delay reported before the train left the feed), not per
reading, so a train stuck late for an hour counts once instead of a dozen times.

Limits worth knowing: the feed reports how late a train is at its current
position, so the "final" delay is the last one observed, which is a close proxy
for arrival lateness but not an official on-time-performance figure.
"""

from __future__ import annotations

import math
import os
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from app.septa_client import TrainPosition

DEFAULT_DB_PATH = Path(__file__).resolve().parent.parent / "data" / "delays.db"
LOCAL_TZ = ZoneInfo("America/New_York")

TRIP_GAP = timedelta(hours=2)       # unseen this long -> the next sighting is a new trip
COMPLETE_AFTER = timedelta(minutes=15)  # a trip is "finished" once unseen this long
MIN_READINGS = 2                    # ignore one-off blips when computing stats
ON_TIME_MINUTES = 6                 # finished under this many minutes late = on time
SEVERE_MINUTES = 15
MIN_TRIPS_FOR_ADVICE = 10           # below this the planner says "not enough data"

SCHEMA = """
CREATE TABLE IF NOT EXISTS train_snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    captured_at TEXT NOT NULL,
    train_number TEXT NOT NULL,
    line TEXT NOT NULL,
    late_minutes INTEGER NOT NULL,
    next_station TEXT
);
CREATE INDEX IF NOT EXISTS idx_snapshots_captured_at ON train_snapshots(captured_at);

CREATE TABLE IF NOT EXISTS trips (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    train_number TEXT NOT NULL,
    line TEXT NOT NULL,
    destination TEXT,
    first_seen TEXT NOT NULL,
    last_seen TEXT NOT NULL,
    local_hour INTEGER NOT NULL,
    local_weekday INTEGER NOT NULL,   -- 0 = Monday ... 6 = Sunday, Philadelphia time
    readings INTEGER NOT NULL DEFAULT 1,
    max_late INTEGER NOT NULL,
    final_late INTEGER NOT NULL,
    alerted INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_trips_train ON trips(train_number, last_seen);
CREATE INDEX IF NOT EXISTS idx_trips_line ON trips(line);
"""


def get_db_path() -> Path:
    """DATABASE_PATH lets a deployment point at a persistent volume."""
    return Path(os.environ.get("DATABASE_PATH", DEFAULT_DB_PATH))


@dataclass(frozen=True)
class LineTripStats:
    line: str
    trip_count: int
    average_final_delay: float
    worst_delay: int
    on_time_rate: float   # fraction of trips that finished under ON_TIME_MINUTES late
    severe_rate: float    # fraction that finished SEVERE_MINUTES or more late


@dataclass(frozen=True)
class HourTripStats:
    hour: int  # 0-23, Philadelphia local time, when the trip first appeared
    trip_count: int
    average_final_delay: float
    on_time_rate: float


@dataclass(frozen=True)
class Reliability:
    line: str
    day_type: str
    hour: int
    trip_count: int
    enough_data: bool
    on_time_rate: float | None
    late_rate: float | None       # finished ON_TIME_MINUTES or more late
    severe_rate: float | None
    plan_for_minutes: int | None  # 4 in 5 trips were no later than this
    first_trip_date: str | None


@dataclass(frozen=True)
class HistorySummary:
    trip_count: int
    reading_count: int
    first_captured_at: str | None
    last_captured_at: str | None


@dataclass(frozen=True)
class AlertTrip:
    id: int
    train_number: str
    line: str
    destination: str | None
    current_delay: int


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


def _now() -> datetime:
    return datetime.now(timezone.utc)


def record_snapshot(
    positions: list[TrainPosition],
    db_path: Path | None = None,
    captured_at: datetime | None = None,
) -> int:
    """
    Persist one polling snapshot and fold it into the trips table.
    Returns the number of readings written.

    Records with no real delay data (SEPTA's 999 sentinel, see
    TrainPosition.has_delay_data) are skipped entirely: including them would
    silently wreck every delay statistic.
    """
    captured_at = captured_at or _now()
    timestamp = captured_at.isoformat()
    local = captured_at.astimezone(LOCAL_TZ)

    valid = [p for p in positions if p.has_delay_data]

    with _connect(db_path or get_db_path()) as conn:
        conn.executemany(
            """
            INSERT INTO train_snapshots
                (captured_at, train_number, line, late_minutes, next_station)
            VALUES (?, ?, ?, ?, ?)
            """,
            [(timestamp, p.train_number, p.line, p.late_minutes, p.next_station) for p in valid],
        )

        for p in valid:
            row = conn.execute(
                "SELECT id, last_seen FROM trips WHERE train_number = ? "
                "ORDER BY last_seen DESC LIMIT 1",
                (p.train_number,),
            ).fetchone()

            same_trip = row is not None and abs(
                captured_at - datetime.fromisoformat(row[1])
            ) <= TRIP_GAP

            if same_trip:
                conn.execute(
                    """
                    UPDATE trips
                    SET last_seen = MAX(last_seen, ?), readings = readings + 1,
                        max_late = MAX(max_late, ?), final_late = ?, destination = ?
                    WHERE id = ?
                    """,
                    (timestamp, p.late_minutes, p.late_minutes, p.destination, row[0]),
                )
            else:
                conn.execute(
                    """
                    INSERT INTO trips
                        (train_number, line, destination, first_seen, last_seen,
                         local_hour, local_weekday, max_late, final_late)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        p.train_number, p.line, p.destination, timestamp, timestamp,
                        local.hour, local.weekday(), p.late_minutes, p.late_minutes,
                    ),
                )
        conn.commit()
    return len(valid)


def _finished_filter(now: datetime) -> tuple[str, tuple]:
    cutoff = (now - COMPLETE_AFTER).isoformat()
    return "readings >= ? AND last_seen <= ?", (MIN_READINGS, cutoff)


def trip_stats_by_line(
    db_path: Path | None = None, now: datetime | None = None
) -> list[LineTripStats]:
    """Per-line reliability over finished trips, least reliable first."""
    where, args = _finished_filter(now or _now())
    with _connect(db_path or get_db_path()) as conn:
        rows = conn.execute(
            f"""
            SELECT line, COUNT(*), AVG(final_late), MAX(max_late),
                   SUM(CASE WHEN final_late < {ON_TIME_MINUTES} THEN 1 ELSE 0 END),
                   SUM(CASE WHEN final_late >= {SEVERE_MINUTES} THEN 1 ELSE 0 END)
            FROM trips WHERE {where}
            GROUP BY line
            ORDER BY AVG(final_late) DESC
            """,
            args,
        ).fetchall()

    return [
        LineTripStats(
            line=line,
            trip_count=count,
            average_final_delay=round(avg or 0.0, 2),
            worst_delay=int(worst or 0),
            on_time_rate=round(on_time / count, 3),
            severe_rate=round(severe / count, 3),
        )
        for line, count, avg, worst, on_time, severe in rows
    ]


def trip_stats_by_hour(
    db_path: Path | None = None, now: datetime | None = None
) -> list[HourTripStats]:
    """Average finishing delay by the hour (Philadelphia time) a trip began."""
    where, args = _finished_filter(now or _now())
    with _connect(db_path or get_db_path()) as conn:
        rows = conn.execute(
            f"""
            SELECT local_hour, COUNT(*), AVG(final_late),
                   SUM(CASE WHEN final_late < {ON_TIME_MINUTES} THEN 1 ELSE 0 END)
            FROM trips WHERE {where}
            GROUP BY local_hour ORDER BY local_hour
            """,
            args,
        ).fetchall()

    return [
        HourTripStats(
            hour=hour,
            trip_count=count,
            average_final_delay=round(avg or 0.0, 2),
            on_time_rate=round(on_time / count, 3),
        )
        for hour, count, avg, on_time in rows
    ]


def list_lines(db_path: Path | None = None) -> list[str]:
    with _connect(db_path or get_db_path()) as conn:
        return [r[0] for r in conn.execute("SELECT DISTINCT line FROM trips ORDER BY line")]


def reliability(
    line: str,
    day_type: str,
    hour: int,
    db_path: Path | None = None,
    now: datetime | None = None,
) -> Reliability:
    """How often trips on `line` starting around `hour` finished late."""
    if day_type not in ("weekday", "weekend"):
        raise ValueError("day_type must be 'weekday' or 'weekend'")
    if not 0 <= hour <= 23:
        raise ValueError("hour must be between 0 and 23")

    weekdays = (0, 1, 2, 3, 4) if day_type == "weekday" else (5, 6)
    where, args = _finished_filter(now or _now())
    marks = ",".join("?" * len(weekdays))

    with _connect(db_path or get_db_path()) as conn:
        rows = conn.execute(
            f"""
            SELECT final_late, first_seen FROM trips
            WHERE {where} AND line = ? AND local_hour = ? AND local_weekday IN ({marks})
            ORDER BY final_late
            """,
            (*args, line, hour, *weekdays),
        ).fetchall()

    count = len(rows)
    if count < MIN_TRIPS_FOR_ADVICE:
        return Reliability(line, day_type, hour, count, False, None, None, None, None,
                           min((r[1] for r in rows), default=None))

    delays = [r[0] for r in rows]
    on_time = sum(1 for d in delays if d < ON_TIME_MINUTES)
    severe = sum(1 for d in delays if d >= SEVERE_MINUTES)
    p80 = delays[math.ceil(0.8 * count) - 1]
    return Reliability(
        line=line,
        day_type=day_type,
        hour=hour,
        trip_count=count,
        enough_data=True,
        on_time_rate=round(on_time / count, 3),
        late_rate=round(1 - on_time / count, 3),
        severe_rate=round(severe / count, 3),
        plan_for_minutes=max(0, int(p80)),
        first_trip_date=min(r[1] for r in rows)[:10],
    )


def history_summary(db_path: Path | None = None) -> HistorySummary:
    with _connect(db_path or get_db_path()) as conn:
        trips = conn.execute("SELECT COUNT(*) FROM trips").fetchone()[0]
        readings, first, last = conn.execute(
            "SELECT COUNT(*), MIN(captured_at), MAX(captured_at) FROM train_snapshots"
        ).fetchone()
    return HistorySummary(trips, readings, first, last)


def prune_old_data(
    retention_days: int, db_path: Path | None = None, now: datetime | None = None
) -> int:
    """Delete readings and trips older than retention_days. Returns rows removed."""
    cutoff = ((now or _now()) - timedelta(days=retention_days)).isoformat()
    with _connect(db_path or get_db_path()) as conn:
        removed = conn.execute(
            "DELETE FROM train_snapshots WHERE captured_at < ?", (cutoff,)
        ).rowcount
        removed += conn.execute("DELETE FROM trips WHERE last_seen < ?", (cutoff,)).rowcount
        conn.commit()
    return removed


def pending_alerts(
    threshold_minutes: int, db_path: Path | None = None, now: datetime | None = None
) -> list[AlertTrip]:
    """Trips running at or past the threshold right now that nobody was told about yet."""
    recent = ((now or _now()) - COMPLETE_AFTER).isoformat()
    with _connect(db_path or get_db_path()) as conn:
        rows = conn.execute(
            """
            SELECT id, train_number, line, destination, final_late FROM trips
            WHERE alerted = 0 AND final_late >= ? AND last_seen >= ?
            ORDER BY id
            """,
            (threshold_minutes, recent),
        ).fetchall()
    return [AlertTrip(*r) for r in rows]


def mark_alerted(trip_ids: list[int], db_path: Path | None = None) -> None:
    if not trip_ids:
        return
    with _connect(db_path or get_db_path()) as conn:
        conn.executemany("UPDATE trips SET alerted = 1 WHERE id = ?", [(i,) for i in trip_ids])
        conn.commit()
