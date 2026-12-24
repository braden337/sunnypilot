"""Permanent trip summaries, independent of the device inventory and uploads."""
from hashlib import sha256
from threading import Lock
import json

from cruise import path_inside_home
from geo_catalog import uploadable_drive
from trips import near_home, uploadable_trip

from store import encode


def legacy_trip(leg):
    """Preserve a previously discovered standalone recording without guessing groupings."""
    start = (leg.get("start_location") or {}).get("name", "Unknown area")
    end = (leg.get("end_location") or {}).get("name", "Unknown area")
    title = start if start == end else f"{start} to {end}"
    return dict(leg, id="trip-" + sha256(leg["id"].encode()).hexdigest()[:20],
                title=title[:100], display_title=title, legs=[leg], leg_ids=[leg["id"]],
                leg_count=1, stops=[end], chapter_destinations=[end],
                cruise=False, cruise_pending=False, closed=True,
                issues=[*leg.get("issues", []), "Recovered from an older catalog; original trip grouping is unavailable."])


class TripHistory:
    def __init__(self, store):
        self.store = store
        self.lock = Lock()
        with store.connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS v13_trip_history (
                       trip_id TEXT PRIMARY KEY, record TEXT NOT NULL)""")
            self.records = {key: json.loads(value) for key, value in
                            db.execute("SELECT trip_id, record FROM v13_trip_history")}

    def remember(self, trips, entries, eligible_only=True):
        updates = {}
        with self.lock:
            for trip in trips:
                if eligible_only and not uploadable_trip(trip):
                    continue
                if not trip.get("legs") or trip.get("state") == "home_only" or (trip.get("duration_seconds") or 0) < 60:
                    continue
                old = self.records.get(trip["id"])
                # Retention can shorten a route while preserving the same trip
                # ID. Keep the fullest previously discovered summary.
                if old and (old["segment_count"], old["duration_seconds"]) > (
                    trip["segment_count"], trip["duration_seconds"]
                ):
                    continue
                old_legs = {leg["id"]: leg for leg in old["legs"]} if old else {}
                legs = []
                for leg in trip["legs"]:
                    enriched = dict(leg)
                    previous = old_legs.get(leg["id"], {})
                    entry = entries.get(leg["id"])
                    if entry and entry["summary"].get("ranges") == leg.get("ranges"):
                        fallback = entry["recording"].get("cruise_path") or []
                        if fallback:
                            enriched["gps_fallback"] = [
                                {key: fix[key] for key in ("lat", "lon", "timestamp")} for fix in fallback
                            ]
                    if "gps_fallback" not in enriched and "gps_fallback" in previous:
                        enriched["gps_fallback"] = previous["gps_fallback"]
                    legs.append(enriched)
                record = dict(trip, legs=legs)
                record.pop("on_device", None)
                if record != old:
                    updates[trip["id"]] = record
            if updates:
                with self.store.connect() as db:
                    db.executemany("INSERT OR REPLACE INTO v13_trip_history VALUES (?,?)",
                                   ((key, encode(value)) for key, value in updates.items()))
                self.records.update(updates)

    def import_legacy(self, catalog, home, current_legs):
        """Recover eligible older summaries that no current trip or upload covers."""
        with self.lock:
            covered = {leg_id for trip in self.records.values() for leg_id in trip["leg_ids"]}
        covered.update(current_legs)
        for filename in ("catalog-v11.json", "catalog.json"):
            path = self.store.path.parent / filename
            try:
                saved = json.loads(path.read_text())
            except (OSError, ValueError):
                continue
            if saved.get("host") != catalog.host:
                continue
            for route_id, entry in saved.get("entries", {}).items():
                if route_id in covered:
                    continue
                covered.add(route_id)
                leg = dict(entry.get("summary", {}))
                if not uploadable_drive(leg):
                    continue
                recording = entry.get("recording", {})
                for key in ("start_fix", "end_fix"):
                    leg[key] = recording.get(key, leg.get(key))
                gps = self.store.get("v13:gps:1s:" + route_id, {})
                path = recording.get("cruise_path") or (gps.get("samples") if gps.get("host") == catalog.host else [])
                if home and near_home(leg.get("start_fix"), home) and near_home(leg.get("end_fix"), home):
                    if path_inside_home(path or [], home, leg.get("duration_seconds")):
                        continue
                self.remember([legacy_trip(leg)], {route_id: dict(entry, recording=recording)}, eligible_only=False)

    def merge(self, live):
        """Return current trips and permanent historical snapshots, with availability."""
        active = [dict(trip, on_device=True) for trip in live]
        active_ids = {trip["id"] for trip in active}
        with self.lock:
            historical = [dict(trip, on_device=False) for key, trip in self.records.items()
                          if key not in active_ids]
        return sorted(active + historical,
                      key=lambda trip: ((trip.get("start") or {}).get("epoch", 0), trip["id"]), reverse=True)
