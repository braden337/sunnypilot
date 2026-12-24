"""Discover, cache and display recorded GPS tracks."""
from cruise import distance, ordered_samples
import subprocess
import sqlite3
from threading import Event, Lock
from geo_catalog import visible_drive


def track_sections(samples, max_gap=5000):
    """Break tracks at missing recordings, invalid jumps and leg boundaries."""
    sections = []
    previous = None
    for fix in ordered_samples(samples):
        if previous is None or not 0 < fix["timestamp"] - previous["timestamp"] <= max_gap or (
            distance(previous, fix) > (fix["timestamp"] - previous["timestamp"]) / 1000 * 55
        ):
            sections.append([])
        sections[-1].append([fix["lat"], fix["lon"]])
        previous = fix
    return sections


class GPSCache:
    """Cache retained recording tracks, sharing a single reader with map requests."""

    def __init__(self, app):
        self.app = app
        self.wake = Event()
        self.reader = Lock()
        self.progress = {"cached": 0, "total": 0, "scanning": False}

    def cached(self, route_id, entry):
        value = self.app.store.get("v13:gps:1s:" + route_id, {})
        if value.get("host") == self.app.catalog.host and value.get("signature") == entry["signature"]:
            return value
        return {}

    def historical(self, route_id):
        """Use saved samples even when the source directory is gone."""
        current = self.app.store.get("v13:gps:1s:" + route_id, {})
        archive = self.app.store.get("v13:gps:archive:" + route_id, {})
        values = [value for value in (current, archive) if value.get("host") == self.app.catalog.host]
        if not values:
            return {}
        return {"samples": ordered_samples([fix for value in values for fix in value["samples"]]),
                "complete": any(value.get("complete", True) for value in values)}

    def ensure(self, route_id, entry):
        cached = self.cached(route_id, entry)
        if (cached and cached.get("complete", True)) or self.app.status != "connected":
            return cached
        # Only one GPS log scan at a time. Recheck after acquiring the reader
        # in case a background scan or selected trip already cached this leg.
        with self.reader:
            cached = self.cached(route_id, entry)
            if (cached and cached.get("complete", True)) or self.app.status != "connected":
                return cached
            try:
                output = self.app.catalog.read_path_samples(entry["summary"], sample_ms=1000)
            except (OSError, subprocess.SubprocessError, ValueError, KeyError):
                return cached
            complete = not output["unreadable"]
            samples = output["samples"]
            if not complete:
                samples = cached.get("samples", []) + samples
            value = {"host": self.app.catalog.host, "signature": entry["signature"],
                     "samples": ordered_samples(samples), "complete": complete}
            # Do not replace a current cache if retention changed during the read.
            current = self.app.catalog.entries.get(route_id)
            if current and current["signature"] == entry["signature"]:
                # Keep earlier GPS samples when the device has removed older
                # segments of this same recording.
                previous = self.historical(route_id)
                retained = ordered_samples(previous.get("samples", []) + value["samples"])
                if len(retained) > len(value["samples"]):
                    self.app.store.put("v13:gps:archive:" + route_id, {
                        "host": self.app.catalog.host, "samples": retained,
                        "complete": previous.get("complete", False)})
                self.app.store.put("v13:gps:1s:" + route_id, value)
            return value

    def scan(self):
        """Backfill all discovered visible recordings, one leg at a time."""
        entries = [(route_id, entry) for route_id, entry in self.app.catalog.entries.items()
                   if visible_drive(entry["summary"])]
        pending = []
        for route_id, entry in entries:
            value = self.cached(route_id, entry)
            if not value or not value.get("complete", True):
                pending.append((route_id, entry))
        total = len(entries)
        cached = total - len(pending)
        self.progress = {"cached": cached, "total": total, "scanning": bool(pending) and self.app.status == "connected"}
        try:
            for route_id, entry in pending:
                if self.app.status != "connected":
                    break
                current = self.app.catalog.entries.get(route_id)
                if not current or current["signature"] != entry["signature"]:
                    continue
                result = self.ensure(route_id, entry)
                if result and result.get("complete", True):
                    cached += 1
                    self.progress = {"cached": cached, "total": total, "scanning": True}
        finally:
            self.progress = {"cached": cached, "total": total, "scanning": False}

    def worker(self):
        while True:
            self.wake.wait()
            self.wake.clear()
            try:
                self.scan()
            except (OSError, ValueError, KeyError, sqlite3.Error):
                # Catalog refresh schedules the next attempt.
                continue


def map_for_trip(app, trip, cache=None):
    catalog = app.catalog
    cache = cache or GPSCache(app)
    results, stops = [], []
    names = trip.get("chapter_destinations", [])
    legs = trip["legs"]
    def stop_name(fix, location, default):
        matches = [place for place in app.places if distance(fix, place) <= place["radius"]]
        saved = min(matches, key=lambda place: (not place.get("is_home"), distance(fix, place))) if matches else None
        return ("Home" if saved.get("is_home") else saved["name"]) if saved else (location or {}).get("name", default)

    start = legs[0].get("start_fix") if legs else None
    if start:
        start_name = stop_name(start, legs[0].get("start_location"), "Start")
        stops.append({"label": start_name, "kind": "start", "leg": 0,
                      "point": [start["lat"], start["lon"]]})
    for index, leg in enumerate(legs):
        entry = catalog.entries.get(leg["id"])
        samples = []
        unavailable = False
        max_gap = 5000
        if entry and trip.get("on_device", True):
            cached = cache.ensure(leg["id"], entry)
            samples = cached.get("samples", [])
            unavailable = not cached or not cached.get("complete", True)
        else:
            cached = cache.historical(leg["id"])
            samples = cached.get("samples", [])
            unavailable = not cached or not cached.get("complete", True)
        fallback = leg.get("gps_fallback") or (entry["recording"].get("cruise_path") if entry else [])
        if not samples and fallback:
            samples = fallback
            max_gap = 12000
            unavailable = False
        sections = track_sections(samples, max_gap)
        name = names[index] if index < len(names) else stop_name(leg.get("end_fix"), leg.get("end_location"), "Unknown area")
        results.append({"id": leg["id"], "name": name, "sections": sections,
                        "unavailable": unavailable or not samples, "sample_seconds": 5 if max_gap == 12000 else 1})
        end = leg.get("end_fix")
        if end:
            stops.append({"label": name, "kind": "end" if index == len(legs) - 1 else "stop",
                          "leg": index + 1, "point": [end["lat"], end["lon"]]})
    return {"legs": results, "stops": stops}
