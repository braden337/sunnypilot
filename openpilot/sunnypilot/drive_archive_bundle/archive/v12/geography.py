"""Cached approximate place names, offline time zones and OSM road matching."""
from functools import lru_cache
from itertools import groupby
import json
import math
from pathlib import Path
import tempfile
import threading
import time
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import requests
from tzfpy import get_tz

PROJECT = Path(__file__).resolve().parents[2]
CACHE = PROJECT / ".comma-map-cache" / "v11"
AGENT = {"User-Agent": "comma-drive-archive/11 (personal driving archive)"}
ZOOM = 14
MAX_TILES = 3000
MAX_DOWNLOAD = 50_000_000
MAX_CACHE = 128 * 1024 * 1024
LOCK = threading.Lock()
last_reverse = 0.0
reverse_retry_after = 0.0


def write_cache(path, value):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", delete=False) as output:
        temporary = Path(output.name)
        try:
            json.dump(value, output, ensure_ascii=False, separators=(",", ":"))
        except BaseException:
            temporary.unlink(missing_ok=True)
            raise
    try:
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def timezone_at(fix):
    if not fix:
        return None
    try:
        name = get_tz(fix["lon"], fix["lat"])
        ZoneInfo(name)
        return name
    except (ValueError, TypeError, ZoneInfoNotFoundError):
        return None


def reverse_place(fix):
    """Query a roughly kilometer-wide cell for locality names, not an address."""
    global last_reverse, reverse_retry_after
    lat, lon = round(fix["lat"], 2), round(fix["lon"], 2)
    path = CACHE / "places" / f"{lat:.2f}_{lon:.2f}.json"
    with LOCK:
        if path.is_file():
            return json.loads(path.read_text())
        now = time.monotonic()
        if now < reverse_retry_after:
            return None
        time.sleep(max(0, 1.1 - (now - last_reverse)))
        try:
            response = requests.get("https://nominatim.openstreetmap.org/reverse",
                params={"lat": lat, "lon": lon, "zoom": 12, "format": "jsonv2", "addressdetails": 1},
                headers=AGENT, timeout=(5, 15))
            response.raise_for_status()
            address = response.json().get("address", {})
        except (requests.RequestException, ValueError):
            reverse_retry_after = time.monotonic() + 300
            return None
        finally:
            last_reverse = time.monotonic()
        # Prefer settlement names; use the municipality when no place is named.
        name = next((address.get(key) for key in ("city", "town", "village", "hamlet", "municipality", "county", "state")
                     if address.get(key)), None)
        if not name:
            return None
        name = name.removeprefix("Rural Municipality of ")
        region = ", ".join(dict.fromkeys(x for x in (address.get("state"), address.get("country")) if x and x != name))
        result = {"name": name, "region": region}
        write_cache(path, result)
        return result


def valid_fixes(raw):
    return sorted((fix for segment in raw for fix in segment["fixes"]
                   if fix["valid"] and fix["fix"] and fix["unix_ms"] > 0
                   and all(math.isfinite(fix[k]) for k in ("lat", "lon", "speed", "bearing"))
                   and -90 <= fix["lat"] <= 90 and -180 <= fix["lon"] <= 180
                   and (fix["lat"] or fix["lon"])), key=lambda fix: fix["unix_ms"])


def timezone_timeline(fixes, initial):
    changes = []
    previous = initial
    for fix in fixes:
        zone = timezone_at(fix)
        if zone and zone != previous:
            changes.append([fix["unix_ms"] * 1_000_000, zone])
            previous = zone
    return changes


def fractional_tile(lon, lat):
    n = 2 ** ZOOM
    lat = max(-85.05112878, min(85.05112878, lat))
    x = (lon + 180) / 360 * n
    y = (1 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2 * n
    return x, y


def degree_point(x, y):
    n = 2 ** ZOOM
    return x / n * 360 - 180, math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * y / n))))


def varints(data):
    value = shift = 0
    for byte in data:
        value |= (byte & 127) << shift
        if byte < 128:
            yield value
            value = shift = 0
        else:
            shift += 7
            if shift >= 70:
                raise ValueError("Invalid vector tile varint")
    if shift:
        raise ValueError("Truncated vector tile varint")


def fields(data):
    """Parse the protobuf wire fields used by Mapbox vector tiles."""
    pos = 0
    def number():
        nonlocal pos
        start = pos
        while pos < len(data) and data[pos] >= 128:
            pos += 1
        if pos == len(data):
            raise ValueError("Truncated vector tile")
        pos += 1
        return next(varints(data[start:pos]))
    while pos < len(data):
        key = number()
        tag, wire = key >> 3, key & 7
        if wire == 0:
            value = number()
        elif wire in (1, 2, 5):
            length = number() if wire == 2 else (8 if wire == 1 else 4)
            value = data[pos:pos + length]
            pos += length
            if pos > len(data):
                raise ValueError("Truncated vector tile field")
        else:
            raise ValueError("Unsupported vector tile wire type")
        yield tag, value


def decode_roads(data, tile_x, tile_y):
    roads = []
    for tag, layer in fields(data):
        if tag != 3:
            continue
        members = list(fields(layer))
        if next((v for k, v in members if k == 1), b"") != b"transportation_name":
            continue
        keys = [v.decode("utf-8") for k, v in members if k == 3]
        values = [next((v.decode("utf-8") for k, v in fields(value) if k == 1), "")
                  for key, value in members if key == 4]
        extent = next((v for k, v in members if k == 5), 4096)
        for key, value in members:
            if key != 2:
                continue
            feature = dict(fields(value))
            if feature.get(3) != 2:
                continue
            tags = list(varints(feature.get(2, b"")))
            attrs = {keys[k]: values[v] for k, v in zip(tags[::2], tags[1::2])}
            name = attrs.get("name") or attrs.get("ref")
            if not name or attrs.get("class") in {"rail", "transit", "path", "ferry", "aerialway"}:
                continue
            commands = iter(varints(feature.get(4, b"")))
            x = y = 0
            line = []
            for command in commands:
                kind, count = command & 7, command >> 3
                if kind not in (1, 2):
                    raise ValueError("Unsupported vector road geometry")
                for _ in range(count):
                    dx, dy = next(commands), next(commands)
                    x += (dx >> 1) ^ -(dx & 1)
                    y += (dy >> 1) ^ -(dy & 1)
                    if kind == 1:
                        if len(line) > 1:
                            roads.append((name, line))
                        line = []
                    line.append(degree_point(tile_x + x / extent, tile_y + y / extent))
            if len(line) > 1:
                roads.append((name, line))
    return roads


class RoadTiles:
    def __init__(self):
        self.template = None
        self.downloaded = 0
        self.bytes = 0
        self.failed = False
        self.path = CACHE / "roads"

    def fetch(self, x, y):
        n = 2 ** ZOOM
        x %= n
        if not 0 <= y < n:
            return []
        path = self.path / f"{ZOOM}-{x}-{y}.json"
        if path.is_file():
            return json.loads(path.read_text())
        if self.failed or self.downloaded >= MAX_TILES or self.bytes >= MAX_DOWNLOAD:
            return []
        try:
            if self.template is None:
                response = requests.get("https://tiles.openfreemap.org/planet", headers=AGENT, timeout=(5, 15))
                response.raise_for_status()
                self.template = response.json()["tiles"][0]
                url = urlsplit(self.template)
                if url.scheme != "https" or url.hostname != "tiles.openfreemap.org":
                    raise ValueError("Unexpected map tile server")
            url = self.template.format(z=ZOOM, x=x, y=y)
            response = requests.get(url, headers=AGENT, timeout=(5, 15))
            response.raise_for_status()
            self.downloaded += 1
            self.bytes += len(response.content)
            if self.bytes > MAX_DOWNLOAD:
                self.failed = True
                return []
            roads = decode_roads(response.content, x, y)
            write_cache(path, roads)
            return roads
        except (requests.RequestException, ValueError, KeyError, IndexError, StopIteration):
            # Do not hammer the server or mistake temporary failure for a blank tile.
            self.failed = True
            return []

    def trim(self):
        if not self.path.exists():
            return
        files = sorted(self.path.glob("*.json"), key=lambda p: p.stat().st_mtime)
        size = sum(p.stat().st_size for p in files)
        for path in files:
            if size <= MAX_CACHE:
                break
            size -= path.stat().st_size
            path.unlink(missing_ok=True)


def road_timeline(fixes, matcher):
    """Match coordinates locally, using at most a few map tiles per fix."""
    tiles = RoadTiles()

    @lru_cache(maxsize=24)
    def tile_roads(x, y):
        origin_lon, origin_lat = degree_point(x + .5, y + .5)
        scale = 111_320 * math.cos(math.radians(origin_lat))
        def xy(lon, lat):
            return (lon - origin_lon) * scale, (lat - origin_lat) * 111_100
        roads = []
        for name, points in tiles.fetch(x, y):
            for a, b in zip(points, points[1:]):
                ax, ay = xy(*a)
                bx, by = xy(*b)
                dx, dy = bx - ax, by - ay
                length2 = dx * dx + dy * dy
                if length2:
                    roads.append((name, ax, ay, dx, dy, length2, math.degrees(math.atan2(dx, dy)) % 360))
        return xy, roads

    labels = []
    for fix in fixes:
        if fix["speed"] < 2.5:
            labels.append(None)
            continue
        x, y = fractional_tile(fix["lon"], fix["lat"])
        # The vector tile includes buffered street geometry at the edge.
        xy, roads = tile_roads(math.floor(x), math.floor(y))
        label = matcher(fix, xy(fix["lon"], fix["lat"]), roads)
        if label and label[0].strip().isdigit():
            label = (f"ROUTE {label[0].strip()}", label[1])
        labels.append(label)
    confirmed = []
    for label, run in groupby(labels):
        count = sum(1 for _ in run)
        confirmed.extend([label if count >= 3 else None] * count)
    timeline, previous, last_time = [], None, 0
    for fix, label in zip(fixes, confirmed):
        stamp = fix["unix_ms"]
        if label is None and fix["speed"] < 2.5 and stamp - last_time <= 1600:
            label = previous
        timeline.append([stamp * 1_000_000, label])
        previous, last_time = label, stamp
    tiles.trim()
    return timeline, tiles.failed
