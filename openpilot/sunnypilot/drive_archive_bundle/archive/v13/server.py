"""Serve the v13 SvelteKit frontend through the existing v12 archive server."""
import base64
import hashlib
import mimetypes
from pathlib import Path
import re
import sys
from threading import Lock, Thread
from urllib.parse import urlsplit

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "v12"))
import server as backend
from trip_map import GPSCache, map_for_trip
from history import TripHistory
from trips import home_config

BUILD = HERE / "frontend" / "build"
PAGES = {"", "trips", "uploads", "places", "video", "settings", "youtube"}


class Archive(backend.Archive):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.gps_cache = GPSCache(self)
        self.history = TripHistory(self.store)
        initial = super().snapshot()
        self.history.remember((job["source"] for job in initial["uploads"] if job.get("source")),
                              self.catalog.entries)
        self.history.remember(initial["routes"], self.catalog.entries)
        self.history.import_legacy(self.catalog, home_config(self.settings, self.places), self.catalog.entries)

    def worker(self):
        self.gps_cache.wake.set()
        Thread(target=self.gps_cache.worker, daemon=True).start()
        super().worker()

    def refresh(self):
        count = super().refresh()
        if count is not None:
            self.history.remember(super().snapshot()["routes"], self.catalog.entries)
        self.gps_cache.wake.set()
        return count

    def snapshot(self):
        result = super().snapshot()
        result["routes"] = self.history.merge(result["routes"])
        result["leg_count"] = sum(trip["leg_count"] for trip in result["routes"])
        result["gps_cache"] = self.gps_cache.progress.copy()
        return result


def handler_for(app, port, bind="127.0.0.1"):
    Base = backend.handler_for(app, port, bind)
    map_lock = Lock()

    class Handler(Base):
        def handle(self):
            try:
                super().handle()
            except (BrokenPipeError, ConnectionResetError):
                # The browser can cancel a request while reading another trip.
                pass

        def do_GET(self):
            path = urlsplit(self.path).path
            if path.startswith("/api/trip-map/"):
                self.trip_map(path.removeprefix("/api/trip-map/"))
                return
            if path.strip("/") in PAGES or re.fullmatch(r"/trips/trip-[0-9a-f]{20}/?", path):
                file = BUILD / "index.html"
            elif path.startswith("/_app/"):
                file = (BUILD / path.lstrip("/")).resolve()
                if not file.is_relative_to(BUILD.resolve()):
                    self.reply(404, {"error": "Not found"})
                    return
            else:
                return super().do_GET()
            if not self.authorize():
                return
            if not file.is_file():
                self.reply(404, {"error": "Frontend asset not found"})
                return
            content = file.read_bytes()
            mime = mimetypes.guess_type(file.name)[0] or "application/octet-stream"
            # Permit SvelteKit's generated inline bootstrap only by its hash.
            hashes = []
            if mime == "text/html":
                for script in re.findall(rb"<script(?:\s[^>]*)?>(.*?)</script>", content, re.S):
                    digest = base64.b64encode(hashlib.sha256(script).digest()).decode()
                    hashes.append("'sha256-" + digest + "'")
            self.send_response(200)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(content)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy",
                             "default-src 'self'; script-src 'self' " + " ".join(hashes) +
                             "; img-src 'self' https://tile.openstreetmap.org data:; style-src 'self' 'unsafe-inline'; "
                             "frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
            self.end_headers()
            self.wfile.write(content)

        def trip_map(self, trip_id):
            if not self.authorize():
                return
            trip = next((trip for trip in app.snapshot()["routes"] if trip["id"] == trip_id), None)
            if not trip:
                self.reply(404, {"error": "Trip is no longer in the catalog"})
                return
            if not map_lock.acquire(blocking=False):
                self.reply(202, {"pending": True})
                return
            try:
                try:
                    data = map_for_trip(app, trip, app.gps_cache)
                except (OSError, ValueError, KeyError) as error:
                    self.reply(400, {"error": str(error)})
                else:
                    self.reply(200, data)
            finally:
                map_lock.release()

    return Handler


if __name__ == "__main__":
    if not (BUILD / "index.html").is_file():
        sys.exit("Build the v13 frontend with npm run build first.")
    backend.main(frontend_handler=handler_for, version="v13", archive_factory=Archive)
