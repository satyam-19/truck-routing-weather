import math
import os
from datetime import datetime, timedelta, timezone

import requests

LOW, MODERATE, HIGH, SEVERE, NO_TRAVEL = 0, 1, 2, 3, 4
LEVEL_NAMES = ["Low", "Moderate", "High", "Severe", "No Travel"]

_cache = {}

GEOCODE_URL = "https://geocoding-api.open-meteo.com/v1/search"
ORS_URL = "https://api.heigit.org/openrouteservice/v2/directions/driving-hgv/geojson"
WEATHER_URL = "https://api.open-meteo.com/v1/forecast"

EARTH_RADIUS_MILES = 3958.8


def _haversine(lat1, lon1, lat2, lon2):
    rlat1, rlon1, rlat2, rlon2 = map(math.radians, [lat1, lon1, lat2, lon2])
    dlat = rlat2 - rlat1
    dlon = rlon2 - rlon1
    a = math.sin(dlat / 2) ** 2 + math.cos(rlat1) * math.cos(rlat2) * math.sin(dlon / 2) ** 2
    return 2 * EARTH_RADIUS_MILES * math.asin(math.sqrt(a))


def geocode(place):
    key = f"geocode:{place.strip().lower()}"
    if key in _cache:
        return _cache[key]

    resp = requests.get(GEOCODE_URL, params={"name": place, "count": 1}, timeout=30)
    resp.raise_for_status()
    results = resp.json().get("results") or []
    if not results:
        raise ValueError(f"Could not find place: {place}")

    lat = results[0]["latitude"]
    lon = results[0]["longitude"]
    _cache[key] = (lat, lon)
    return lat, lon


def _parse_ors_feature(feature):
    coords = feature["geometry"]["coordinates"]
    # ORS returns [lon, lat]
    points = [(lat, lon) for lon, lat in coords]
    summary = feature["properties"]["summary"]
    return {
        "points": points,
        "distance_miles": summary["distance"] / 1609.344,
        "duration_hours": summary["duration"] / 3600.0,
    }


def _routes_similar(a, b, threshold=0.05):
    # rough check: same distance within 5% and endpoints close
    if abs(a["distance_miles"] - b["distance_miles"]) / max(a["distance_miles"], 0.01) > threshold:
        return False
    if len(a["points"]) < 2 or len(b["points"]) < 2:
        return False
    mid_a = a["points"][len(a["points"]) // 2]
    mid_b = b["points"][len(b["points"]) // 2]
    return _haversine(mid_a[0], mid_a[1], mid_b[0], mid_b[1]) < 5.0


def _offset_point(lat, lon, bearing_deg, distance_miles):
    # move a point along a bearing by a few miles for the waypoint fallback
    br = math.radians(bearing_deg)
    lat1 = math.radians(lat)
    lon1 = math.radians(lon)
    ang = distance_miles / EARTH_RADIUS_MILES
    lat2 = math.asin(math.sin(lat1) * math.cos(ang) + math.cos(lat1) * math.sin(ang) * math.cos(br))
    lon2 = lon1 + math.atan2(
        math.sin(br) * math.sin(ang) * math.cos(lat1),
        math.cos(ang) - math.sin(lat1) * math.sin(lat2),
    )
    return math.degrees(lat2), math.degrees(lon2)


def _bearing(lat1, lon1, lat2, lon2):
    rlat1, rlon1, rlat2, rlon2 = map(math.radians, [lat1, lon1, lat2, lon2])
    dlon = rlon2 - rlon1
    x = math.sin(dlon) * math.cos(rlat2)
    y = math.cos(rlat1) * math.sin(rlat2) - math.sin(rlat1) * math.cos(rlat2) * math.cos(dlon)
    return (math.degrees(math.atan2(x, y)) + 360) % 360


def _ors_request(coords, want_alternatives=False):
    api_key = os.environ.get("ORS_API_KEY", "")
    headers = {"Authorization": api_key, "Content-Type": "application/json"}
    body = {
        "coordinates": coords,
        "units": "m",
    }
    if want_alternatives and len(coords) == 2:
        body["alternative_routes"] = {"target_count": 3, "share_factor": 0.6, "weight_factor": 1.4}

    resp = requests.post(ORS_URL, json=body, headers=headers, timeout=60)
    # alternatives are capped (~100km); fall back to a single route on that error
    if resp.status_code == 400 and want_alternatives:
        return _ors_request(coords, want_alternatives=False)
    resp.raise_for_status()
    return [_parse_ors_feature(f) for f in resp.json()["features"]]


def get_routes(origin, destination):
    # origin/destination are (lat, lon); ORS wants [lon, lat]
    start = [origin[1], origin[0]]
    end = [destination[1], destination[0]]
    routes = _ors_request([start, end], want_alternatives=True)

    if len(routes) < 3 and routes:
        main = routes[0]
        mid_idx = len(main["points"]) // 2
        mid = main["points"][mid_idx]
        # perpendicular offsets left and right of the route direction
        if mid_idx + 1 < len(main["points"]):
            nxt = main["points"][mid_idx + 1]
        else:
            nxt = main["points"][mid_idx - 1]
        br = _bearing(mid[0], mid[1], nxt[0], nxt[1])
        # try a few distances — big offsets often land nowhere routable for HGV
        for offset_miles in (10, 20, 30, 50):
            if len(routes) >= 3:
                break
            for side in (br + 90, br - 90):
                if len(routes) >= 3:
                    break
                wlat, wlon = _offset_point(mid[0], mid[1], side, offset_miles)
                try:
                    extra = _ors_request([start, [wlon, wlat], end])
                except requests.RequestException:
                    continue
                for cand in extra:
                    if any(_routes_similar(cand, existing) for existing in routes):
                        continue
                    routes.append(cand)
                    if len(routes) >= 3:
                        break

    return routes[:3]


def sample_checkpoints(route, interval_miles, departure):
    points = route["points"]
    if len(points) < 2:
        return [{
            "lat": points[0][0],
            "lon": points[0][1],
            "mile": 0.0,
            "eta": departure,
        }]

    # cumulative geometry length between consecutive points
    segs = []
    total_geom = 0.0
    for i in range(1, len(points)):
        d = _haversine(points[i - 1][0], points[i - 1][1], points[i][0], points[i][1])
        segs.append(d)
        total_geom += d

    if total_geom == 0:
        total_geom = 1.0

    route_miles = route["distance_miles"]
    duration = route["duration_hours"]

    # which route-miles we want checkpoints at
    targets = [0.0]
    m = interval_miles
    while m < route_miles:
        targets.append(float(m))
        m += interval_miles
    targets.append(route_miles)

    checkpoints = []
    for target_mile in targets:
        fraction = target_mile / route_miles if route_miles > 0 else 0.0
        target_geom = fraction * total_geom

        # walk geometry to find the point at this fraction
        walked = 0.0
        lat, lon = points[0]
        for i, seg in enumerate(segs):
            if walked + seg >= target_geom:
                if seg > 0:
                    t = (target_geom - walked) / seg
                    lat = points[i][0] + t * (points[i + 1][0] - points[i][0])
                    lon = points[i][1] + t * (points[i + 1][1] - points[i][1])
                else:
                    lat, lon = points[i]
                break
            walked += seg
        else:
            lat, lon = points[-1]

        eta = departure + timedelta(hours=duration * fraction)
        checkpoints.append({
            "lat": lat,
            "lon": lon,
            "mile": target_mile,
            "eta": eta,
        })

    return checkpoints


def fetch_weather(checkpoints):
    if not checkpoints:
        return checkpoints

    # batch unique-ish coords; Open-Meteo takes comma-separated lists
    chunk_size = 50
    weather_by_index = {}

    for start in range(0, len(checkpoints), chunk_size):
        chunk = checkpoints[start:start + chunk_size]
        lats = ",".join(str(c["lat"]) for c in chunk)
        lons = ",".join(str(c["lon"]) for c in chunk)
        cache_key = f"weather:{lats}:{lons}"

        if cache_key in _cache:
            data = _cache[cache_key]
        else:
            params = {
                "latitude": lats,
                "longitude": lons,
                "hourly": "wind_speed_10m,rain,snowfall",
                "wind_speed_unit": "mph",
                "precipitation_unit": "inch",
                "timezone": "UTC",
                "forecast_days": 3,
            }
            resp = requests.get(WEATHER_URL, params=params, timeout=60)
            resp.raise_for_status()
            data = resp.json()
            _cache[cache_key] = data

        # single location returns a dict; multiple returns a list
        if isinstance(data, list):
            locations = data
        elif "hourly" in data:
            locations = [data]
        else:
            # sometimes wrapped oddly
            locations = data if isinstance(data, list) else [data]

        for i, loc in enumerate(locations):
            weather_by_index[start + i] = loc

    result = []
    for i, cp in enumerate(checkpoints):
        loc = weather_by_index[i]
        hourly = loc["hourly"]
        times = hourly["time"]
        winds = hourly["wind_speed_10m"]
        rains = hourly["rain"]
        snows = hourly["snowfall"]

        eta = cp["eta"]
        if eta.tzinfo is None:
            eta_utc = eta.replace(tzinfo=timezone.utc)
        else:
            eta_utc = eta.astimezone(timezone.utc)

        # using the hour closest to the ETA
        best_idx = None
        best_diff = None
        for j, tstr in enumerate(times):
            t = datetime.fromisoformat(tstr).replace(tzinfo=timezone.utc)
            diff = abs((t - eta_utc).total_seconds())
            if best_diff is None or diff < best_diff:
                best_diff = diff
                best_idx = j

        if best_idx is None:
            raise ValueError("No weather forecast hours available")

        first = datetime.fromisoformat(times[0]).replace(tzinfo=timezone.utc)
        last = datetime.fromisoformat(times[-1]).replace(tzinfo=timezone.utc)
        # if ETA is outside the forecast window (with a bit of slack for nearest hour)
        if eta_utc < first - timedelta(hours=1) or eta_utc > last + timedelta(hours=1):
            raise ValueError(
                f"ETA {eta_utc.isoformat()} is outside the available forecast window "
                f"({first.isoformat()} to {last.isoformat()})"
            )

        updated = dict(cp)
        updated["wind_mph"] = winds[best_idx] if winds[best_idx] is not None else 0.0
        updated["rain_in_hr"] = rains[best_idx] if rains[best_idx] is not None else 0.0
        updated["snow_in_hr"] = snows[best_idx] if snows[best_idx] is not None else 0.0
        result.append(updated)

    return result


def classify_risk(wind_mph, rain_in_hr, snow_in_hr, load_lb):
    if wind_mph < 25:
        wind_level = LOW
    elif wind_mph < 35:
        wind_level = MODERATE
    elif wind_mph < 45:
        wind_level = HIGH
    elif wind_mph < 55:
        wind_level = SEVERE
    else:
        wind_level = NO_TRAVEL

    if rain_in_hr < 0.10:
        rain_level = LOW
    elif rain_in_hr < 0.25:
        rain_level = MODERATE
    elif rain_in_hr < 0.50:
        rain_level = HIGH
    elif rain_in_hr <= 1.00:
        rain_level = SEVERE
    else:
        rain_level = NO_TRAVEL

    if snow_in_hr < 0.5:
        snow_level = LOW
    elif snow_in_hr < 1.0:
        snow_level = MODERATE
    elif snow_in_hr < 2.0:
        snow_level = HIGH
    elif snow_in_hr <= 3.0:
        snow_level = SEVERE
    else:
        snow_level = NO_TRAVEL

    level = max(wind_level, rain_level, snow_level)

    # load rules only ever raise the level
    if wind_mph >= 55:
        level = max(level, NO_TRAVEL)
    elif 45 <= wind_mph < 55 and load_lb > 30000:
        level = max(level, NO_TRAVEL)
    elif 35 <= wind_mph < 45 and load_lb > 40000:
        level = max(level, SEVERE)

    return level


def summarize_route(checkpoints, total_miles):
    miles_by_level = {0: 0.0, 1: 0.0, 2: 0.0, 3: 0.0, 4: 0.0}
    if not checkpoints:
        return {"miles_by_level": miles_by_level, "avg_risk": 0.0}

    n = len(checkpoints)
    weighted = 0.0
    for i, cp in enumerate(checkpoints):
        # each checkpoint covers midpoint with prev to midpoint with next
        if i == 0:
            start = 0.0
        else:
            start = (checkpoints[i - 1]["mile"] + cp["mile"]) / 2.0

        if i == n - 1:
            end = total_miles
        else:
            end = (cp["mile"] + checkpoints[i + 1]["mile"]) / 2.0

        stretch = max(0.0, end - start)
        risk = cp["risk"]
        miles_by_level[risk] = miles_by_level.get(risk, 0.0) + stretch
        weighted += risk * stretch

    avg_risk = weighted / total_miles if total_miles > 0 else 0.0
    return {"miles_by_level": miles_by_level, "avg_risk": avg_risk}


def rank_routes(routes):
    def sort_key(item):
        idx, r = item
        m = r["miles_by_level"]
        return (
            m.get(NO_TRAVEL, 0.0),
            m.get(SEVERE, 0.0),
            m.get(HIGH, 0.0),
            r["avg_risk"],
            r["duration_hours"],
        )

    ranked = sorted(enumerate(routes), key=sort_key)
    return ranked[0][0]


def build_heatmap(routes, load_lb, start_time):
    all_lats = []
    all_lons = []
    for route in routes:
        for lat, lon in route["points"]:
            all_lats.append(lat)
            all_lons.append(lon)

    min_lat, max_lat = min(all_lats), max(all_lats)
    min_lon, max_lon = min(all_lons), max(all_lons)
    # pad the bbox a bit
    pad_lat = max(0.3, (max_lat - min_lat) * 0.15)
    pad_lon = max(0.3, (max_lon - min_lon) * 0.15)
    min_lat -= pad_lat
    max_lat += pad_lat
    min_lon -= pad_lon
    max_lon += pad_lon

    grid = []
    for i in range(8):
        for j in range(8):
            lat = min_lat + (max_lat - min_lat) * (i / 7.0)
            lon = min_lon + (max_lon - min_lon) * (j / 7.0)
            grid.append({"lat": lat, "lon": lon})

    lats = ",".join(str(p["lat"]) for p in grid)
    lons = ",".join(str(p["lon"]) for p in grid)
    cache_key = f"heatmap_weather:{lats}:{lons}"

    if cache_key in _cache:
        data = _cache[cache_key]
    else:
        params = {
            "latitude": lats,
            "longitude": lons,
            "hourly": "wind_speed_10m,rain,snowfall",
            "wind_speed_unit": "mph",
            "precipitation_unit": "inch",
            "timezone": "UTC",
            "forecast_days": 3,
        }
        resp = requests.get(WEATHER_URL, params=params, timeout=60)
        resp.raise_for_status()
        data = resp.json()
        _cache[cache_key] = data

    if isinstance(data, list):
        locations = data
    elif "hourly" in data:
        locations = [data]
    else:
        locations = [data]

    if start_time.tzinfo is None:
        start_utc = start_time.replace(tzinfo=timezone.utc)
    else:
        start_utc = start_time.astimezone(timezone.utc)

    points_out = []
    for idx, loc in enumerate(locations):
        hourly = loc["hourly"]
        times = hourly["time"]
        winds = hourly["wind_speed_10m"]
        rains = hourly["rain"]
        snows = hourly["snowfall"]

        # map each of the next 48 hours from start_time
        levels = []
        for h in range(48):
            target = start_utc + timedelta(hours=h)
            best_idx = 0
            best_diff = None
            for j, tstr in enumerate(times):
                t = datetime.fromisoformat(tstr).replace(tzinfo=timezone.utc)
                diff = abs((t - target).total_seconds())
                if best_diff is None or diff < best_diff:
                    best_diff = diff
                    best_idx = j

            wind = winds[best_idx] if winds[best_idx] is not None else 0.0
            rain = rains[best_idx] if rains[best_idx] is not None else 0.0
            snow = snows[best_idx] if snows[best_idx] is not None else 0.0
            levels.append(classify_risk(wind, rain, snow, load_lb))

        points_out.append({
            "lat": grid[idx]["lat"],
            "lon": grid[idx]["lon"],
            "levels": levels,
        })

    return {"points": points_out, "start": start_utc.isoformat()}
