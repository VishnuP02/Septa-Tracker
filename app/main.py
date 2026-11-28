"""
Flask app entry point.

Routes:
  GET /                    -> map dashboard (HTML)
  GET /api/trains          -> live train positions (JSON)
  GET /api/delays/by-line  -> aggregated delay stats (JSON)
  GET /api/delays/by-hour  -> average delay by hour of day, Philadelphia time (JSON)
  GET /api/history         -> how much history has been collected (JSON)
  GET /healthz             -> liveness check for the host
  POST /api/poll           -> trigger one poll+persist cycle (manual testing)

Environment:
  ENABLE_POLLER=true        record a snapshot automatically (default: off)
  POLL_INTERVAL_SECONDS     seconds between snapshots (default 300)
  RETENTION_DAYS            days of history to keep (default 30)
  DATABASE_PATH             SQLite file location (use a persistent volume)
"""

from __future__ import annotations

import logging
import os
from dataclasses import asdict

from flask import Flask, jsonify, render_template

from app.delay_tracker import (
    delay_stats_by_hour,
    delay_stats_by_line,
    history_summary,
    init_db,
    record_snapshot,
)
from app.poller import start_poller
from app.septa_client import SeptaApiError, fetch_train_positions

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


def create_app() -> Flask:
    app = Flask(__name__, template_folder="../templates", static_folder="../static")
    init_db()

    if os.environ.get("ENABLE_POLLER", "").lower() in ("1", "true", "yes"):
        start_poller(
            interval_seconds=int(os.environ.get("POLL_INTERVAL_SECONDS", "300")),
            retention_days=int(os.environ.get("RETENTION_DAYS", "30")),
        )

    @app.route("/healthz")
    def healthz():
        return jsonify({"status": "ok"})

    @app.route("/")
    def dashboard():
        return render_template("dashboard.html")

    @app.route("/api/trains")
    def api_trains():
        try:
            positions = fetch_train_positions()
        except SeptaApiError as exc:
            logger.error("SEPTA API error: %s", exc)
            return jsonify({"error": str(exc)}), 502

        return jsonify(
            {
                "count": len(positions),
                "trains": [
                    {**asdict(p), "delay_severity": p.delay_severity}
                    for p in positions
                ],
            }
        )

    @app.route("/api/delays/by-line")
    def api_delays_by_line():
        stats = delay_stats_by_line()
        return jsonify([asdict(s) for s in stats])

    @app.route("/api/delays/by-hour")
    def api_delays_by_hour():
        return jsonify([asdict(s) for s in delay_stats_by_hour()])

    @app.route("/api/history")
    def api_history():
        return jsonify(asdict(history_summary()))

    @app.route("/api/poll", methods=["POST"])
    def api_poll():
        """Fetch the live feed once and persist it -- call this on a schedule
        (cron, APScheduler, etc.) to build up delay history over time."""
        try:
            positions = fetch_train_positions()
        except SeptaApiError as exc:
            logger.error("Poll failed: %s", exc)
            return jsonify({"error": str(exc)}), 502

        written = record_snapshot(positions)
        return jsonify({"recorded": written})

    return app


app = create_app()

if __name__ == "__main__":
    app.run(
        debug=os.environ.get("FLASK_DEBUG", "").lower() in ("1", "true"),
        use_reloader=False,  # the reloader would start a second poller
        port=int(os.environ.get("PORT", "5000")),
    )
