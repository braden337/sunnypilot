"""Deterministic cruise title selection using recorded GPS and local area labels."""
from collections import defaultdict
from math import asin, cos, radians, sin, sqrt


def distance(a, b):
    if not a or not b:
        return float("inf")
    lat1, lat2 = radians(a["lat"]), radians(b["lat"])
    dlat, dlon = lat2-lat1, radians(b["lon"]-a["lon"])
    h = sin(dlat/2)**2 + cos(lat1)*cos(lat2)*sin(dlon/2)**2
    return 6371000 * 2 * asin(min(1, sqrt(h)))


def area_key(place):
    return (place["name"].strip().casefold(), place.get("region", "").strip().casefold())


def ordered_samples(samples):
    # Ignore duplicate GPS samples at segment joins.
    unique = {fix["timestamp"]: fix for fix in samples}
    return sorted(unique.values(), key=lambda fix: fix["timestamp"])


def traveled_weights(samples):
    """Attribute traveled distance to the GPS areas, excluding absent minutes."""
    weights = [0.0] * len(samples)
    for index, (a, b) in enumerate(zip(samples, samples[1:])):
        elapsed = (b["timestamp"] - a["timestamp"])/1000
        if not 0 < elapsed <= 12:
            continue
        meters = distance(a, b)
        if meters > elapsed*55:
            continue
        weights[index] += meters/2
        weights[index+1] += meters/2
    return weights


def path_inside_home(samples, home, duration):
    """Exclude recordings whose verified GPS path stays entirely in Home."""
    samples = ordered_samples(samples)
    if len(samples) < 3 or not duration:
        return False
    if any(distance(fix, home) > home["radius"] for fix in samples):
        return False
    # A handful of endpoint fixes alone cannot establish where a cruise went.
    coverage = sum((b["timestamp"]-a["timestamp"])/1000 for a,b in zip(samples,samples[1:])
                   if 0 < b["timestamp"]-a["timestamp"] <= 12000)
    return coverage >= duration*.8


def choose_area_entries(samples, home, home_locations, limit=3):
    samples = ordered_samples(samples)
    excluded = {area_key(place) for place in home_locations if place}
    areas = {}
    farthest = None
    for fix, weight in zip(samples, traveled_weights(samples)):
        place = fix.get("area")
        if not place or not place.get("name") or area_key(place) in excluded:
            continue
        away = distance(fix, home)
        if away <= home["radius"]:
            continue
        key = area_key(place)
        summary = areas.setdefault(key, {"name": place["name"], "distance": 0.0,
                                         "first": fix["timestamp"], "farthest": 0.0})
        summary["distance"] += weight
        summary["farthest"] = max(summary["farthest"], away)
        if farthest is None or away > areas[farthest]["farthest"]:
            farthest = key
    if not areas:
        return []
    ranking = sorted(areas, key=lambda key: (-areas[key]["distance"], areas[key]["first"], key))
    selected = [farthest] + [key for key in ranking if key != farthest][:limit-1]
    return [{"name": areas[key]["name"], "timestamp": areas[key]["first"]}
            for key in sorted(selected, key=lambda key: (areas[key]["first"], key))]


def choose_areas(samples, home, home_locations, limit=3):
    return [entry["name"] for entry in choose_area_entries(samples, home, home_locations, limit)]


def label_unknown_areas(samples, reference, reverse_lookup, maximum=3):
    """At most three representative coarse locality requests for an out-of-city cruise."""
    # Rank geographic groups by traveled distance. The most distant unknown
    # location is retained even if little time was spent there.
    weights = traveled_weights(samples)
    groups = defaultdict(list)
    for fix, weight in zip(samples, weights):
        if not fix.get("area"):
            key = (round(fix["lat"], 1), round(fix["lon"], 1))
            groups[key].append((fix, weight))
    if not groups:
        return
    farthest = max(groups, key=lambda key: max(distance(fix, reference) for fix, _ in groups[key]))
    ranking = sorted(groups, key=lambda key: (-sum(weight for _, weight in groups[key]), key))
    selected = [farthest] + [key for key in ranking if key != farthest][:maximum-1]
    for key in selected:
        group = groups[key]
        # The furthest point must actually be named, rather than an arbitrary
        # centroid in a different municipality.
        fix = max(group, key=lambda entry: distance(entry[0], reference))[0] if key == farthest else max(group, key=lambda entry: entry[1])[0]
        area = reverse_lookup(fix)
        if area:
            fix["area"] = area
            # Assign only neighboring points in the same coarse lookup cell;
            # never claim a whole 10 km square is one locality.
            cell = (round(fix["lat"], 2), round(fix["lon"], 2))
            for candidate, _ in group:
                if (round(candidate["lat"], 2), round(candidate["lon"], 2)) == cell:
                    candidate["area"] = area
