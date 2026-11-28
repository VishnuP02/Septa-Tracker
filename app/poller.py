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

from app.delay_tracker import prune_old_snapshots, record_snapshot
from app.septa_client import SeptaApiError, fetch_train_positions

logger = logging.getLogger(__name__)

_started = False
_lock = threading.Lock()


def poll_once(retention_days: int) -> int:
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
    pruned = prune_old_snapshots(retention_days)
    logger.info("Recorded %d readings, pruned %d old ones", written, pruned)
    return written


def start_poller(interval_seconds: int, retention_days: int) -> bool:
    """Start the daemon thread once per process. Returns False if already running."""
    global _started
    with _lock:
        if _started:
            return False
        _started = True

    stop = threading.Event()

    def loop() -> None:
        while not stop.is_set():
            poll_once(retention_days)
            stop.wait(interval_seconds)

    threading.Thread(target=loop, name="septa-poller", daemon=True).start()
    logger.info("Poller started: every %ss, keeping %s days", interval_seconds, retention_days)
    return True
