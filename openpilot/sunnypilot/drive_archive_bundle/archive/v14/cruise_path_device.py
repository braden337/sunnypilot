"""Read sampled GPS from retained logs on the comma, without modifying them."""
import base64
import json
import math
from pathlib import Path
import sys

from openpilot.cereal import log
import zstandard

BASE = Path("/data/media/0/realdata")
MAX_BYTES = 64 * 1024 * 1024


def fixes(path, sample_ms=5000):
    with path.open("rb") as handle, zstandard.ZstdDecompressor().stream_reader(handle) as stream:
        raw = stream.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ValueError("Log exceeds read limit")
    sampled = {}
    for event in log.Event.read_multiple_bytes(raw):
        kind = event.which()
        if kind not in ("gpsLocation", "gpsLocationExternal"):
            continue
        gps = getattr(event, kind)
        lat, lon = float(gps.latitude), float(gps.longitude)
        stamp = int(gps.unixTimestampMillis)
        if not (event.valid and gps.hasFix and stamp > 0 and math.isfinite(lat) and math.isfinite(lon)
                and -90 <= lat <= 90 and -180 <= lon <= 180 and (lat or lon)):
            continue
        accuracy = getattr(gps, "horizontalAccuracy", 0)
        if math.isfinite(accuracy) and accuracy > 50:
            continue
        sampled.setdefault(stamp // sample_ms, {"lat": lat, "lon": lon, "timestamp": stamp})
    return list(sampled.values())


def main():
    request = json.loads(base64.urlsafe_b64decode(sys.argv[1]))
    route, numbers = request["route"], request["numbers"]
    sample_ms = request.get("sample_ms", 5000)
    if sample_ms not in (1000, 5000):
        raise ValueError("Invalid GPS sampling interval")
    import re
    if not re.fullmatch(r"[0-9a-f]{8}--[0-9a-f]+", route) or any(type(n) is not int or n < 0 for n in numbers):
        raise ValueError("Invalid route or segment number")
    samples, unreadable = [], []
    for number in numbers:
        directory = BASE / f"{route}--{number}"
        found = None
        for filename in ("qlog.zst", "rlog.zst"):
            try:
                found = fixes(directory / filename, sample_ms)
            except (OSError, ValueError, RuntimeError):
                continue
            if found:
                break
        if found is None:
            unreadable.append(number)
        elif found:
            samples.extend(found)
    print(json.dumps({"samples": samples, "unreadable": unreadable}, separators=(",", ":")))


if __name__ == "__main__":
    main()
