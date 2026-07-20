"""
Client for SEPTA's public real-time APIs.

SEPTA exposes several public, unauthenticated JSON endpoints:
  - TrainView: live positions of all active Regional Rail trains
  - NextToArrive: upcoming arrivals at a given station
  - Alerts: current service alerts by line

Docs: https://www3.septa.org/api/

No API key is required. This module is deliberately dependency-light
(just `requests`) so it's easy to run anywhere.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

import requests

logger = logging.getLogger(__name__)

TRAIN_VIEW_URL = "https://www3.septa.org/api/TrainView/index.php"
NEXT_TO_ARRIVE_URL = "https://www3.septa.org/api/Arrivals/index.php"
ALERTS_URL = "https://www3.septa.org/api/Alerts/get_alert_data.php"

DEFAULT_TIMEOUT_SECONDS = 10


class SeptaApiError(Exception):
    """Raised when the SEPTA API returns an unexpected response."""


@dataclass(frozen=True)
class TrainPosition:
    """A single Regional Rail train's current state."""

    train_number: str
    line: str
    consist: str
    heading: str
    late_minutes: int
    source_station: str
    destination: str
    latitude: float
    longitude: float
    next_station: str
    service: str

    # SEPTA's TrainView API uses 999 (observed range: >=900) as a sentinel
    # meaning "no delay data available" -- typically a train that hasn't
    # departed its origin yet or has temporarily lost GPS reporting. It is
    # NOT a real 900+ minute delay, and must never be surfaced as one.
    NO_DATA_SENTINEL_THRESHOLD = 900

    @property
    def has_delay_data(self) -> bool:
        return self.late_minutes < self.NO_DATA_SENTINEL_THRESHOLD

    @property
    def is_late(self) -> bool:
        return self.has_delay_data and self.late_minutes > 0

    @property
    def delay_severity(self) -> str:
        """Bucket delay into a simple severity label, used for map styling."""
        if not self.has_delay_data:
            return "unknown"
        if self.late_minutes <= 0:
            return "on_time"
        if self.late_minutes < 6:
            return "minor"
        if self.late_minutes < 15:
            return "moderate"
        return "severe"


def _safe_float(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _safe_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def parse_train_view(raw_json: list[dict[str, Any]]) -> list[TrainPosition]:
    """
    Parse the raw TrainView JSON payload into TrainPosition objects.

    SEPTA's raw fields are inconsistently cased/named (their API predates
    any real style guide), so this function is the single place that
    absorbs that mess -- everything downstream works with clean objects.
    """
    positions: list[TrainPosition] = []
    for entry in raw_json:
        try:
            positions.append(
                TrainPosition(
                    train_number=str(entry.get("trainno", "")).strip(),
                    line=str(entry.get("line", "")).strip(),
                    consist=str(entry.get("consist", "")).strip(),
                    heading=str(entry.get("heading", "")).strip(),
                    late_minutes=_safe_int(entry.get("late", 0)),
                    source_station=str(entry.get("source", "")).strip(),
                    destination=str(entry.get("dest", "")).strip(),
                    latitude=_safe_float(entry.get("lat")),
                    longitude=_safe_float(entry.get("lon")),
                    next_station=str(entry.get("nextstop", "")).strip(),
                    service=str(entry.get("service", "")).strip(),
                )
            )
        except Exception:  # noqa: BLE001 - one bad record shouldn't kill the feed
            logger.exception("Skipping malformed train record: %r", entry)
            continue
    return positions


def fetch_train_positions(
    session: requests.Session | None = None,
    timeout: int = DEFAULT_TIMEOUT_SECONDS,
) -> list[TrainPosition]:
    """Fetch and parse the current TrainView feed."""
    http = session or requests
    try:
        response = http.get(TRAIN_VIEW_URL, timeout=timeout)
        response.raise_for_status()
    except requests.RequestException as exc:
        raise SeptaApiError(f"Failed to reach SEPTA TrainView API: {exc}") from exc

    try:
        raw = response.json()
    except ValueError as exc:
        raise SeptaApiError("SEPTA TrainView API returned non-JSON response") from exc

    if not isinstance(raw, list):
        raise SeptaApiError(f"Unexpected TrainView payload shape: {type(raw)}")

    return parse_train_view(raw)


def fetch_next_to_arrive(
    station: str,
    session: requests.Session | None = None,
    timeout: int = DEFAULT_TIMEOUT_SECONDS,
) -> dict[str, Any]:
    """Fetch upcoming arrivals for a given station name."""
    http = session or requests
    try:
        response = http.get(
            NEXT_TO_ARRIVE_URL, params={"station": station, "results": 10}, timeout=timeout
        )
        response.raise_for_status()
        return response.json()
    except requests.RequestException as exc:
        raise SeptaApiError(f"Failed to reach SEPTA Arrivals API: {exc}") from exc
    except ValueError as exc:
        raise SeptaApiError("SEPTA Arrivals API returned non-JSON response") from exc
