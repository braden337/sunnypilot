"""Match recorded fixes against the local Winnipeg road and boundary files."""

from itertools import groupby
from math import atan2, cos, degrees, isfinite, radians
import json

DIRECTIONS = (
    "NORTHBOUND", "NORTHEASTBOUND", "EASTBOUND", "SOUTHEASTBOUND",
    "SOUTHBOUND", "SOUTHWESTBOUND", "WESTBOUND", "NORTHWESTBOUND",
)


def inside_ring(x, y, ring):
    inside = False
    previous_x, previous_y = ring[-1][:2]
    for entry in ring:
        current_x, current_y = entry[:2]
        if ((current_y > y) != (previous_y > y) and
                x < current_x + (previous_x - current_x) * (y - current_y) / (previous_y - current_y)):
            inside = not inside
        previous_x, previous_y = current_x, current_y
    return inside


def choose_timezone(fixes, boundary_path):
    polygons = []
    for feature in json.loads(boundary_path.read_text())["features"]:
        geometry = feature["geometry"]
        if geometry and geometry["type"] == "Polygon":
            polygons.append(geometry["coordinates"])
        elif geometry and geometry["type"] == "MultiPolygon":
            polygons.extend(geometry["coordinates"])
    if not all(
        any(inside_ring(fix["lon"], fix["lat"], rings[0])
            and not any(inside_ring(fix["lon"], fix["lat"], hole) for hole in rings[1:])
            for rings in polygons)
        for fix in fixes
    ):
        raise ValueError("Cannot resolve the time zone for this route with the local Winnipeg city boundary")
    return "America/Winnipeg"


def road_segments(fixes, roads_path):
    origin_lon, origin_lat = fixes[0]["lon"], fixes[0]["lat"]
    longitude_scale = 111_320 * cos(radians(origin_lat))

    def xy(lon, lat):
        return (lon - origin_lon) * longitude_scale, (lat - origin_lat) * 111_100

    positions = [xy(f["lon"], f["lat"]) for f in fixes]
    xs, ys = zip(*positions)
    left, right, bottom, top = min(xs)-80, max(xs)+80, min(ys)-80, max(ys)+80
    roads = []
    for feature in json.loads(roads_path.read_text())["features"]:
        properties = feature["properties"]
        name = (properties.get("street_name") or "").strip()
        geometry = feature["geometry"]
        if not name or not geometry or properties.get("street_qualifier") in {"Transit_Walk", "Railway"}:
            continue
        lines = geometry["coordinates"]
        if geometry["type"] == "LineString":
            lines = [lines]
        for line in lines:
            points = [xy(*point[:2]) for point in line]
            for (x1, y1), (x2, y2) in zip(points, points[1:]):
                if (max(x1, x2) < left or min(x1, x2) > right or
                        max(y1, y2) < bottom or min(y1, y2) > top):
                    continue
                dx, dy = x2-x1, y2-y1
                length2 = dx*dx + dy*dy
                if length2:
                    roads.append((name, x1, y1, dx, dy, length2, degrees(atan2(dx, dy)) % 360))
    return positions, roads


def angle_delta(first, second):
    return abs((first-second+180) % 360-180)


def candidate(fix, position, roads):
    if fix["speed"] < 2.5:
        return None

    x, y = position
    by_name = {}
    for name, ax, ay, dx, dy, length2, heading in roads:
        projection = max(0, min(1, ((x-ax)*dx+(y-ay)*dy)/length2))
        distance2 = (x-ax-projection*dx)**2 + (y-ay-projection*dy)**2
        if distance2 > 50**2:
            continue
        distance = distance2**0.5
        if angle_delta(fix["bearing"], heading) > 90:
            heading = (heading + 180) % 360
        angle = angle_delta(fix["bearing"], heading)
        result = (distance + 0.30*angle, distance, angle, heading, name)
        if name not in by_name or result < by_name[name]:
            by_name[name] = result
    candidates = sorted(by_name.values())
    if not candidates:
        return None
    score, distance, angle, heading, name = candidates[0]
    margin = candidates[1][0] - score if len(candidates) > 1 else 99
    if distance > 12 or angle > 25 or margin < 5:
        return None
    return name.upper(), DIRECTIONS[int((heading + 22.5) / 45) % 8]


def location_timeline(raw, roads_path, boundary_path):
    fixes = sorted(
        (f for segment in raw for f in segment["fixes"]
         if f["valid"] and f["fix"] and f["unix_ms"] > 0
         and all(isfinite(f[key]) for key in ("lat", "lon", "speed", "bearing"))),
        key=lambda f: f["unix_ms"],
    )
    if len(fixes) < 3:
        raise ValueError("Too few usable GPS fixes to determine location")
    zone = choose_timezone(fixes, boundary_path)
    positions, roads = road_segments(fixes, roads_path)
    labels = [candidate(fix, point, roads) for fix, point in zip(fixes, positions)]

    # Require three consistent fixes before presenting a change. This offline
    # pass backfills those fixes, so the overlay needn't wait three seconds.
    confirmed = []
    for label, run in groupby(labels):
        count = sum(1 for _ in run)
        confirmed.extend([label if count >= 3 else None] * count)

    timeline = []
    previous = None
    last_time = 0
    for fix, label in zip(fixes, confirmed):
        time = fix["unix_ms"]
        if label is None and fix["speed"] < 2.5 and time - last_time <= 1600:
            label = previous
        timeline.append((time * 1_000_000, label))
        previous, last_time = label, time
    return zone, timeline
