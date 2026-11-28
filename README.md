# SEPTA Live Regional Rail Tracker

A live map dashboard showing SEPTA Regional Rail train positions and delays in
real time, plus a historical delay-pattern analyzer.

It uses SEPTA's actual public, unauthenticated API (no key required):
https://www3.septa.org/api/

## Features

- **Live map**: all active Regional Rail trains on a Leaflet map, color-coded by delay
  severity (on-time / minor / moderate / severe), refreshing every 15 seconds
- **Sidebar list**: the same trains sorted worst-delay-first
- **Delay history**: a background poller records a snapshot every few minutes, and the
  *Delay history* tab shows average delay by hour of day (Philadelphia time) and lines
  ranked by average delay, worst delay, and on-time rate
- **Bounded storage**: readings older than the retention window (30 days by default) are
  deleted automatically
- **Resilient**: SEPTA's field names are inconsistent, so a client layer cleans them up;
  one malformed record never breaks the feed, and a SEPTA outage never stops the poller

## Project layout

```
app/
  main.py            Flask app and routes
  septa_client.py    SEPTA API client and parsing
  delay_tracker.py   SQLite storage and aggregation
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

Covers parsing, aggregation, daylight-saving handling for the hour-of-day chart,
retention, poller error handling, and the API routes.

## Configuration

| Variable | Default | Purpose |
|---|---|---|
| `ENABLE_POLLER` | off (on in Docker) | record snapshots automatically |
| `POLL_INTERVAL_SECONDS` | 300 | time between snapshots |
| `RETENTION_DAYS` | 30 | how long to keep readings |
| `DATABASE_PATH` | `data/delays.db` | SQLite file (`/data/delays.db` in Docker) |
| `PORT` | 5000 (8000 in Docker) | HTTP port |

## Docker

```bash
docker build -t septa-tracker .
docker run -p 8000:8000 -v septa-data:/data septa-tracker
```

The `-v` volume keeps the history across restarts.

## Deploying

Use any host that runs a Docker image **and** offers a persistent disk or volume mounted
at `/data`. Without one, the history is lost on every restart. Keep the instance count at
one, because two instances would each record the same readings.

## Known limits

- SQLite with one writer is enough for this workload (about 15,000 rows a day); a
  second instance would need Postgres
- The data only reflects the time since the poller started, so early averages are noisy
- `NextToArrive` and `Alerts` are implemented in `septa_client.py` but not yet exposed as routes
