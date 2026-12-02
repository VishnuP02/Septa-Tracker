"""
Flask app entry point.

Routes:
  GET /                    -> map dashboard (HTML)
  GET /api/trains          -> live train positions (JSON)
  GET /api/delays/by-line  -> per-line reliability over finished trips (JSON)
  GET /api/delays/by-hour  -> average finishing delay by hour, Philadelphia time (JSON)
  GET /api/lines           -> lines seen so far (JSON)
  GET /api/reliability     -> "should I catch this train?" for line/day_type/hour (JSON)
  GET /api/alerts          -> alert settings and per-line subscribe topics (JSON)
  GET /api/history         -> how much history has been collected (JSON)
  GET /healthz             -> liveness check for the host
  POST /api/poll           -> trigger one poll+persist cycle (manual testing)

Environment:
  ENABLE_POLLER=true        record a snapshot automatically (default: off)
  POLL_INTERVAL_SECONDS     seconds between snapshots (default 300)
  RETENTION_DAYS            days of history to keep (default 30)
  DATABASE_PATH             SQLite file location (use a persistent volume)
  ALERTS_ENABLED=true       send push alerts through ntfy (needs NTFY_TOPIC_PREFIX)
  NTFY_TOPIC_PREFIX         hard-to-guess prefix for alert topics
  ALERT_THRESHOLD_MINUTES   delay that triggers an alert (default 15)
"""

from __future__ import annotations

import logging
import os
from dataclasses import asdict

from flask import Flask, jsonify, render_template, request

from app.alerts import alert_config_from_env, topics
from app.delay_tracker import (
    history_summary,
    init_db,
    list_lines,
    record_snapshot,
    reliability,
    trip_stats_by_hour,
    trip_stats_by_line,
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
            alert_config=alert_config_from_env(),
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
        return jsonify([asdict(s) for s in trip_stats_by_line()])

    @app.route("/api/delays/by-hour")
    def api_delays_by_hour():
        return jsonify([asdict(s) for s in trip_stats_by_hour()])

    @app.route("/api/lines")
    def api_lines():
        return jsonify(list_lines())

    @app.route("/api/reliability")
    def api_reliability():
        line = request.args.get("line", "").strip()
        day_type = request.args.get("day_type", "")
        if not line:
            return jsonify({"error": "line is required"}), 400
        try:
            hour = int(request.args.get("hour", ""))
        except ValueError:
            return jsonify({"error": "hour must be a number from 0 to 23"}), 400
        try:
            return jsonify(asdict(reliability(line, day_type, hour)))
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400

    @app.route("/api/alerts")
    def api_alerts():
        config = alert_config_from_env()
        if config is None:
            return jsonify({"enabled": False, "topics": []})
        return jsonify(
            {
                "enabled": True,
                "threshold_minutes": config.threshold_minutes,
                "topics": topics(config),
            }
        )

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
