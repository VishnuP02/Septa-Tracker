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
