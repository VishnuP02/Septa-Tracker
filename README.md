# SEPTA Live Regional Rail Tracker

A live map dashboard showing SEPTA Regional Rail train positions and delays in
real time, plus a historical delay-pattern analyzer.

It uses SEPTA's actual public, unauthenticated API (no key required):
https://www3.septa.org/api/

## Features

- **Live map**: all active Regional Rail trains on a Leaflet map, color-coded by delay
  severity, refreshing every 15 seconds
- **Per-trip tracking**: a background poller records the feed every few minutes and groups
  readings into *trips* (one run of one train), so a train stuck late for an hour counts
  once, not a dozen times
- **Delay history**: lines ranked by reliability, and average finishing delay by hour of day
  (Philadelphia time, daylight saving handled)
- **Should I catch this train?**: pick a line, weekday or weekend, and when the trip starts;
  it reports how often trips like that finished late and how much slack to allow
- **Delay alerts**: a push notification the first time a train passes a delay threshold,
  delivered through free ntfy topics, one per line, with no accounts or emails
- **Resilient**: SEPTA's field names are inconsistent, so a client layer cleans them up; a
  malformed record never breaks the feed, and a SEPTA or ntfy outage never stops collection
- **Bounded storage**: data older than the retention window (30 days by default) is deleted

## How the numbers are calculated

- A **trip** is consecutive readings of one train number; it ends when the train has not
  been seen for 2 hours.
- A trip's **finishing delay** is the last delay reported before it left the feed, a close
  proxy for how late it arrived, not an official on-time-performance figure.
- **On time** means finishing under 6 minutes late; **severe** means 15 or more.
- Statistics count only *finished* trips (unseen for 15 minutes) with at least 2 readings,
  and the trip planner stays silent below 10 matching trips instead of guessing.
- Trains reporting SEPTA's "no data" value (999) are dropped, never shown as a delay.

## Project layout

```
app/
  main.py            Flask app and routes
  septa_client.py    SEPTA API client and parsing
  delay_tracker.py   SQLite storage, trips, and statistics
  alerts.py          ntfy push notifications
  poller.py          Background snapshot recorder
templates/dashboard.html
static/{app.js,style.css}
tests/               pytest suite, SEPTA mocked, runs offline
Dockerfile
```

## Run locally

```bash
python -m venv venv
source venv/bin/activate        # Windows: venv\Scripts\activate
pip install -r requirements.txt
ENABLE_POLLER=true python -m app.main
```

Open http://localhost:5000. The map needs internet access to septa.org. History fills in
as the poller runs, so the *Delay history* tab is empty for the first few minutes.

## Tests

```bash
python -m pytest tests/ -v
```

Covers parsing, trip grouping, reliability statistics, daylight-saving handling,
retention, alert de-duplication, poller error handling, and the API routes.

## Configuration

| Variable | Default | Purpose |
|---|---|---|
| `ENABLE_POLLER` | off (on in Docker) | record snapshots automatically |
| `POLL_INTERVAL_SECONDS` | 300 | time between snapshots |
| `RETENTION_DAYS` | 30 | how long to keep readings |
| `DATABASE_PATH` | `data/delays.db` | SQLite file (`/data/delays.db` in Docker) |
| `ALERTS_ENABLED` | off | send push alerts (also needs `NTFY_TOPIC_PREFIX`) |
| `NTFY_TOPIC_PREFIX` | none | hard-to-guess prefix for alert topics, e.g. `septa-k3j9x` |
| `ALERT_THRESHOLD_MINUTES` | 15 | delay that triggers an alert |
| `NTFY_BASE_URL` | `https://ntfy.sh` | point at a self-hosted ntfy if you have one |
| `PORT` | 5000 (8000 in Docker) | HTTP port |

## Alerts

Set `ALERTS_ENABLED=true` and a `NTFY_TOPIC_PREFIX`. The *Alerts* tab then lists one topic
per line; install the ntfy app and subscribe to the one you ride. Each train triggers at most
one alert. Topics on ntfy.sh are public, so use a prefix nobody can guess, and don't send
anything private through them.

## Docker

```bash
docker build -t septa-tracker .
docker run -p 8000:8000 -v septa-data:/data septa-tracker
```

The `-v` volume keeps the history across restarts.

## Deploying

Use any host that runs a Docker image **and** offers a persistent disk or volume mounted
at `/data`. Without one, the history is lost on every restart. A `fly.toml` for Fly.io is
included; set secrets such as the alert prefix with `fly secrets set NTFY_TOPIC_PREFIX=... ALERTS_ENABLED=true`. Keep the instance count at
one, because two instances would each record the same readings.

## Known limits

- SQLite with one writer is enough for this workload (about 15,000 rows a day); a
  second instance would need Postgres
- The data only reflects the time since the poller started, so early averages are noisy,
  and the planner needs a few weeks of history before it says anything for a given time
- "Trip starts around" is when a train first appears in the feed, roughly its departure
  from the origin, not when it reaches your station
- Alert topics are public (see Alerts above)
- `NextToArrive` and `Alerts` are implemented in `septa_client.py` but not yet exposed as routes
