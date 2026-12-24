"""Catalog with cached endpoint coordinates, locality names and local time zones."""
from datetime import datetime, timezone
import base64
import subprocess
import hashlib
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "v09"))
from catalog import Catalog, Neighborhoods, read_json, write_json, summarize, time_info, corrected_times, segment_ranges
from geography import reverse_place, timezone_at
from store import Store
from cruise import ordered_samples, label_unknown_areas

CACHE_VERSION = 1
MIN_DRIVE_SECONDS = 60


def visible_drive(route):
    """Keep unmeasurable recordings visible for review; exclude known short drives."""
    duration = route.get("duration_seconds")
    return duration is None or duration >= MIN_DRIVE_SECONDS


def uploadable_drive(route):
    return (route.get("state") in {"complete", "incomplete"} and route.get("start") is not None
            and route.get("duration_seconds") is not None and visible_drive(route))


class GlobalNeighborhoods(Neighborhoods):
    def lookup(self, fix):
        if not fix:
            return None
        local = super().lookup(fix)
        if local:
            return local
        result = reverse_place(fix)
        if result:
            return dict(result, timezone=timezone_at(fix) or "UTC")
        return None


class GeoCatalog(Catalog):
    gps_script = Path(__file__).parent / "cruise_path_device.py"

    def __init__(self, host, state_dir, store=None):
        super().__init__(host, state_dir)
        self.store = store or Store(state_dir)
        self.path = state_dir / "catalog-v11.json"
        self.neighborhoods = GlobalNeighborhoods()
        saved = read_json(self.path, {})
        if self.store.get("catalog_host") == host:
            self.entries = self.store.catalog()
            self.updated = self.store.get("catalog_updated")
        elif saved.get("version") == CACHE_VERSION and saved.get("host") == host:
            self.entries = saved.get("entries", {})
            self.updated = saved.get("updated")
            self.store.save_catalog(self.entries, host, self.updated)
        # Retain the old cached summaries until the first successful refresh.

    def rows(self):
        return [dict(route, start_fix=self.entries[route["id"]].get("recording", {}).get("start_fix"),
                     end_fix=self.entries[route["id"]].get("recording", {}).get("end_fix"),
                     cruise_path=self.entries[route["id"]].get("recording", {}).get("cruise_path"))
                for route in super().rows() if visible_drive(route)]

    def read_path_samples(self, route, sample_ms=5000):
        numbers = [n for first, last in route["ranges"] for n in range(first,last+1)]
        payload = base64.urlsafe_b64encode(json.dumps({"route":route["id"],"numbers":numbers,"sample_ms":sample_ms}).encode()).decode()
        result = subprocess.run(
            ["ssh", "-T", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5",
             "-o", "ServerAliveInterval=10", "-o", "ServerAliveCountMax=2",
             "--", self.host, f"cd /data/openpilot && /usr/local/venv/bin/python -B - {payload}"],
            input=self.gps_script.read_bytes(),
            capture_output=True, timeout=max(90,len(numbers)*5),
        )
        if result.returncode:
            raise OSError(f"GPS path scan failed (exit {result.returncode})")
        return json.loads(result.stdout)

    def read_cruise_path(self, route, reference):
        output = self.read_path_samples(route)
        if output["unreadable"] and not output["samples"]:
            raise OSError("No readable GPS logs for cruise")
        samples = ordered_samples(output["samples"])
        for fix in samples:
            # Use local Winnipeg polygons for all samples, avoiding network
            # geocoding requests at every point in the recorded track.
            fix["area"] = Neighborhoods.lookup(self.neighborhoods, fix)
        label_unknown_areas(samples, reference, reverse_place)
        return samples

    def collect_cruise(self, route_id, reference):
        """Cache a GPS path with the matching catalog source signature."""
        entry = self.entries[route_id]
        data = entry["recording"]
        if data.get("cruise_path") is None:
            data["cruise_path"] = self.read_cruise_path(entry["summary"], reference)
            self.store.save_catalog(self.entries, self.host, self.updated)
        return data["cruise_path"]

    def needs_description(self, route, signature):
        cached = self.entries.get(route, {})
        return cached.get("signature") != signature or "recording" not in cached

    def scan(self):
        inventory = self.remote("inventory")
        signatures = {route: hashlib.sha256(json.dumps(segments, sort_keys=True).encode()).hexdigest()
                      for route, segments in inventory.items()}
        pending = {route: [s["number"] for s in segments] for route, segments in inventory.items()
                   if self.needs_description(route, signatures[route])}
        described = {}
        route_ids = list(pending)
        for index in range(0, len(route_ids), 20):
            batch = {route: pending[route] for route in route_ids[index:index + 20]}
            described.update(self.remote("describe", batch))
        entries = {}
        for route, segments in inventory.items():
            cached = self.entries.get(route, {})
            data = described[route] if route in described else cached["recording"]
            row = cached.get("summary", {})
            ranges = segment_ranges([segment["number"] for segment in segments])
            if len(ranges) > 1 and "retained_duration" not in data:
                # Each retained run has its own real frame span. Do not count
                # elapsed time across missing one-minute directories.
                spans = [self.remote("describe", {route: list(range(first, last + 1))})[route]
                         for first, last in ranges]
                durations = [(span["end_mono"] - span["start_mono"]) / 1e9 + .05
                             if span["start_mono"] is not None and span["end_mono"] is not None
                             and span["end_mono"] >= span["start_mono"] else None for span in spans]
                data = dict(data, retained_duration=round(sum(durations), 2) if all(d is not None for d in durations) else None)
            if route in described or not row.get("start_location") or not row.get("end_location") or "retained_duration" in data:
                row = summarize(route, segments, data, self.neighborhoods)
                start_ns, end_ns, _ = corrected_times(data)
                start_zone = timezone_at(data["start_fix"])
                end_zone = timezone_at(data["end_fix"])
                # A timezone remains available even if the locality service fails.
                if start_zone or end_zone:
                    row["start"] = time_info(start_ns, {"timezone": start_zone or end_zone})
                    row["end"] = time_info(end_ns, {"timezone": end_zone or start_zone})
            if "retained_duration" in data:
                row["duration_seconds"] = data["retained_duration"]
            # Missing route boundaries or whole directories are acceptable when
            # all retained camera files and recorded time are available.
            if row["state"] != "complete":
                missing_cameras = any(row["missing_files"][name] for name in ("fcamera.hevc", "ecamera.hevc", "dcamera.hevc"))
                missing_logs = any("rlog.zst" not in segment["files"] for segment in segments)
                if (not missing_cameras and not missing_logs and row["start"] and row["end"]
                        and row["duration_seconds"] is not None):
                    row["state"] = "incomplete"
            entries[route] = {"signature": signatures[route], "recording": data, "summary": row}
        # Discover loop paths before the worker can queue their uploads.
        # If Home has not been configured, defer paths until it is saved.
        from trips import home_config, near_home
        home = home_config(self.store.get("settings", {}), self.store.get("places", []))
        if home:
            for entry in entries.values():
                row, data = entry["summary"], entry["recording"]
                if (uploadable_drive(row) and near_home(data.get("start_fix"), home)
                        and near_home(data.get("end_fix"), home)
                        and data.get("cruise_path") is None):
                    try:
                        data["cruise_path"] = self.read_cruise_path(row, home)
                    except (OSError, subprocess.SubprocessError, ValueError):
                        # Retry transient failures on the next catalog refresh.
                        continue
        updated = datetime.now(timezone.utc).isoformat()
        self.store.save_catalog(entries, self.host, updated)
        self.entries, self.updated = entries, updated
        return len(pending)
