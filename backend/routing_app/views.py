import json
from datetime import datetime

import requests
from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from . import services


def _parse_body(request):
    try:
        body = json.loads(request.body)
    except (json.JSONDecodeError, ValueError):
        return None, JsonResponse({"error": "Request body must be valid JSON"}, status=400)

    origin = body.get("origin")
    destination = body.get("destination")
    departure = body.get("departure")
    weight_lb = body.get("weight_lb")
    interval_miles = body.get("interval_miles")

    if not origin or not isinstance(origin, str):
        return None, JsonResponse({"error": "origin is required"}, status=400)
    if not destination or not isinstance(destination, str):
        return None, JsonResponse({"error": "destination is required"}, status=400)
    if not departure or not isinstance(departure, str):
        return None, JsonResponse({"error": "departure is required (ISO datetime)"}, status=400)
    if weight_lb is None:
        return None, JsonResponse({"error": "weight_lb is required"}, status=400)
    if interval_miles not in (10, 25, 50):
        return None, JsonResponse({"error": "interval_miles must be 10, 25, or 50"}, status=400)

    try:
        weight_lb = float(weight_lb)
    except (TypeError, ValueError):
        return None, JsonResponse({"error": "weight_lb must be a number"}, status=400)

    try:
        # datetime-local often comes without timezone; treat as naive UTC-ish
        dep = datetime.fromisoformat(departure.replace("Z", "+00:00"))
    except ValueError:
        return None, JsonResponse({"error": "departure must be a valid ISO datetime"}, status=400)

    return {
        "origin": origin.strip(),
        "destination": destination.strip(),
        "departure": dep,
        "weight_lb": weight_lb,
        "interval_miles": int(interval_miles),
    }, None


@csrf_exempt
@require_POST
def analyze(request):
    data, err = _parse_body(request)
    if err:
        return err

    try:
        origin = services.geocode(data["origin"])
        destination = services.geocode(data["destination"])
    except ValueError as e:
        return JsonResponse({"error": str(e)}, status=404)
    except requests.RequestException as e:
        return JsonResponse({"error": f"Geocoding failed: {e}"}, status=502)

    try:
        routes = services.get_routes(origin, destination)
    except requests.RequestException as e:
        return JsonResponse({"error": f"Routing failed: {e}"}, status=502)

    if not routes:
        return JsonResponse({"error": "No routes found between those places"}, status=404)

    result_routes = []
    try:
        for route in routes:
            checkpoints = services.sample_checkpoints(
                route, data["interval_miles"], data["departure"]
            )
            checkpoints = services.fetch_weather(checkpoints)
            for cp in checkpoints:
                risk = services.classify_risk(
                    cp["wind_mph"], cp["rain_in_hr"], cp["snow_in_hr"], data["weight_lb"]
                )
                cp["risk"] = risk
                cp["risk_name"] = services.LEVEL_NAMES[risk]
                # serialize datetime for JSON
                cp["eta"] = cp["eta"].isoformat()

            summary = services.summarize_route(checkpoints, route["distance_miles"])
            result_routes.append({
                "points": route["points"],
                "distance_miles": route["distance_miles"],
                "duration_hours": route["duration_hours"],
                "checkpoints": checkpoints,
                "miles_by_level": summary["miles_by_level"],
                "avg_risk": summary["avg_risk"],
            })
    except ValueError as e:
        return JsonResponse({"error": str(e)}, status=400)
    except requests.RequestException as e:
        return JsonResponse({"error": f"Weather lookup failed: {e}"}, status=502)

    recommended_index = services.rank_routes(result_routes)
    all_no_travel = all(
        r["miles_by_level"].get(services.NO_TRAVEL, 0) > 0 for r in result_routes
    )

    return JsonResponse({
        "routes": result_routes,
        "recommended_index": recommended_index,
        "all_no_travel": all_no_travel,
    })


@csrf_exempt
@require_POST
def heatmap(request):
    data, err = _parse_body(request)
    if err:
        return err

    try:
        origin = services.geocode(data["origin"])
        destination = services.geocode(data["destination"])
    except ValueError as e:
        return JsonResponse({"error": str(e)}, status=404)
    except requests.RequestException as e:
        return JsonResponse({"error": f"Geocoding failed: {e}"}, status=502)

    try:
        routes = services.get_routes(origin, destination)
    except requests.RequestException as e:
        return JsonResponse({"error": f"Routing failed: {e}"}, status=502)

    if not routes:
        return JsonResponse({"error": "No routes found between those places"}, status=404)

    try:
        result = services.build_heatmap(routes, data["weight_lb"], data["departure"])
    except requests.RequestException as e:
        return JsonResponse({"error": f"Weather lookup failed: {e}"}, status=502)

    return JsonResponse(result)
