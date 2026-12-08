import { useEffect, useMemo, useState } from "react";
import {
  CircleMarker,
  MapContainer,
  Polyline,
  Popup,
  TileLayer,
  useMap,
} from "react-leaflet";
import L from "leaflet";
import "leaflet.heat";

const RISK_COLORS = ["#2ecc71", "#f1c40f", "#e67e22", "#e74c3c", "#1a1a1a"];
const LEVEL_NAMES = ["Low", "Moderate", "High", "Severe", "No Travel"];
const ROUTE_COLORS = ["#2563eb", "#7c3aed", "#0891b2"];

function FitBounds({ routes, selected }) {
  const map = useMap();
  useEffect(() => {
    if (!routes || routes.length === 0) return;
    const pts = [];
    routes.forEach((r) => r.points.forEach((p) => pts.push([p[0], p[1]])));
    if (pts.length) {
      map.fitBounds(pts, { padding: [40, 40] });
    }
  }, [map, routes, selected]);
  return null;
}

function HeatLayer({ points }) {
  const map = useMap();

  useEffect(() => {
    if (!points || points.length === 0) return;

    const layer = L.heatLayer(points, {
      radius: 35,
      blur: 25,
      maxZoom: 10,
      max: 1.0,
      gradient: {
        0.0: "#2ecc71",
        0.25: "#f1c40f",
        0.5: "#e67e22",
        0.75: "#e74c3c",
        1.0: "#1a1a1a",
      },
    });
    layer.addTo(map);

    return () => {
      map.removeLayer(layer);
    };
  }, [map, points]);

  return null;
}

function defaultDeparture() {
  const d = new Date();
  d.setMinutes(0, 0, 0);
  // datetime-local wants YYYY-MM-DDTHH:MM
  const pad = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

export default function App() {
  const [origin, setOrigin] = useState("Denver, CO");
  const [destination, setDestination] = useState("Salt Lake City, UT");
  const [departure, setDeparture] = useState(defaultDeparture);
  const [weightLb, setWeightLb] = useState(30000);
  const [intervalMiles, setIntervalMiles] = useState(25);

  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [result, setResult] = useState(null);
  const [heatmap, setHeatmap] = useState(null);
  const [selected, setSelected] = useState(null);
  const [hour, setHour] = useState(0);

  // rebuild heat intensities for the selected hour without refetching
  const heatPoints = useMemo(() => {
    if (!heatmap) return [];
    const h = Math.min(hour, 47);
    return heatmap.points.map((p) => [p.lat, p.lon, (p.levels[h] ?? 0) / 4]);
  }, [heatmap, hour]);

  const sliderLabel = useMemo(() => {
    if (!heatmap?.start) return `+${hour}h`;
    const start = new Date(heatmap.start);
    const t = new Date(start.getTime() + hour * 3600 * 1000);
    return t.toLocaleString(undefined, {
      month: "short",
      day: "numeric",
      hour: "numeric",
      minute: "2-digit",
    });
  }, [heatmap, hour]);

  async function onSubmit(e) {
    e.preventDefault();
    setLoading(true);
    setError("");
    setResult(null);
    setHeatmap(null);
    setHour(0);

    const body = {
      origin,
      destination,
      departure: new Date(departure).toISOString(),
      weight_lb: Number(weightLb),
      interval_miles: Number(intervalMiles),
    };

    try {
      const analyzeRes = await fetch("/api/analyze", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      const analyzeData = await analyzeRes.json();
      if (!analyzeRes.ok) {
        throw new Error(analyzeData.error || "Analyze failed");
      }

      setResult(analyzeData);
      setSelected(analyzeData.recommended_index);

      const heatRes = await fetch("/api/heatmap", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      const heatData = await heatRes.json();
      if (!heatRes.ok) {
        throw new Error(heatData.error || "Heatmap failed");
      }
      setHeatmap(heatData);
    } catch (err) {
      setError(err.message || "Something went wrong");
    } finally {
      setLoading(false);
    }
  }

  function milesByLevel(route) {
    const m = route.miles_by_level || {};
    return [0, 1, 2, 3, 4].map((lvl) => ({
      lvl,
      miles: Number(m[lvl] ?? m[String(lvl)] ?? 0),
    }));
  }

  return (
    <div className="app">
      <aside className="sidebar">
        <h1>Truck Route Weather</h1>
        <p className="sub">
          Compare HGV routes with weather risk along the way.
        </p>

        <form onSubmit={onSubmit} className="form">
          <label>
            Origin
            <input
              value={origin}
              onChange={(e) => setOrigin(e.target.value)}
              required
            />
          </label>
          <label>
            Destination
            <input
              value={destination}
              onChange={(e) => setDestination(e.target.value)}
              required
            />
          </label>
          <label>
            Departure
            <input
              type="datetime-local"
              value={departure}
              onChange={(e) => setDeparture(e.target.value)}
              required
            />
          </label>
          <label>
            Load weight (lb)
            <input
              type="number"
              min="0"
              step="100"
              value={weightLb}
              onChange={(e) => setWeightLb(e.target.value)}
              required
            />
          </label>
          <label>
            Checkpoint interval
            <select
              value={intervalMiles}
              onChange={(e) => setIntervalMiles(Number(e.target.value))}
            >
              <option value={10}>10 miles</option>
              <option value={25}>25 miles</option>
              <option value={50}>50 miles</option>
            </select>
          </label>
          <button type="submit" disabled={loading}>
            {loading ? "Analyzing..." : "Find routes"}
          </button>
        </form>

        {error && <div className="error">{error}</div>}

        {result?.all_no_travel && (
          <div className="warning">
            Every route has No Travel segments. The recommendation is the least
            bad option, but travel is not advised.
          </div>
        )}

        {result && (
          <div className="route-list">
            <h2>Routes</h2>
            {result.routes.map((route, i) => {
              const isRec = i === result.recommended_index;
              const isSel = i === selected;
              return (
                <button
                  type="button"
                  key={i}
                  className={`route-card ${isSel ? "selected" : ""}`}
                  onClick={() => setSelected(i)}
                >
                  <div className="route-card-top">
                    <strong>Route {i + 1}</strong>
                    {isRec && <span className="badge">Recommended</span>}
                  </div>
                  <div className="route-meta">
                    {route.distance_miles.toFixed(0)} mi ·{" "}
                    {route.duration_hours.toFixed(1)} hr · avg risk{" "}
                    {route.avg_risk.toFixed(2)}
                  </div>
                  <div className="level-bars">
                    {milesByLevel(route).map(({ lvl, miles }) =>
                      miles > 0.5 ? (
                        <span key={lvl} style={{ color: RISK_COLORS[lvl] }}>
                          {LEVEL_NAMES[lvl]}: {miles.toFixed(0)} mi
                        </span>
                      ) : null
                    )}
                  </div>
                </button>
              );
            })}
          </div>
        )}

        {heatmap && (
          <div className="heatmap-controls">
            <h2>Weather heatmap</h2>
            <label>
              Hour offset: {hour} ({sliderLabel})
              <input
                type="range"
                min={0}
                max={48}
                value={hour}
                onChange={(e) => setHour(Number(e.target.value))}
              />
            </label>
          </div>
        )}
      </aside>

      <main className="map-wrap">
        <MapContainer
          center={[39.5, -98.35]}
          zoom={5}
          className="map"
          scrollWheelZoom
        >
          <TileLayer
            attribution='&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a>'
            url="https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png"
          />

          {result && <FitBounds routes={result.routes} selected={selected} />}

          {heatmap && <HeatLayer points={heatPoints} />}

          {result?.routes.map((route, i) => {
            const isRec = i === result.recommended_index;
            const isSel = i === selected;
            const weight = isSel ? (isRec ? 7 : 5) : isRec ? 5 : 3;
            const opacity = isSel || isRec ? 0.95 : 0.45;
            return (
              <Polyline
                key={`route-${i}`}
                positions={route.points.map((p) => [p[0], p[1]])}
                pathOptions={{
                  color: ROUTE_COLORS[i % ROUTE_COLORS.length],
                  weight,
                  opacity,
                }}
                eventHandlers={{ click: () => setSelected(i) }}
              />
            );
          })}

          {result?.routes.map((route, i) =>
            route.checkpoints.map((cp, j) => (
              <CircleMarker
                key={`cp-${i}-${j}`}
                center={[cp.lat, cp.lon]}
                radius={selected === i ? 8 : 6}
                pathOptions={{
                  color: "#fff",
                  weight: 1,
                  fillColor: RISK_COLORS[cp.risk] || "#888",
                  fillOpacity: selected === i ? 0.95 : 0.7,
                }}
              >
                <Popup>
                  <div>
                    <strong>
                      Route {i + 1} · Mile {cp.mile.toFixed(0)}
                    </strong>
                    <br />
                    ETA: {new Date(cp.eta).toLocaleString()}
                    <br />
                    Wind: {cp.wind_mph?.toFixed?.(1) ?? cp.wind_mph} mph
                    <br />
                    Rain: {cp.rain_in_hr?.toFixed?.(2) ?? cp.rain_in_hr} in/hr
                    <br />
                    Snow: {cp.snow_in_hr?.toFixed?.(2) ?? cp.snow_in_hr} in/hr
                    <br />
                    Risk: {cp.risk_name}
                  </div>
                </Popup>
              </CircleMarker>
            ))
          )}
        </MapContainer>
      </main>
    </div>
  );
}
