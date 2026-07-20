"""
Flask app entry point.

Routes:
  GET /                    -> map dashboard (HTML)
  GET /api/trains          -> live train positions (JSON)
  GET /api/delays/by-line  -> aggregated delay stats (JSON)
  POST /api/poll           -> trigger one poll+persist cycle (for the scheduler or manual testing)
"""

from __future__ import annotations

import logging
from dataclasses import asdict

from flask import Flask, jsonify, render_template

from app.delay_tracker import delay_stats_by_line, init_db, record_snapshot
from app.septa_client import SeptaApiError, fetch_train_positions

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


def create_app() -> Flask:
    app = Flask(__name__, template_folder="../templates", static_folder="../static")
    init_db()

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
    app.run(debug=True, port=5000)
