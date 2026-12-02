"""
Push alerts through ntfy (https://ntfy.sh), a free notification service.

Why ntfy instead of email: the app never collects anyone's address, so there is
nothing to verify, nothing to leak, and no way to sign up a stranger. Each line
has its own topic; a rider subscribes to the topic in the ntfy app and gets a
notification the first time a train on that line passes the delay threshold.

Trade-off: topics are public. Anyone who knows (or guesses) a topic name can read
it, and could post to it too, so keep NTFY_TOPIC_PREFIX hard to guess.
"""

from __future__ import annotations

import logging
import os
import re
from dataclasses import dataclass

import requests

from app.delay_tracker import AlertTrip, list_lines, mark_alerted, pending_alerts

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class AlertConfig:
    topic_prefix: str
    base_url: str = "https://ntfy.sh"
    threshold_minutes: int = 15


def alert_config_from_env() -> AlertConfig | None:
    """Alerts are opt-in: they need ALERTS_ENABLED=true and a topic prefix."""
    if os.environ.get("ALERTS_ENABLED", "").lower() not in ("1", "true", "yes"):
        return None
    prefix = os.environ.get("NTFY_TOPIC_PREFIX", "").strip()
    if not prefix:
        logger.warning("ALERTS_ENABLED is set but NTFY_TOPIC_PREFIX is empty; alerts are off")
        return None
    return AlertConfig(
        topic_prefix=prefix,
        base_url=os.environ.get("NTFY_BASE_URL", "https://ntfy.sh").rstrip("/"),
        threshold_minutes=int(os.environ.get("ALERT_THRESHOLD_MINUTES", "15")),
    )


def topic_for(line: str, prefix: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", line.lower()).strip("-")
    return f"{prefix}-{slug}"


def _ascii(text: str) -> str:
    """HTTP headers must be plain ASCII."""
    return text.encode("ascii", "ignore").decode()


def send_alert(trip: AlertTrip, config: AlertConfig) -> bool:
    topic = topic_for(trip.line, config.topic_prefix)
    destination = f" to {trip.destination}" if trip.destination else ""
    message = (
        f"Train {trip.train_number}{destination} is running {trip.current_delay} "
        f"minutes late on the {trip.line} line."
    )
    try:
        response = requests.post(
            f"{config.base_url}/{topic}",
            data=message.encode("utf-8"),
            headers={"Title": _ascii(f"{trip.line}: delay of {trip.current_delay} min"),
                     "Tags": "warning"},
            timeout=5,
        )
        response.raise_for_status()
    except requests.RequestException as exc:
        logger.warning("Alert for train %s failed: %s", trip.train_number, exc)
        return False
    return True


def dispatch_alerts(config: AlertConfig) -> int:
    """Send an alert for each newly delayed trip. Failed sends are retried next cycle."""
    sent = []
    for trip in pending_alerts(config.threshold_minutes):
        if send_alert(trip, config):
            sent.append(trip.id)
    mark_alerted(sent)
    return len(sent)


def topics(config: AlertConfig) -> list[dict]:
    """One entry per known line, for the Alerts tab."""
    return [
        {
            "line": line,
            "topic": topic_for(line, config.topic_prefix),
            "subscribe_url": f"{config.base_url}/{topic_for(line, config.topic_prefix)}",
        }
        for line in list_lines()
    ]
