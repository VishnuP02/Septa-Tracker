"""
Background poller: records a snapshot of the live feed on a fixed interval so
the delay history builds up without anyone calling /api/poll by hand.

Run exactly one poller per deployment. The Docker image uses a single gunicorn
worker for that reason; with several workers each one would record the same
readings.
"""

from __future__ import annotations

import logging
import threading

from app.alerts import AlertConfig, dispatch_alerts
from app.delay_tracker import prune_old_data, record_snapshot
from app.septa_client import SeptaApiError, fetch_train_positions

logger = logging.getLogger(__name__)

_started = False
_lock = threading.Lock()


def poll_once(retention_days: int, alert_config: AlertConfig | None = None) -> int:
    """One poll cycle. Never raises: a SEPTA outage must not kill the thread."""
    try:
        positions = fetch_train_positions()
    except SeptaApiError as exc:
        logger.warning("Poll skipped, SEPTA API error: %s", exc)
        return 0
    except Exception:  # noqa: BLE001 - keep the poller alive no matter what
        logger.exception("Unexpected error while polling")
        return 0

    written = record_snapshot(positions)
    pruned = prune_old_data(retention_days)
    logger.info("Recorded %d readings, pruned %d old rows", written, pruned)

    if alert_config is not None:
        try:
            sent = dispatch_alerts(alert_config)
            if sent:
                logger.info("Sent %d delay alerts", sent)
        except Exception:  # noqa: BLE001 - alerts must never stop data collection
            logger.exception("Alert dispatch failed")
    return written


def start_poller(
    interval_seconds: int, retention_days: int, alert_config: AlertConfig | None = None
) -> bool:
    """Start the daemon thread once per process. Returns False if already running."""
    global _started
    with _lock:
        if _started:
            return False
        _started = True

    stop = threading.Event()

    def loop() -> None:
        while not stop.is_set():
            poll_once(retention_days, alert_config)
            stop.wait(interval_seconds)

    threading.Thread(target=loop, name="septa-poller", daemon=True).start()
    logger.info("Poller started: every %ss, keeping %s days", interval_seconds, retention_days)
    return True
