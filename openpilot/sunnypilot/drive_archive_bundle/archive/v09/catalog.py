"""Discover drives over SSH and cache their compact, location-labelled summaries."""

import base64
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from zoneinfo import ZoneInfo

HERE = Path(__file__).resolve().parent
PROJECT = HERE.parents[1]
sys.path.insert(0, str(PROJECT / "telemetry" / "v07"))
from location import inside_ring

CAMERAS = ("fcamera.hevc", "ecamera.hevc", "dcamera.hevc")
CACHE_VERSION = 2


def read_json(path, default):
    try:
        return json.loads(path.read_text())
    except FileNotFoundError:
        return default


def write_json(path, value):
    """Persist complete JSON snapshots atomically, with owner-only permissions."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as handle:
        temporary = Path(handle.name)
        try:
            json.dump(value, handle, ensure_ascii=False, indent=2, allow_nan=False)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        except BaseException:
            temporary.unlink(missing_ok=True)
            raise
    try:
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def ssh_host():
    config = (PROJECT / "comma.fish").read_text()
    match = re.search(r"^set\s+-x\s+COMMA\s+([a-zA-Z0-9._:-]+)\s*$", config, re.MULTILINE)
    if not match:
        raise ValueError("Could not read the comma address from comma.fish; use --host")
    return "comma@" + match[1]


class Neighborhoods:
    def __init__(self):
        self.features = json.loads((HERE / "winnipeg-neighbourhoods.geojson").read_text())["features"]

    def lookup(self, fix):
        if not fix:
            return None
        x, y = fix["lon"], fix["lat"]
        for feature in self.features:
            geometry = feature["geometry"]
            if not geometry:
                continue
            polygons = geometry["coordinates"]
            if geometry["type"] == "Polygon":
                polygons = [polygons]
            elif geometry["type"] != "MultiPolygon":
                continue
            for rings in polygons:
                if rings and inside_ring(x, y, rings[0]) and not any(
                    inside_ring(x, y, hole) for hole in rings[1:]
                ):
                    return {"name": feature["properties"]["name"],
                            "region": "Winnipeg, MB", "timezone": "America/Winnipeg"}
        return None


def time_info(nanos, location):
    if nanos is None:
        return None
    zone = location["timezone"] if location else "UTC"
    stamp = datetime.fromtimestamp(nanos / 1e9, tz=timezone.utc).astimezone(ZoneInfo(zone))
    return {"date": stamp.date().isoformat(), "time": stamp.strftime("%H:%M:%S"),
            "label": stamp.strftime("%a, %b %d"), "zone": zone, "epoch": nanos / 1e9}


def segment_ranges(numbers):
    ranges = []
    for number in numbers:
        if ranges and number == ranges[-1][1] + 1:
            ranges[-1][1] = number
        else:
            ranges.append([number, number])
    return ranges


def corrected_times(data):
    """A reboot may leave a stale wall clock until GPS updates it."""
    start, end = data["start"], data["end"]
    start_mono, end_mono = data["start_mono"], data["end_mono"]
    if start_mono is None or end_mono is None or end_mono < start_mono:
        return start, end, None
    if start is not None and end is not None:
        if abs((end - start) - (end_mono - start_mono)) <= 5_000_000_000:
            return start, end, None
    candidates = [(wall - mono) for wall, mono in [(start, start_mono), (end, end_mono)]
                  if wall is not None]
    fixes = [fix for fix in (data["start_fix"], data["end_fix"]) if fix]
    if not candidates:
        return None, None, "Recording clock unavailable"
    if fixes:
        def error(offset):
            return max(abs(fix["timestamp"] * 1_000_000 - fix["mono"] - offset)
                       for fix in fixes)
        offset = min(candidates, key=error)
        if error(offset) <= 5_000_000_000:
            return (start_mono + offset, end_mono + offset,
                    "Clock reconstructed from GPS-verified wall time and recording timestamps.")
        return None, None, "Recording clock inconsistent with GPS"
    if len(candidates) == 1:
        return (start_mono + candidates[0], end_mono + candidates[0],
                "Clock reconstructed from a single logged wall-time anchor.")
    return None, None, "Recording clock changed without a GPS fix to verify it"


def summarize(route, segments, data, neighborhoods):
    numbers = [segment["number"] for segment in segments]
    start_location = neighborhoods.lookup(data["start_fix"])
    end_location = neighborhoods.lookup(data["end_fix"])
    start_nanos, end_nanos, clock_note = corrected_times(data)
    # A known endpoint provides a display zone when the other endpoint cannot
    # be located. A fix outside the covered region remains explicitly UTC.
    start_zone = start_location or (end_location if not data["start_fix"] else None)
    end_zone = end_location or (start_location if not data["end_fix"] else None)
    start = time_info(start_nanos, start_zone)
    end = time_info(end_nanos, end_zone)
    duration = None
    if data["start_mono"] is not None and data["end_mono"] is not None:
        span = data["end_mono"] - data["start_mono"]
        if span >= 0:
            duration = round(span / 1e9 + 0.05, 2)

    missing = numbers[-1] + 1 - len(numbers)
    missing_files = {name: sum(name not in segment["files"] for segment in segments)
                     for name in (*CAMERAS, "qcamera.ts")}
    issues = []
    if missing:
        issues.append(f"{missing} missing segment(s)")
    if not data["start_of_route"]:
        issues.append("Route start unconfirmed")
    if not data["end_of_route"]:
        issues.append("Route end unconfirmed")
    if duration is None:
        issues.append("Recording duration unavailable")
    if start is None or end is None:
        issues.append("Recording time unconfirmed")
    if any(missing_files[name] for name in CAMERAS):
        issues.append("Missing camera files")
    return {
        "id": route, "number": route.split("--")[0], "segment_count": len(numbers),
        "ranges": segment_ranges(numbers), "missing_segments": missing,
        "start": start, "end": end, "duration_seconds": duration,
        "start_location": start_location, "end_location": end_location,
        "state": "complete" if not issues else "review",
        "issues": issues, "missing_files": missing_files,
        "video_bytes": sum(segment["files"][name][0] for segment in segments
                           for name in CAMERAS if name in segment["files"]),
        "warnings": data["warnings"], "clock_note": clock_note,
    }


class Catalog:
    device_script = HERE / "device.py"

    def __init__(self, host, state_dir):
        self.host = host
        self.path = state_dir / "catalog.json"
        self.neighborhoods = Neighborhoods()
        saved = read_json(self.path, {})
        if saved.get("version") == CACHE_VERSION and saved.get("host") == host:
            self.entries = saved.get("entries", {})
            self.updated = saved.get("updated")
        else:
            self.entries = {}
            self.updated = None

    def remote(self, mode, payload=None):
        command = f"cd /data/openpilot && /usr/local/venv/bin/python -B - {mode}"
        if payload is not None:
            command += " " + base64.urlsafe_b64encode(json.dumps(payload).encode()).decode()
        result = subprocess.run(
            ["ssh", "-T", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5",
             "-o", "ServerAliveInterval=10", "-o", "ServerAliveCountMax=2",
             "--", self.host, command],
            input=self.device_script.read_bytes(), capture_output=True, timeout=180,
        )
        if result.returncode:
            raise OSError(f"SSH {mode} failed (exit {result.returncode})")
        return json.loads(result.stdout)

    def scan(self):
        inventory = self.remote("inventory")
        signatures = {route: hashlib.sha256(json.dumps(segments, sort_keys=True).encode()).hexdigest()
                      for route, segments in inventory.items()}
        pending = {
            route: [segment["number"] for segment in segments]
            for route, segments in inventory.items()
            if self.entries.get(route, {}).get("signature") != signatures[route]
        }
        # Batching caps the remote command length when there are many routes.
        described = {}
        route_ids = list(pending)
        for index in range(0, len(route_ids), 20):
            batch = {route: pending[route] for route in route_ids[index:index + 20]}
            described.update(self.remote("describe", batch))
        entries = {}
        for route, segments in inventory.items():
            if route in described:
                summary = summarize(route, segments, described[route], self.neighborhoods)
                entries[route] = {"signature": signatures[route], "summary": summary}
            else:
                entries[route] = self.entries[route]
        updated = datetime.now(timezone.utc).isoformat()
        write_json(self.path, {"version": CACHE_VERSION, "host": self.host,
                               "entries": entries, "updated": updated})
        self.entries, self.updated = entries, updated
        return len(pending)

    def rows(self):
        result = [item["summary"] for item in self.entries.values()]
        return sorted(result, key=lambda row: (
            row["start"]["epoch"] if row["start"] else 0, row["id"]
        ), reverse=True)
