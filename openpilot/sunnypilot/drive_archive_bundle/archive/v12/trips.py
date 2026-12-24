"""Group consecutive retained recording legs around a user-defined home."""
from hashlib import sha256
from math import asin, cos, radians, sin, sqrt, isfinite
from geo_catalog import uploadable_drive
from cruise import choose_area_entries, path_inside_home

HOME_DEFAULTS = {"join_radius": "200", "loop_title": "Cruise"}


def home_config(settings, places=()):
    try:
        join = float(settings.get("join_radius", "200"))
    except (ValueError, TypeError) as exc:
        raise ValueError("Enter a valid stop matching radius.") from exc
    if not isfinite(join) or not 10 <= join <= 2000:
        raise ValueError("Stop matching radius must be 10–2,000 metres.")
    loop_title = settings.get("loop_title", "Cruise").strip()
    if not loop_title or len(loop_title) > 100 or any(c in loop_title for c in "<>\r\n"):
        raise ValueError("Enter a valid no-stop trip title of 1–100 characters.")
    home = next((place for place in places if place.get("is_home")), None)
    return dict(home, join=join, loop_title=loop_title) if home else None


def distance(a, b):
    if not a or not b:
        return float("inf")
    lat1, lat2 = radians(a["lat"]), radians(b["lat"])
    dlat, dlon = lat2-lat1, radians(b["lon"]-a["lon"])
    h = sin(dlat/2)**2 + cos(lat1)*cos(lat2)*sin(dlon/2)**2
    return 6371000 * 2 * asin(min(1, sqrt(h)))


def near_home(fix, home):
    return distance(fix, home) <= home["radius"]


def full_trip_title(stops, round_trip=False, loop_title="Cruise", cruise_areas=()):
    if stops:
        return " + ".join(stops)
    if round_trip:
        return loop_title + (" via " + " + ".join(cruise_areas) if cruise_areas else "")
    return "Unlabelled trip"


def trip_title(stops, round_trip=False, loop_title="Cruise", cruise_areas=()):
    title = full_trip_title(stops, round_trip, loop_title, cruise_areas)
    if len(title) <= 100:
        return title
    prefix = loop_title + " via " if not stops and cruise_areas else ""
    parts = []
    for stop in stops or cruise_areas:
        if len(prefix + " + ".join(parts+[stop])) > 96:
            break
        parts.append(stop)
    return (prefix + " + ".join(parts) + " + …") if parts else title[:99] + "…"


def make_trip(legs, home, closed, places=()):
    first, last = legs[0], legs[-1]
    home_start = near_home(first.get("start_fix"), home)
    home_end = near_home(last.get("end_fix"), home)
    # The previous arrival and next departure describe the same stop.
    # Consider both GPS fixes when applying a saved place's radius, but emit
    # a single stop name even if the GPS drifts outside that radius briefly.
    endpoints = [[(first.get("start_fix"), first.get("start_location"))]]
    for index, leg in enumerate(legs):
        stop = [(leg.get("end_fix"), leg.get("end_location"))]
        if index+1 < len(legs):
            next_leg = legs[index+1]
            stop.append((next_leg.get("start_fix"), next_leg.get("start_location")))
        endpoints.append(stop)
    stops = []
    endpoint_names = []
    previous = None
    for stop in endpoints:
        if any(near_home(fix, home) for fix, _ in stop):
            endpoint_names.append("Home")
            continue
        matches = [(distance(fix, saved), saved) for fix, _ in stop for saved in places
                   if not saved.get("is_home") and distance(fix, saved) <= saved["radius"]]
        saved = min(matches, key=lambda item: item[0])[1] if matches else None
        place = next((place for _, place in stop if place), None)
        if not saved and not place:
            endpoint_names.append("Unknown area")
            continue
        name = saved["name"] if saved else place["name"]
        endpoint_names.append(name)
        key = ("saved", saved["id"]) if saved else (name.casefold(), place.get("region","").casefold())
        if key != previous:
            stops.append(name)
            previous = key
    valid = all(uploadable_drive(leg) and leg.get("start_fix") and leg.get("end_fix") for leg in legs)
    duration = sum(leg.get("duration_seconds") or 0 for leg in legs)
    state = ("review" if not valid else "open" if not closed else
             "complete" if home_start and home_end and all(leg["state"] == "complete" for leg in legs) else "incomplete")
    issues = []
    if not closed: issues.append("Awaiting return home or a subsequent trip boundary")
    if not home_start: issues.append("Trip starts away from home")
    if closed and not home_end: issues.append("Trip ends away from home")
    if any(leg["state"] != "complete" for leg in legs): issues.append("One or more recording legs are incomplete")
    if not valid: issues.append("A retained leg needs review or lacks reliable endpoint GPS")
    cruise = valid and home_start and home_end and len(legs) == 1 and not stops
    cruise_pending = cruise and any(leg.get("cruise_path") is None for leg in legs)
    area_entries = choose_area_entries([fix for leg in legs for fix in leg.get("cruise_path") or []], home,
                         [first["start_location"], last["end_location"]]) if cruise and not cruise_pending else []
    areas = [entry["name"] for entry in area_entries]
    home_only = cruise and not cruise_pending and path_inside_home(first.get("cruise_path") or [], home, duration)
    if home_only:
        state = "home_only"
        cruise = False
        issues.append("Recorded GPS path stayed within the home radius; excluded from archival")
    if cruise_pending:
        issues.append("Reading GPS to name this cruise")
    identifier = "trip-" + sha256("|".join(leg["id"] for leg in legs).encode()).hexdigest()[:20]
    return {"id": identifier, "number": first["number"] + ("–"+last["number"] if first is not last else ""),
            "legs": [{k:v for k,v in leg.items() if k not in ("cruise_path", "cruise_motion")} for leg in legs], "leg_ids": [leg["id"] for leg in legs], "leg_count": len(legs),
            "stops": stops, "cruise_areas": areas, "cruise_area_entries": area_entries,
            "chapter_destinations": endpoint_names[1:], "cruise": cruise, "cruise_pending": cruise_pending,
            "title": "Home-only recording" if home_only else trip_title(stops, cruise, home["loop_title"], areas),
            "display_title": "Home-only recording" if home_only else full_trip_title(stops, cruise, home["loop_title"], areas),
            "state": state, "closed": closed,
            "start": first["start"], "end": last["end"], "start_location": first["start_location"],
            "end_location": last["end_location"], "start_fix": first.get("start_fix"), "end_fix": last.get("end_fix"),
            "duration_seconds": round(duration,2), "segment_count": sum(leg["segment_count"] for leg in legs),
            "ranges": [], "video_bytes": sum(leg["video_bytes"] for leg in legs),
            "missing_files": {name: sum(leg["missing_files"].get(name,0) for leg in legs) for name in first["missing_files"]},
            "issues": issues, "clock_note": None}


def group_trips(legs, home, places=()):
    if home is None:
        return []
    ordered = sorted(legs, key=lambda leg: ((leg.get("start") or {}).get("epoch", 0), leg["id"]))
    trips, current = [], []
    for leg in ordered:
        if current:
            prior = current[-1]
            if near_home(leg.get("start_fix"), home) or distance(prior.get("end_fix"), leg.get("start_fix")) > home["join"]:
                trips.append(make_trip(current, home, True, places))
                current = []
        current.append(leg)
        if near_home(leg.get("end_fix"), home):
            trips.append(make_trip(current, home, True, places))
            current = []
    if current:
        trips.append(make_trip(current, home, False, places))
    return [trip for trip in reversed(trips) if trip["state"] != "home_only"]


def uploadable_trip(trip):
    return bool(trip and trip.get("on_device", True) and trip.get("closed") and not trip.get("cruise_pending") and trip.get("state") in {"complete","incomplete"}
                and 60 <= trip.get("duration_seconds",0) <= 43200
                and all(uploadable_drive(leg) for leg in trip.get("legs", [])) and trip.get("legs"))


def home_candidates(legs):
    candidates = []
    for leg in legs:
        for side in ("end","start"):
            fix, stamp = leg.get(side+"_fix"), leg.get(side)
            if fix and stamp:
                place = leg.get(side+"_location") or {"name":"Unknown area"}
                candidates.append({"lat": round(fix["lat"],6), "lon": round(fix["lon"],6),
                                   "label": f"{place['name']} · {stamp['date']} {stamp['time']} · {side} · {leg['number']}"})
    return candidates
