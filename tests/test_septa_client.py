"""
Unit tests for app.septa_client.

These use mocked HTTP responses shaped like SEPTA's real TrainView
payload (field names/casing taken from SEPTA's public API docs) so the
parsing logic is verified without a live network call.
"""

from __future__ import annotations

import pytest
import requests

from app.septa_client import (
    SeptaApiError,
    TrainPosition,
    fetch_train_positions,
    parse_train_view,
)

SAMPLE_RAW_PAYLOAD = [
    {
        "lat": "40.0379",
        "lon": "-75.3376",
        "trainno": "9483",
        "service": "LOCAL",
        "dest": "Doylestown",
        "line": "West Trenton",
        "consist": "429,430",
        "heading": "315",
        "late": "4",
        "source": "Suburban Station",
        "nextstop": "Ambler",
    },
    {
        "lat": "39.9526",
        "lon": "-75.1652",
        "trainno": "716",
        "service": "EXPRESS",
        "dest": "Airport Terminal E-F",
        "line": "Airport",
        "consist": "312",
        "heading": "180",
        "late": "0",
        "source": "30th Street Station",
        "nextstop": "University City",
    },
    {
        # Malformed record: bad lat/lon, missing 'late' -- should not crash parsing
        "lat": "not-a-number",
        "lon": None,
        "trainno": "999",
        "service": "LOCAL",
        "dest": "Unknown",
        "line": "Manayunk/Norristown",
        "consist": "",
        "heading": "",
        "source": "",
        "nextstop": "",
    },
]


class FakeResponse:
    def __init__(self, json_data, status_code=200, raise_exc=None):
        self._json_data = json_data
        self.status_code = status_code
        self._raise_exc = raise_exc

    def json(self):
        if isinstance(self._json_data, Exception):
            raise self._json_data
        return self._json_data

    def raise_for_status(self):
        if self._raise_exc:
            raise self._raise_exc


class FakeSession:
    def __init__(self, response):
        self._response = response
        self.called_with = None

    def get(self, url, timeout=None, params=None):
        self.called_with = (url, params, timeout)
        return self._response


def test_parse_train_view_maps_fields_correctly():
    positions = parse_train_view(SAMPLE_RAW_PAYLOAD)

    # 3 records in, all 3 parsed (malformed numeric fields default safely
    # rather than dropping the whole record)
    assert len(positions) == 3

    first = positions[0]
    assert first.train_number == "9483"
    assert first.line == "West Trenton"
    assert first.late_minutes == 4
    assert first.destination == "Doylestown"
    assert first.latitude == pytest.approx(40.0379)
    assert first.longitude == pytest.approx(-75.3376)


def test_parse_train_view_handles_malformed_numeric_fields_gracefully():
    positions = parse_train_view(SAMPLE_RAW_PAYLOAD)
    malformed = positions[2]

    assert malformed.train_number == "999"
    assert malformed.latitude == 0.0  # safe default, did not raise
    assert malformed.longitude == 0.0
    assert malformed.late_minutes == 0


def test_delay_severity_buckets():
    on_time = TrainPosition(
        "1", "L", "c", "h", 0, "s", "d", 0.0, 0.0, "n", "svc"
    )
    minor = TrainPosition("1", "L", "c", "h", 3, "s", "d", 0.0, 0.0, "n", "svc")
    moderate = TrainPosition("1", "L", "c", "h", 10, "s", "d", 0.0, 0.0, "n", "svc")
    severe = TrainPosition("1", "L", "c", "h", 20, "s", "d", 0.0, 0.0, "n", "svc")

    assert on_time.delay_severity == "on_time"
    assert not on_time.is_late
    assert minor.delay_severity == "minor"
    assert moderate.delay_severity == "moderate"
    assert severe.delay_severity == "severe"
    assert severe.is_late


def test_delay_severity_treats_999_as_no_data_not_a_real_delay():
    """
    Regression test: SEPTA's live API returns 'late': 999 for trains that
    haven't departed their origin yet or have lost GPS reporting -- this
    is NOT a real 999-minute delay and must not be surfaced as one.
    Caught via manual QA on live data (trains #810, #805 showing
    '999 min late' on the dashboard) before this fix.
    """
    no_data = TrainPosition("810", "Chestnut Hill West", "c", "h", 999, "s", "d", 0.0, 0.0, "n", "svc")

    assert no_data.has_delay_data is False
    assert no_data.delay_severity == "unknown"
    assert no_data.is_late is False  # must not count as "late" for sorting/filtering


def test_fetch_train_positions_success():
    fake_response = FakeResponse(SAMPLE_RAW_PAYLOAD)
    fake_session = FakeSession(fake_response)

    positions = fetch_train_positions(session=fake_session)

    assert len(positions) == 3
    assert fake_session.called_with[0] == (
        "https://www3.septa.org/api/TrainView/index.php"
    )


def test_fetch_train_positions_raises_on_http_error():
    fake_response = FakeResponse(
        None, raise_exc=requests.exceptions.HTTPError("500 Server Error")
    )
    fake_session = FakeSession(fake_response)

    with pytest.raises(SeptaApiError, match="Failed to reach SEPTA"):
        fetch_train_positions(session=fake_session)


def test_fetch_train_positions_raises_on_bad_json():
    fake_response = FakeResponse(ValueError("no JSON object could be decoded"))
    fake_session = FakeSession(fake_response)

    with pytest.raises(SeptaApiError, match="non-JSON response"):
        fetch_train_positions(session=fake_session)


def test_fetch_train_positions_raises_on_unexpected_shape():
    # API contract is "a list of train records" -- a dict would mean SEPTA
    # changed their response shape, which should fail loudly, not silently
    fake_response = FakeResponse({"unexpected": "shape"})
    fake_session = FakeSession(fake_response)

    with pytest.raises(SeptaApiError, match="Unexpected TrainView payload shape"):
        fetch_train_positions(session=fake_session)
