"""Read-only metadata collector run via SSH on the comma's Python environment."""

import base64
import json
import math
from pathlib import Path
import re
import sys

BASE = Path("/data/media/0/realdata")
SEGMENT = re.compile(r"([0-9a-f]{8}--[0-9a-f]+)--([0-9]{1,6})")
FILES = ("fcamera.hevc", "ecamera.hevc", "dcamera.hevc", "qcamera.ts", "qlog.zst", "rlog.zst")
MAX_RAW_BYTES = 64 * 1024 * 1024


def inventory():
    routes = {}
    for directory in BASE.iterdir():
        match = SEGMENT.fullmatch(directory.name)
        if not match or not directory.is_dir():
            continue
        files = {}
        for name in FILES:
            try:
                stat = (directory / name).stat()
            except FileNotFoundError:
                continue
            if stat.st_size:
                files[name] = [stat.st_size, stat.st_mtime_ns]
        route, number = match.groups()
        routes.setdefault(route, []).append({"number": int(number), "files": files})
    for segments in routes.values():
        segments.sort(key=lambda segment: segment["number"])
    return routes


def read_log(path):
    from openpilot.cereal import log
    import zstandard

    with path.open("rb") as handle, zstandard.ZstdDecompressor().stream_reader(handle) as stream:
        raw = stream.read(MAX_RAW_BYTES + 1)
    if len(raw) > MAX_RAW_BYTES:
        raise ValueError("Log exceeds read limit")

    anchors, init, first_frame, last_frame = [], None, None, None
    first_fix, last_fix = None, None
    sentinels = set()
    for event in log.Event.read_multiple_bytes(raw):
        kind = event.which()
        if kind == "narrowRoadEncodeIdx":
            timestamp = int(event.narrowRoadEncodeIdx.timestampEof)
            if timestamp:
                first_frame = timestamp if first_frame is None else min(first_frame, timestamp)
                last_frame = timestamp if last_frame is None else max(last_frame, timestamp)
        elif kind == "clocks" and event.clocks.wallTimeNanos:
            anchors.append((int(event.logMonoTime), int(event.clocks.wallTimeNanos)))
        elif kind == "initData" and event.initData.wallTimeNanos:
            init = (int(event.logMonoTime), int(event.initData.wallTimeNanos))
        elif kind == "sentinel":
            sentinels.add(str(event.sentinel.type))
        elif kind in ("gpsLocation", "gpsLocationExternal"):
            gps = getattr(event, kind)
            lat, lon = float(gps.latitude), float(gps.longitude)
            if (event.valid and gps.hasFix and gps.unixTimestampMillis
                    and math.isfinite(lat) and math.isfinite(lon)
                    and -90 <= lat <= 90 and -180 <= lon <= 180
                    and (lat or lon)):
                fix = {"lat": lat, "lon": lon, "timestamp": int(gps.unixTimestampMillis),
                       "mono": int(event.logMonoTime)}
                if first_fix is None or fix["timestamp"] < first_fix["timestamp"]:
                    first_fix = fix
                if last_fix is None or fix["timestamp"] > last_fix["timestamp"]:
                    last_fix = fix

    def wall_time(timestamp):
        if timestamp is None or not (anchors or init):
            return None
        mono, wall = min(anchors or [init], key=lambda item: abs(item[0] - timestamp))
        return wall + timestamp - mono

    return {
        "first_frame": first_frame, "last_frame": last_frame,
        "first_time": wall_time(first_frame), "last_time": wall_time(last_frame),
        "first_fix": first_fix, "last_fix": last_fix,
        "sentinels": sorted(sentinels),
    }


def describe(route, numbers):
    logs = {}
    warnings = []

    def segment(number):
        if number in logs:
            return logs[number]
        directory = BASE / f"{route}--{number}"
        data = None
        for name in ("qlog.zst", "rlog.zst"):
            try:
                parsed = read_log(directory / name)
            except (OSError, ValueError, RuntimeError) as exc:
                warnings.append(f"Segment {number}: {name} unavailable ({type(exc).__name__})")
                continue
            except Exception as exc:
                warnings.append(f"Segment {number}: {name} unreadable ({type(exc).__name__})")
                continue
            if data is None:
                data = parsed
            else:
                for key, value in parsed.items():
                    if data[key] is None:
                        data[key] = value
                data["sentinels"] = sorted(set(data["sentinels"]) | set(parsed["sentinels"]))
            if data["first_fix"] and data["first_frame"] and data["sentinels"]:
                break
        logs[number] = data or {}
        return logs[number]

    start, end = segment(numbers[0]), segment(numbers[-1])
    start_fix = next((fix for number in numbers[:3]
                      if (fix := segment(number).get("first_fix"))), None)
    end_fix = next((fix for number in reversed(numbers[-3:])
                    if (fix := segment(number).get("last_fix"))), None)
    return {
        "start": start.get("first_time"), "end": end.get("last_time"),
        "start_mono": start.get("first_frame"), "end_mono": end.get("last_frame"),
        "start_fix": start_fix, "end_fix": end_fix,
        "start_of_route": "startOfRoute" in start.get("sentinels", []),
        "end_of_route": "endOfRoute" in end.get("sentinels", []),
        "warnings": warnings,
    }


if __name__ == "__main__":
    if sys.argv[1] == "inventory":
        print(json.dumps(inventory(), separators=(",", ":")))
    elif sys.argv[1] == "describe":
        requested = json.loads(base64.urlsafe_b64decode(sys.argv[2]))
        result = {}
        for route, numbers in requested.items():
            if not re.fullmatch(r"[0-9a-f]{8}--[0-9a-f]+", route):
                raise ValueError("Invalid route")
            if not numbers or any(type(number) is not int or number < 0 for number in numbers):
                raise ValueError("Invalid segments")
            result[route] = describe(route, numbers)
        print(json.dumps(result, separators=(",", ":"), allow_nan=False))
