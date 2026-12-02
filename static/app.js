// SEPTA Live Tracker frontend
// Polls /api/trains every 15s and renders markers on a Leaflet map,
// color-coded by delay severity.

const REFRESH_INTERVAL_MS = 15000;

const SEVERITY_COLORS = {
  on_time: "#2e7d32",
  minor: "#f9a825",
  moderate: "#ef6c00",
  severe: "#c62828",
  unknown: "#757575",
};

function statusLabel(train) {
  if (train.delay_severity === "unknown") {
    return "Status unknown (not yet departed or no GPS data)";
  }
  return train.late_minutes > 0 ? train.late_minutes + " min late" : "On time";
}

const map = L.map("map").setView([39.9526, -75.1652], 10); // Philadelphia
L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", {
  attribution: "&copy; OpenStreetMap contributors",
}).addTo(map);

let markers = {};

function markerColor(severity) {
  return SEVERITY_COLORS[severity] || "#757575";
}

function upsertMarker(train) {
  const key = train.train_number;
  const popup = `
    <strong>Train ${train.train_number}</strong> (${train.line})<br/>
    ${train.source_station} &rarr; ${train.destination}<br/>
    Next stop: ${train.next_station || "N/A"}<br/>
    Status: ${statusLabel(train)}
  `;

  if (markers[key]) {
    markers[key].setLatLng([train.latitude, train.longitude]);
    markers[key].setPopupContent(popup);
    markers[key].setStyle({ color: markerColor(train.delay_severity) });
  } else {
    markers[key] = L.circleMarker([train.latitude, train.longitude], {
      radius: 7,
      color: markerColor(train.delay_severity),
      fillColor: markerColor(train.delay_severity),
      fillOpacity: 0.85,
    })
      .bindPopup(popup)
      .addTo(map);
  }
}

function pruneStaleMarkers(activeTrainNumbers) {
  Object.keys(markers).forEach((key) => {
    if (!activeTrainNumbers.has(key)) {
      map.removeLayer(markers[key]);
      delete markers[key];
    }
  });
}

function renderSidebar(trains) {
  const list = document.getElementById("train-list");
  list.innerHTML = "";
  trains
    .slice()
    // Unknown-status trains sort to the bottom rather than the top, since
    // they aren't actually the "worst delays" -- just missing data.
    .sort((a, b) => {
      const aVal = a.delay_severity === "unknown" ? -1 : a.late_minutes;
      const bVal = b.delay_severity === "unknown" ? -1 : b.late_minutes;
      return bVal - aVal;
    })
    .forEach((train) => {
      const li = document.createElement("li");
      li.className = `severity-${train.delay_severity}`;
      li.textContent = `#${train.train_number} (${train.line}) — ${statusLabel(train)}`;
      list.appendChild(li);
    });
  document.getElementById("train-count").textContent = `(${trains.length})`;
}

async function refresh() {
  const statusEl = document.getElementById("status");
  try {
    const res = await fetch("/api/trains");
    if (!res.ok) throw new Error(`API returned ${res.status}`);
    const data = await res.json();

    const activeTrainNumbers = new Set(data.trains.map((t) => t.train_number));
    data.trains.forEach(upsertMarker);
    pruneStaleMarkers(activeTrainNumbers);
    renderSidebar(data.trains);

    statusEl.textContent = `Live — ${data.count} trains — updated ${new Date().toLocaleTimeString()}`;
  } catch (err) {
    statusEl.textContent = `Error fetching live data: ${err.message}`;
  }
}

refresh();
setInterval(refresh, REFRESH_INTERVAL_MS);


// ---- Tabs ---------------------------------------------------------------

const VIEWS = {
  live: { el: document.getElementById("live"), tab: document.getElementById("tab-live") },
  history: { el: document.getElementById("history"), tab: document.getElementById("tab-history"), load: loadHistory },
  plan: { el: document.getElementById("plan"), tab: document.getElementById("tab-plan"), load: loadPlan },
  alerts: { el: document.getElementById("alerts"), tab: document.getElementById("tab-alerts"), load: loadAlerts },
};

function showTab(name) {
  Object.entries(VIEWS).forEach(([key, view]) => {
    view.el.hidden = key !== name;
    view.tab.classList.toggle("active", key === name);
  });
  if (VIEWS[name].load) VIEWS[name].load();
  if (name === "live") map.invalidateSize();
}

Object.entries(VIEWS).forEach(([key, view]) =>
  view.tab.addEventListener("click", () => showTab(key))
);

function hourLabel(hour) {
  const suffix = hour < 12 ? "AM" : "PM";
  return `${hour % 12 === 0 ? 12 : hour % 12} ${suffix}`;
}

function percent(fraction) {
  return `${Math.round(fraction * 100)}%`;
}

async function getJson(url) {
  const res = await fetch(url);
  const data = await res.json();
  if (!res.ok) throw new Error(data.error || `Request failed (${res.status})`);
  return data;
}

// ---- Delay history view -------------------------------------------------

function renderHourChart(hours) {
  const chart = document.getElementById("hour-chart");
  chart.innerHTML = "";
  const byHour = new Map(hours.map((h) => [h.hour, h]));
  const max = Math.max(1, ...hours.map((h) => h.average_final_delay));

  // Always draw all 24 hours so a gap in the data shows as a gap, not as adjacent hours.
  for (let hour = 0; hour < 24; hour += 1) {
    const h = byHour.get(hour);
    const col = document.createElement("div");
    col.className = "bar-col";

    const bar = document.createElement("div");
    bar.className = "bar";
    if (h) {
      col.title =
        `${hourLabel(hour)}: ${h.average_final_delay} min average, ` +
        `${percent(h.on_time_rate)} on time (${h.trip_count} trips)`;
      bar.style.height = `${Math.max(2, (h.average_final_delay / max) * 100)}%`;
    } else {
      col.title = `${hourLabel(hour)}: no trips recorded yet`;
      bar.classList.add("empty");
      bar.style.height = "2px";
    }

    const label = document.createElement("span");
    label.textContent = hourLabel(hour).replace(" ", "").toLowerCase();

    col.appendChild(bar);
    col.appendChild(label);
    chart.appendChild(col);
  }
}

function renderLineTable(lines) {
  const body = document.querySelector("#line-table tbody");
  body.innerHTML = "";
  lines.forEach((l) => {
    const row = document.createElement("tr");
    [
      l.line,
      l.trip_count,
      `${l.average_final_delay} min`,
      `${l.worst_delay} min`,
      percent(l.on_time_rate),
      percent(l.severe_rate),
    ].forEach((value) => {
      const cell = document.createElement("td");
      cell.textContent = value;
      row.appendChild(cell);
    });
    body.appendChild(row);
  });
}

async function loadHistory() {
  const summary = document.getElementById("history-summary");
  try {
    const [hist, hours, lines] = await Promise.all([
      getJson("/api/history"),
      getJson("/api/delays/by-hour"),
      getJson("/api/delays/by-line"),
    ]);

    if (hist.reading_count === 0) {
      summary.textContent =
        "No history yet. Readings are recorded every few minutes, so check back shortly.";
    } else {
      const since = new Date(hist.first_captured_at).toLocaleString();
      summary.textContent =
        `${hist.trip_count.toLocaleString()} trips tracked from ` +
        `${hist.reading_count.toLocaleString()} readings since ${since}.`;
    }
    renderHourChart(hours);
    renderLineTable(lines);
  } catch (err) {
    summary.textContent = `Could not load history: ${err.message}`;
  }
}

// ---- Trip planner -------------------------------------------------------

const planLine = document.getElementById("plan-line");
const planHour = document.getElementById("plan-hour");
const planResult = document.getElementById("plan-result");

for (let h = 0; h < 24; h += 1) {
  const option = document.createElement("option");
  option.value = h;
  option.textContent = hourLabel(h);
  if (h === 8) option.selected = true;
  planHour.appendChild(option);
}

async function loadPlan() {
  try {
    const lines = await getJson("/api/lines");
    const previous = planLine.value;
    planLine.innerHTML = "";
    lines.forEach((line) => {
      const option = document.createElement("option");
      option.value = line;
      option.textContent = line;
      planLine.appendChild(option);
    });
    if (lines.includes(previous)) planLine.value = previous;
    if (lines.length === 0) {
      planResult.textContent = "No lines tracked yet. Check back after the tracker has run for a while.";
    }
  } catch (err) {
    planResult.textContent = `Could not load lines: ${err.message}`;
  }
}

function describePlan(r) {
  const when = `${r.day_type === "weekday" ? "weekday" : "weekend"} trips on the ${r.line} line starting around ${hourLabel(r.hour)}`;

  if (!r.enough_data) {
    return `Not enough data yet for ${when}: ${r.trip_count} trips so far, and at least 10 are needed. Check back in a few days.`;
  }
  return (
    `Across ${r.trip_count} ${when} since ${r.first_trip_date}, ` +
    `${percent(r.late_rate)} finished 6 or more minutes late ` +
    `and ${percent(r.severe_rate)} finished 15 or more minutes late. ` +
    `4 in 5 trips were no more than ${r.plan_for_minutes} minutes late, so allow about that much slack.`
  );
}

document.getElementById("plan-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  planResult.textContent = "Checking…";
  const params = new URLSearchParams({
    line: planLine.value,
    day_type: document.getElementById("plan-day").value,
    hour: planHour.value,
  });
  try {
    planResult.textContent = describePlan(await getJson(`/api/reliability?${params}`));
  } catch (err) {
    planResult.textContent = `Could not check: ${err.message}`;
  }
});

// ---- Alerts -------------------------------------------------------------

async function loadAlerts() {
  const body = document.getElementById("alerts-body");
  body.innerHTML = "";
  try {
    const data = await getJson("/api/alerts");

    if (!data.enabled) {
      body.textContent = "Alerts are not turned on for this server.";
      return;
    }

    const intro = document.createElement("p");
    intro.className = "hint";
    intro.textContent =
      `Get a notification the first time a train passes ${data.threshold_minutes} minutes late. ` +
      "Install the free ntfy app, then subscribe to your line's topic below. " +
      "No account or email is needed, and topics are public, so don't treat them as private.";
    body.appendChild(intro);

    if (data.topics.length === 0) {
      body.appendChild(document.createTextNode("No lines tracked yet."));
      return;
    }

    const list = document.createElement("ul");
    list.id = "alert-list";
    data.topics.forEach((t) => {
      const item = document.createElement("li");
      const link = document.createElement("a");
      link.href = t.subscribe_url;
      link.target = "_blank";
      link.rel = "noopener";
      link.textContent = t.topic;
      item.append(`${t.line}: `, link);
      list.appendChild(item);
    });
    body.appendChild(list);
  } catch (err) {
    body.textContent = `Could not load alerts: ${err.message}`;
  }
}
