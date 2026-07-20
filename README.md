# SEPTA Live Regional Rail Tracker

A live map dashboard showing SEPTA Regional Rail train positions and delays in
real time, plus a historical delay-pattern analyzer.

Built as a portfolio project targeting SEPTA / City of Philadelphia / transit-adjacent
roles — it uses SEPTA's actual public, unauthenticated API (no key required):
https://www3.septa.org/api/

## Features

- **Live map** — all active Regional Rail trains plotted on a Leaflet map, color-coded
  by delay severity (on-time / minor / moderate / severe), auto-refreshing every 15s
- **Sidebar list** — same data sorted worst-delay-first, for a quick scan without the map
- **Historical delay tracking** — a `/api/poll` endpoint persists each snapshot to
  SQLite; `/api/delays/by-line` aggregates that history into per-line stats
  (average delay, max delay, on-time rate)
- **Resilient parsing** — SEPTA's raw API fields are inconsistently named/cased; the
  client layer isolates that mess so the rest of the app works with clean typed objects,
  and a single malformed record never breaks the whole feed

## Project layout

```
septa-tracker/
├── app/
│   ├── main.py            # Flask app + routes
│   ├── septa_client.py    # SEPTA API client + parsing
│   └── delay_tracker.py   # SQLite persistence + aggregation
├── templates/dashboard.html
├── static/{app.js,style.css}
├── tests/                 # pytest suite, mocked HTTP (no live calls needed to test)
└── requirements.txt
```

## Setup

```bash
python -m venv venv
source venv/bin/activate   # Windows: venv\Scripts\activate
pip install -r requirements.txt
```

## Run it

```bash
python -m app.main
```

Then open http://localhost:5000 — you should see live trains on the map within a
few seconds (this **requires internet access to septa.org**; it will not work in a
network-restricted sandbox).

## Run the tests

```bash
python -m pytest tests/ -v
```

All parsing and aggregation logic is tested against mocked SEPTA payloads
(shaped like their real API responses), so the test suite runs offline.

## Building delay history

The live map alone doesn't need polling — it just calls the API on page load.
To build up the historical delay-pattern data, call `/api/poll` on an interval:

```bash
# example: poll every 5 minutes with cron or a simple loop
while true; do curl -X POST http://localhost:5000/api/poll; sleep 300; done
```

Then check `/api/delays/by-line` to see aggregated stats once you've collected
some history.

## Notes / next steps

- Swap the polling loop above for APScheduler if you want it running inside the
  Flask process instead of an external cron job
- `NextToArrive` (station-specific arrivals) and `Alerts` endpoints are wired up
  in `septa_client.py` but not yet exposed via a route — natural next feature
- For production deployment, move the SQLite file to a persistent volume or swap
  in Postgres if you want concurrent writers
