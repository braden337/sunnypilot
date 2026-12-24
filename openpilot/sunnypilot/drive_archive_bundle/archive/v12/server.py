"""Local drive archive with explicit, selected-drive private YouTube streaming."""
import argparse
from datetime import datetime, timezone
import importlib.util
from ipaddress import IPv4Address
from http.server import ThreadingHTTPServer
import json
import math
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
import threading
from urllib.parse import parse_qs, urlsplit
import uuid
import webbrowser

from pipeline import MediaError, media_source, prepare
from layout import grid_order
from youtube_auth import AuthError, YouTubeAuth
from youtube_upload import UploadError, verify_recording_date
from recovery import recover_upload, SessionExpired, Paused
from video_metadata import TITLE_DEFAULT, DESCRIPTION_DEFAULT, LEGACY_DESCRIPTION_DEFAULT, validate_description, youtube_recording_date
from fragments import save_json, prepare_job, encode_checkpoint, assemble
import shutil
import time
import fcntl

HERE = Path(__file__).resolve().parent
PROJECT = HERE.parents[1]
V09 = HERE.parent / "v09"
sys.path.insert(0, str(V09))
spec = importlib.util.spec_from_file_location("comma_archive_v09", V09 / "server.py")
v09 = importlib.util.module_from_spec(spec)
spec.loader.exec_module(v09)
from catalog import read_json, write_json, ssh_host
from geo_catalog import GeoCatalog
from store import Store
from legacy import list_v11, forget_v11
from trips import HOME_DEFAULTS, home_config, group_trips, home_candidates, uploadable_trip

ACTIVE = {"queued", "preflight", "audio", "rendering", "uploading", "recovering", "finalizing", "waiting"}


def utc_now():
    return datetime.now(timezone.utc).isoformat()


def automatic_title(trip, template=None):
    return trip["title"]


def archive_candidates(trips, jobs, channel_id):
    # A grouped trip must not automatically duplicate legs previously
    # attempted on this channel, even if retention changes its trip ID.
    attempted = {leg for job in jobs if job["channel"]["id"] == channel_id
                 for leg in job.get("source", {}).get("leg_ids", [])}
    return sorted((trip for trip in trips if uploadable_trip(trip)
                   and not attempted.intersection(trip["leg_ids"])
                   and all(leg["state"] != "incomplete" or (leg.get("end") or {}).get("epoch", float("inf")) <= time.time()-120
                           for leg in trip["legs"])),
                  key=lambda trip: (trip["start"]["epoch"], trip["id"]))


class UploadJobs:
    def __init__(self, app, auth, state_dir, store):
        self.app, self.auth = app, auth
        self.store = store
        self.root = state_dir / "v12-checkpoints"
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.lock = threading.Lock()
        self.wake = threading.Event()
        self.jobs = store.jobs()
        for job in self.jobs:
            if job["state"] in ACTIVE | {"paused", "expired"} and not uploadable_trip(job.get("source", {})):
                job.update(state="excluded", message="Excluded: trip is no longer eligible.")
            elif job["state"] in ACTIVE:
                job.update(state="paused" if job.get("pause_requested") else "queued", message="Recovering the saved upload", retry_at=0)
        self.store.save_jobs(self.jobs)
        for job in self.jobs:
            if job["state"] in {"uploaded", "canceled"}:
                self.store.clear_checkpoint(job["id"])
                shutil.rmtree(self.root/job["id"], ignore_errors=True)

    def snapshot(self):
        with self.lock:
            return [job.copy() for job in self.jobs]

    def active(self):
        with self.lock:
            return any(job["state"] in ACTIVE - {"queued","waiting"} for job in self.jobs)

    def update(self,job,**values):
        with self.lock:
            # Completion verification can race with a deliberate forget action.
            if not any(current is job for current in self.jobs):
                return
            job.update(values, modified=utc_now())
            self.store.save_jobs([job])

    def process_queue(self):
        while True:
            self.wake.clear()
            with self.lock:
                ready = next((j for j in self.jobs if j["state"] in ("queued","waiting")
                              and j.get("retry_at",0)<=time.time()),None)
                if ready:
                    ready.update(state="recovering",message="Starting saved upload")
                    self.store.save_jobs(self.jobs)
            if ready:
                self.run(ready,ready["source"])
            elif not self.schedule_next():
                self.wake.wait(5)

    def schedule_next(self):
        snapshot = self.app.snapshot()
        auth = snapshot["youtube"]
        if (not snapshot["home_configured"] or not snapshot["settings"]["auto_archive"] or snapshot["status"] != "connected"
                or not snapshot["hardware_ready"] or not auth["connected"] or not auth["channel"]):
            return False
        with self.lock:
            with self.app.lock:
                if self.app.settings != snapshot["settings"] or self.app.places != snapshot["places"]:
                    return False
            # Allow one automatic job at a time, including a waiting/paused
            # checkpoint. This preserves oldest-first ordering on recovery.
            if any(job["state"] in ACTIVE | {"paused", "expired"} for job in self.jobs):
                return False
            candidates = archive_candidates(snapshot["routes"],
                           self.jobs, auth["channel"]["id"])
            accounted = {leg for job in self.jobs if job["channel"]["id"] == auth["channel"]["id"]
                         for leg in job.get("source", {}).get("leg_ids", [])}
            oldest_pending = min((trip["start"]["epoch"] for trip in snapshot["routes"]
                                  if trip.get("cruise_pending") and not accounted.intersection(trip["leg_ids"])),
                                 default=float("inf"))
            if candidates and oldest_pending < candidates[0]["start"]["epoch"]:
                return False
            if not candidates:
                return False
            route = candidates[0]
            self.enqueue(route, automatic_title(route, snapshot["settings"]["title_template"]),
                         auth["channel"], snapshot["settings"], False, automatic=True)
            return True

    def enqueue(self, route, title, channel, settings, new_upload, automatic=False):
        """Called with the job lock held after checking for duplicate work."""
        job = {
            "id": uuid.uuid4().hex, "route": route["id"], "title": title.strip(),
            "channel": channel, "settings": settings.copy(),
            "new_upload": new_upload, "source": route, "pause_requested": False,
            "automatic": automatic, "state": "queued",
            "message": "Automatic archive queued" if automatic else "Starting selected drive",
            "created": utc_now(), "frames": 0, "total_frames": None,
            "bytes_uploaded": 0, "notes": [],
        }
        self.jobs.append(job)
        self.store.save_jobs(self.jobs)
        self.wake.set()
        return job.copy()

    def action(self, request):
        if not isinstance(request,dict) or set(request)!={"job","action"}:
            raise ValueError("Select a job and action.")
        action=request["action"]
        available=self.app.snapshot()
        with self.lock:
            job=next((j for j in self.jobs if j["id"]==request["job"]),None)
            if not job:raise ValueError("Upload job not found.")
            if action == "forget":
                if job["state"] in ACTIVE - {"queued", "waiting"}:
                    raise ValueError("Pause the current upload and wait for its checkpoint before forgetting it.")
                if not re.fullmatch(r"[0-9a-f]{32}", job["id"]):
                    raise ValueError("Invalid upload identifier.")
                with self.app.lock:
                    settings = dict(self.app.settings, auto_archive=False)
                    self.store.forget_job(job["id"], settings)
                    self.app.settings = settings
                self.jobs.remove(job)
                directory = self.root/job["id"]
                if directory.exists():
                    shutil.rmtree(directory)
                self.wake.set()
                return {"id":job["id"], "state":"forgotten"}
            if action=="pause" and job["state"] in ACTIVE:
                job["pause_requested"]=True
                if job["state"] in ("queued","waiting"):job.update(state="paused",message="Paused")
            elif action=="resume" and job["state"]=="paused":
                job.update(state="queued",pause_requested=False,retry_at=0,message="Resuming saved upload")
            elif action=="restart" and job["state"]=="expired":
                if available["status"]!="connected" or not any(
                    r["id"]==job["route"] and uploadable_trip(r) for r in available["routes"]
                ):raise ValueError("The retained source drive must be available.")
                self.store.clear_checkpoint(job["id"])
                if (self.root/job["id"]).exists():
                    shutil.rmtree(self.root/job["id"])
                job.update(state="queued",pause_requested=False,retry_at=0,bytes_uploaded=0,
                           completed_segments=0,acknowledged_segments=0,buffer_bytes=0,message="Restarting with a new upload session")
            elif action=="cancel" and job["state"] in ("paused","expired","queued","waiting"):
                job.update(state="canceled",message="Canceled by user")
                self.store.save_jobs([job])
                self.store.clear_checkpoint(job["id"])
                shutil.rmtree(self.root/job["id"],ignore_errors=True)
            else:raise ValueError("That action is unavailable for this upload.")
            self.store.save_jobs(self.jobs)
        self.wake.set()
        return job.copy()

    def start(self, request):
        if not isinstance(request, dict) or set(request) not in ({"route", "title"}, {"route", "title", "new_upload"}):
            raise ValueError("Select a route and title.")
        new_upload = request.get("new_upload", False)
        if type(new_upload) is not bool:
            raise ValueError("Invalid upload mode.")
        title = request["title"]
        if not isinstance(title, str) or not title.strip() or len(title) > 100 or re.search(r"[\x00-\x1f<>]", title):
            raise ValueError("Enter a YouTube title of 1–100 characters, without angle brackets or control characters.")
        snapshot = self.app.snapshot()
        if not snapshot["home_configured"]:
            raise ValueError("Set and save your home location first.")
        if snapshot["status"] != "connected":
            raise ValueError("Connect the comma and refresh its route catalog.")
        route = next((row for row in snapshot["routes"] if row["id"] == request["route"]), None)
        if not route or not uploadable_trip(route):
            raise ValueError("Choose an eligible drive with at least 60 seconds of retained footage.")
        auth = self.auth.snapshot()
        if not auth["connected"] or not auth["channel"]:
            raise ValueError("Connect your YouTube channel first.")
        if not snapshot["hardware_ready"]:
            raise ValueError("VideoToolbox is unavailable. Start v12 from regular macOS Terminal.")
        with self.lock:
            if any(job["route"]==route["id"] and job["state"] in ACTIVE | {"paused","expired"}
                   for job in self.jobs):
                raise ValueError("This drive already has an unfinished upload. Resume that job.")
            previous_upload = any(
                job["route"] == route["id"] and job["channel"]["id"] == auth["channel"]["id"]
                and job["state"] in ("uploaded", "interrupted", "uncertain")
                for job in self.jobs
            )
            if previous_upload and not new_upload:
                raise ValueError("This drive has a previous upload. Use Upload again to create a new private video.")
            return self.enqueue(route, title, auth["channel"], snapshot["settings"], new_upload)

    def run(self,job,route):
        if not uploadable_trip(route):
            self.update(job, state="excluded", message="Recording is unavailable or shorter than 60 seconds.")
            return
        def report(stage,message,**values):
            self.update(job,state=stage,message=message,**values)
        def pause():
            with self.lock:
                return job.get("pause_requested",False)
        try:
            if pause():raise Paused()
            self.update(job,state="recovering",message="Recovering upload checkpoints")
            if not self.app.hardware_ready:
                raise MediaError("VideoToolbox unavailable. Launch from regular Terminal.")
            with self.auth.session(job["channel"]["id"]) as session:
                video=recover_upload(session,route,job["settings"],self.app.catalog.host,
                                     self.root/job["id"],job["title"],report,pause,self.store,job["id"])
                video_id=video["id"]
                if not re.fullmatch(r"[A-Za-z0-9_-]{11}",video_id):
                    raise UploadError("Invalid video ID.")
                # Persist completion before checking metadata. A metadata
                # read failure must never cause the video to be uploaded again.
                self.update(job,state="uploaded",message="Private upload accepted by YouTube.",
                            video_id=video_id,completed=utc_now(),retry_at=0)
                date_status = verify_recording_date(session, video_id, youtube_recording_date(route))
                self.update(job, message="Private upload accepted by YouTube. " + date_status)
            self.store.clear_checkpoint(job["id"])
            shutil.rmtree(self.root/job["id"],ignore_errors=True)
        except Paused:
            self.update(job,state="paused",message="Paused at a recoverable checkpoint")
        except SessionExpired as error:
            self.update(job,state="expired",message=str(error))
        except Exception as error:
            if job["state"] == "uploaded":
                return
            retries=job.get("retries",0)+1
            # No URL or credential-bearing exception content is exposed.
            reason=str(error) if isinstance(error,(MediaError,UploadError,AuthError,ValueError)) else type(error).__name__
            if pause():
                self.update(job,state="paused",message="Paused at a recoverable checkpoint")
            else:
                self.update(job,state="waiting",message=("Waiting to retry: "+reason)[:300],
                            retries=retries,retry_at=time.time()+min(300,5*2**min(retries,6)))
        finally:
            self.auth.remember()


def hardware_available():
    try:
        result = subprocess.run([
            "ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i", "color=black:s=128x128:r=20",
            "-frames:v", "2", "-c:v", "h264_videotoolbox", "-allow_sw", "0", "-f", "null", "-"
        ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10)
        return result.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


class Archive(v09.Archive):
    catalog_class = GeoCatalog

    def __init__(self, host, state_dir, interval, client, url):
        super().__init__(host, state_dir, interval)
        self.store = Store(state_dir)
        self.catalog = self.catalog_class(host, state_dir, self.store)
        self.routes, self.updated = self.catalog.rows(), self.catalog.updated
        previous = read_json(state_dir / "settings-v11.json", self.settings)
        previous = dict(previous, auto_archive=False, **HOME_DEFAULTS)
        previous["description_template"] = previous.get("description_template", DESCRIPTION_DEFAULT)
        if "{stops}" not in previous["description_template"]:
            previous["description_template"] = "Stops: {stops}\n" + previous["description_template"]
        self.places = self.store.get("places", [])
        stored = self.store.get("settings", previous)
        if self.store.get("cruise_naming_version") is None and stored.get("loop_title") == "Tour":
            stored = dict(stored, loop_title="Cruise")
        self.settings = self.validate_preferences(stored, self.places)
        self.store.put_many({"settings":self.settings, "cruise_naming_version":1})
        self.auth = YouTubeAuth(client, url)
        self.hardware_ready = hardware_available()
        self.uploads = UploadJobs(self, self.auth, state_dir, self.store)

    @staticmethod
    def validate_preferences(values, places=()):
        description = validate_description(values.get("description_template"))
        home = {key: str(values.get(key, default)) for key, default in HOME_DEFAULTS.items()}
        configured = home_config(home, places)
        base = v09.validate_settings({k: v for k, v in values.items() if k not in {"description_template", *HOME_DEFAULTS}})
        if base["auto_archive"] and configured is None:
            raise ValueError("Set a home location before enabling automatic archival.")
        return dict(base, grid_order=grid_order(base), description_template=description, **home)

    def save(self, values):
        with self.lock:
            validated = self.validate_preferences(values, self.places)
            self.store.put("settings", validated)
            self.settings = validated
        self.uploads.wake.set()
        return validated

    def save_place(self, values):
        if not isinstance(values, dict):
            raise ValueError("Enter a named place.")
        with self.lock:
            if set(values) == {"delete"}:
                records = [place for place in self.places if place["id"] != values["delete"]]
            elif set(values) == {"id", "name", "lat", "lon", "radius", "is_home"}:
                name = values["name"]
                if not isinstance(name, str):
                    raise ValueError("Enter a valid place name.")
                name = name.strip()
                if values["lat"] == "" or values["lon"] == "":
                    raise ValueError("Select a location on the map.")
                try:
                    lat, lon, radius = (float(values[k]) for k in ("lat", "lon", "radius"))
                except (ValueError, TypeError):
                    raise ValueError("Choose valid place coordinates.") from None
                if not name or len(name) > 80 or re.search(r"[\x00-\x1f<>]", name):
                    raise ValueError("Enter a place name of 1–80 characters.")
                if not all(math.isfinite(v) for v in (lat, lon, radius)) or not (-90 <= lat <= 90 and -180 <= lon <= 180 and 10 <= radius <= 2000):
                    raise ValueError("Choose valid coordinates and a radius of 10–2,000 metres.")
                if type(values["is_home"]) is not bool:
                    raise ValueError("Invalid home setting.")
                identifier = values["id"]
                if identifier and not any(place["id"] == identifier for place in self.places):
                    raise ValueError("Saved place no longer exists.")
                if not identifier:
                    identifier = uuid.uuid4().hex
                records = [dict(place, is_home=False) if values["is_home"] else place
                           for place in self.places if place["id"] != identifier]
                records.append({"id": identifier, "name":name, "lat":lat, "lon":lon,
                                "radius":radius, "is_home":values["is_home"]})
            else:
                raise ValueError("Invalid saved place.")
            settings = self.settings
            if home_config(settings, records) is None and settings["auto_archive"]:
                settings = dict(settings, auto_archive=False)
            self.store.put_many({"places": records, "settings": settings})
            self.places, self.settings = records, settings
        self.refresh_requested.set()
        self.uploads.wake.set()
        return records

    def snapshot(self):
        result = super().snapshot()
        home = home_config(result["settings"], self.places)
        legs = result["routes"]
        result["routes"] = group_trips(legs, home, self.places)
        youtube, jobs = self.auth.snapshot(), self.uploads.snapshot()
        remaining = archive_candidates(result["routes"], jobs, youtube["channel"]["id"]) if youtube["channel"] else []
        result.update(youtube=youtube, uploads=jobs, home_configured=home is not None,
                      home_candidates=home_candidates(legs), places=self.places, home_name=home["name"] if home else None, leg_count=sum(trip["leg_count"] for trip in result["routes"]) if home else len(legs),
                      auto_pending=len(remaining), auto_next=remaining[0]["title"] if remaining else None,
                      cruise_pending_count=sum(bool(trip.get("cruise_pending")) for trip in result["routes"]),
                      upload_available=True, reupload_available=True, grid_editable=True, hardware_ready=self.hardware_ready)
        return result


def handler_for(app, port, bind="127.0.0.1"):
    Base = v09.handler_for(app, port, bind)

    class Handler(Base):
        def reply(self, status, content, content_type="application/json; charset=utf-8"):
            if not isinstance(content, bytes):
                content = json.dumps(content, ensure_ascii=False).encode()
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(content)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", "default-src 'self'; img-src 'self' https://tile.openstreetmap.org data:; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
            self.end_headers()
            self.wfile.write(content)

        def redirect_home(self):
            self.send_response(303)
            self.send_header("Location", "/")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.end_headers()

        def do_GET(self):
            path = urlsplit(self.path).path
            if path == "/oauth/callback":
                if not self.authorize():
                    return
                try:
                    app.auth.complete(parse_qs(urlsplit(self.path).query))
                except AuthError as error:
                    app.auth.set_error(str(error))
                self.redirect_home()
                return
            assets = {"/": ("index.html", "text/html"), "/style.css": ("style.css", "text/css"),
                      "/app.js": ("app.js", "text/javascript"),
                      "/leaflet.js": ("vendor/leaflet.js", "text/javascript"),
                      "/leaflet.css": ("vendor/leaflet.css", "text/css")}
            if path in assets:
                if not self.authorize():
                    return
                filename, mime = assets[path]
                self.reply(200, (HERE / filename).read_bytes(), mime + "; charset=utf-8")
                return
            super().do_GET()

        def do_POST(self):
            if self.path not in ("/api/youtube/connect", "/api/youtube/disconnect", "/api/upload", "/api/upload/action", "/api/places"):
                super().do_POST()
                return
            if not self.authorize():
                return
            if not self.same_origin():
                self.reply(403, {"error": "Use the local webpage for YouTube actions."})
                return
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= 8192 or self.headers.get_content_type() != "application/json":
                    raise ValueError("Invalid request.")
                data = json.loads(self.rfile.read(size))
                if self.path == "/api/places":
                    self.reply(200, {"places": app.save_place(data)})
                elif self.path == "/api/upload":
                    self.reply(202, {"job": app.uploads.start(data)})
                elif self.path == "/api/upload/action":
                    self.reply(200,{"job":app.uploads.action(data)})
                elif app.uploads.active():
                    raise ValueError("Wait for the current upload to finish before changing accounts.")
                elif self.path == "/api/youtube/connect":
                    if self.connection.getsockname()[0] != "127.0.0.1":
                        raise ValueError("Connect YouTube from the Mac at http://127.0.0.1:" + str(port) + "/youtube.")
                    self.reply(200, {"url": app.auth.begin()})
                else:
                    app.auth.disconnect()
                    self.reply(200, {"youtube": app.auth.snapshot()})
            except (AuthError, ValueError, TypeError) as error:
                self.reply(400, {"error": str(error)})
            except OSError:
                self.reply(500, {"error": "Could not save the requested operation."})
    return Handler


def client_path(requested):
    if requested:
        if not requested.is_file():
            raise ValueError("The specified OAuth client JSON does not exist.")
        return requested
    candidates = list(PROJECT.glob("client_secret*.json"))
    return candidates[0] if len(candidates) == 1 else None


def main(frontend_handler=None, version="v12", archive_factory=None, default_bind="127.0.0.1"):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", help="SSH user@host, defaults to comma.fish")
    parser.add_argument("--port", type=int, default=8790)
    parser.add_argument("--bind", type=IPv4Address, default=default_bind, help="IPv4 address to listen on (0.0.0.0 for all interfaces)")
    parser.add_argument("--interval", type=int, default=60)
    parser.add_argument("--no-open", action="store_true")
    parser.add_argument("--state-dir", type=Path, default=PROJECT / ".comma-archive")
    parser.add_argument("--client", type=Path, help="Google Desktop OAuth client JSON")
    parser.add_argument("--list-v11-uploads", action="store_true", help="List older local upload records")
    parser.add_argument("--forget-v11", metavar="JOB_OR_ROUTE", help="Discard matching local v11 upload records and fragments while v11 is stopped")
    parser.add_argument("--refresh-locations", action="store_true", help="Refresh the v12 location catalog without starting uploads")
    parser.add_argument("--dry-run", metavar="ROUTE", help="Render selected full route to a discarded pipe, without YouTube")
    parser.add_argument("--software-test", action="store_true", help="Software-only diagnostic, requires --dry-run")
    args = parser.parse_args()
    if not 1 <= args.port <= 65535 or args.interval < 5:
        parser.error("Use a valid port and refresh interval of at least five seconds.")
    if args.software_test and not args.dry_run:
        parser.error("--software-test is only for dry-run diagnostics.")
    if args.list_v11_uploads:
        list_v11(args.state_dir)
        return
    if args.forget_v11:
        records, backup = forget_v11(args.state_dir, args.forget_v11)
        for job in records:
            print("Forgot:",job["route"],job["title"],job["state"],job.get("video_id") or "(no confirmed video ID)")
        print("Local history backup:", backup)
        return
    host = args.host or ssh_host()
    if not re.fullmatch(r"[\w.-]+@[\w.:-]+", host):
        parser.error("--host must be an SSH user@host.")
    url = f"http://127.0.0.1:{args.port}"
    catalog_class = (archive_factory or Archive).catalog_class
    if args.refresh_locations:
        catalog = catalog_class(host, args.state_dir)
        catalog.scan()
        for row in catalog.rows():
            print(row["id"], (row["start_location"] or {}).get("name", "Unknown area"), "to",
                  (row["end_location"] or {}).get("name", "Unknown area"),
                  (row["start"] or {}).get("zone", "UTC"))
        return
    if args.dry_run:
        store = Store(args.state_dir)
        catalog = catalog_class(host, args.state_dir, store)
        catalog.scan()
        settings = store.get("settings")
        places = store.get("places", [])
        if not settings or home_config(settings, places) is None:
            parser.exit(1, "Set home in v12 before testing grouped trips.\n")
        routes = group_trips(catalog.rows(), home_config(settings, places), places)
        route = next((row for row in routes if row["id"] == args.dry_run or row["number"] == args.dry_run), None)
        if not uploadable_trip(route):
            parser.exit(1, "Eligible trip not found.\n")
        def report(stage, message, **_):
            print(stage + ": " + message, flush=True)
        with TemporaryDirectory(prefix="comma-v12-test-") as temporary:
            directory=Path(temporary)
            data=prepare_job(route,settings,host,directory,report)
            state={}
            count=0
            progress=directory/"decode-progress.txt"
            with subprocess.Popen(["ffmpeg","-nostdin","-v","error","-xerror","-i","pipe:0",
                                  "-progress",str(progress),"-f","null","-"],stdin=subprocess.PIPE) as decoder:
                try:
                    for i in range(len(data["segments"])):
                        path,n,a=encode_checkpoint(data,i,host,directory,report,args.software_test)
                        payload,state=assemble(path,state,n,a)
                        decoder.stdin.write(payload)
                        count+=len(payload)
                        path.unlink()
                        print(f"Verified checkpoint {i+1}/{len(data['segments'])}: {n} frames",flush=True)
                    decoder.stdin.close()
                    if decoder.wait():raise MediaError("Assembled video could not decode.")
                finally:
                    if decoder.poll() is None:decoder.terminate()
            stats=dict(line.split("=",1) for line in progress.read_text().splitlines() if "=" in line)
            if int(stats.get("frame",-1))!=len(data["frames"]):
                raise MediaError("Assembled playback frame count does not match.")
            print(f"Verified {len(data['frames']):,} frames and {count:,} independent-fragment bytes.")
        return
    args.state_dir.mkdir(mode=0o700,parents=True,exist_ok=True)
    lock_file=(args.state_dir/"v12.lock").open("a")
    try:fcntl.flock(lock_file,fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:parser.exit(1,"Another v12 archive is already running.\n")
    app = (archive_factory or Archive)(host, args.state_dir, args.interval, client_path(args.client), url)
    bind = str(args.bind)
    browser_url = url if bind in {"0.0.0.0", "127.0.0.1"} else f"http://{bind}:{args.port}"
    bind_handler = (frontend_handler or handler_for)(app, args.port, bind)
    with ThreadingHTTPServer((bind, args.port), bind_handler) as server:
        threading.Thread(target=app.worker, daemon=True).start()
        threading.Thread(target=app.uploads.process_queue,daemon=True).start()
        print(f"Drive archive {version}: {browser_url}/\nListening on {bind}:{args.port}\nPress Ctrl+C to stop.", flush=True)
        if not args.no_open:
            webbrowser.open(browser_url + "/")
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    try:
        main()
    except (MediaError, AuthError, ValueError, OSError) as error:
        sys.exit(f"v12: {error}")
