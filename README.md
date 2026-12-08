# Weather-Aware Truck Routing

Pick an origin, destination, departure time, and load weight. The app pulls a few truck (HGV) routes, samples weather at checkpoints along each one using the ETA at that mile, scores risk, and recommends the least-bad option. There's also a weather heatmap over the trip area with a 0–48 hour slider.

## How to run

### Backend

```bash
cd backend
python3 -m venv venv
source venv/bin/activate   # Windows: venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env
# put your OpenRouteService key in .env as ORS_API_KEY=...
python manage.py runserver
```

### Frontend

```bash
cd frontend
npm install
npm run dev
```

Open http://localhost:5173. The Vite proxy sends `/api` to the Django server on port 8000.

## Env vars

- `ORS_API_KEY` — OpenRouteService API key (free tier is fine). Required for routing.

## APIs

- **Open-Meteo Geocoding** — turn place names into lat/lon. No key.
- **OpenRouteService** (`driving-hgv`) — real truck routing with alternatives. Key required.
- **Open-Meteo Forecast** — hourly wind / rain / snow at checkpoint (and heatmap) coords. No key.
- **Leaflet + OSM tiles + leaflet.heat** — map and heatmap in the browser.

## Risk scoring

Each checkpoint gets a level from wind, rain, and snow; we take the worst of the three, then apply load rules (which only ever raise the level):

| Level | Wind (mph) | Rain (in/hr) | Snow (in/hr) |
|-------|------------|--------------|--------------|
| Low | under 25 | under 0.10 | under 0.5 |
| Moderate | 25-34 | 0.10-0.25 | 0.5-1.0 |
| High | 35-44 | 0.25-0.50 | 1.0-2.0 |
| Severe | 45-54 | 0.50-1.00 | 2.0-3.0 |
| No Travel | 55+ | over 1.00 | over 3.0 |

Load bumps: wind 55+ is No Travel for any load; wind 45-54 and load over 30k lb becomes No Travel; wind 35-44 and load over 40k lb is at least Severe.

Routes are ranked by (no-travel miles, severe miles, high miles, avg risk, duration). If every route has No Travel miles we still pick the least bad one and show a warning.

## Assumptions

- Threshold edges: lower bound inclusive for each band; rain/snow No Travel is strictly above the Severe cap.
- Each checkpoint “owns” the miles from the midpoint with the previous checkpoint to the midpoint with the next (first starts at 0, last ends at total miles).
- ETA is proportional to distance along the route (`departure + duration * fraction`).
- ORS often returns fewer than 3 alternatives on longer trips. When that happens we request extra routes via a sideways waypoint near the midpoint and drop near-duplicates.
