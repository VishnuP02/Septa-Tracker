#!/bin/sh
# Hosted volumes are mounted owned by root, so fix ownership of the data
# directory first, then drop to the unprivileged user to run the app.
set -e
mkdir -p "$(dirname "$DATABASE_PATH")"
chown -R appuser:appuser "$(dirname "$DATABASE_PATH")"
exec runuser -u appuser -- gunicorn --workers 1 --threads 4 --bind "0.0.0.0:${PORT}" app.main:app
