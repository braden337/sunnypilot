"""V15 standalone comma 3X archive server."""
import base64
import importlib.util
from ipaddress import IPv4Address, IPv4Network
import json
import os
from pathlib import Path
from threading import Lock
import subprocess
import sys
import tempfile
import time

HERE=Path(__file__).resolve().parent
ROOT=Path(os.environ.get("COMMA_ARCHIVE_ROOT","/data/comma-archive"))
sys.path.insert(0,str(HERE.parent/"v14"))
spec=importlib.util.spec_from_file_location("comma_v14",HERE.parent/"v14"/"server.py")
v14=importlib.util.module_from_spec(spec)
spec.loader.exec_module(v14)
backend=v14.v13.backend

import fragments
import hardware
import pipeline
import parallel_upload
import geography
from cruise import distance
from trip_map import track_sections
from offline_roads import OfflineRoadTiles
from google.oauth2.credentials import Credentials
from youtube_auth import YouTubeAuth
from hardware import CODEC, media_source, offroad
from power import performance_lease
from openpilot.sunnypilot.system.drive_archive_auth import device_client_status, save_device_client


def local_command(host):
    return ["/bin/bash","-c"]


class LocalCatalog(v14.CompatibleCatalog):
    def remote(self, mode, payload=None):
        args=[sys.executable,"-B","-",mode]
        if payload is not None:
            args.append(base64.urlsafe_b64encode(json.dumps(payload).encode()).decode())
        result=subprocess.run(args,input=self.device_script.read_bytes(),cwd="/data/openpilot",
                              capture_output=True,timeout=180,check=True)
        data=json.loads(result.stdout)
        if mode=="describe":
            for record in data.values():
                record["reader_version"]=14
        return data

    def read_path_samples(self, route, sample_ms=5000):
        numbers=[n for first,last in route["ranges"] for n in range(first,last+1)]
        payload=base64.urlsafe_b64encode(json.dumps({"route":route["id"],"numbers":numbers,"sample_ms":sample_ms}).encode()).decode()
        result=subprocess.run([sys.executable,"-B","-",payload],input=self.gps_script.read_bytes(),
                              cwd="/data/openpilot",capture_output=True,timeout=max(90,len(numbers)*5),check=True)
        return json.loads(result.stdout)


class FileAuthorization:
    def __init__(self,path):
        self.path=path

    def read(self):
        return json.loads(self.path.read_text()) if self.path.is_file() else None

    def save(self,value):
        self.path.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
        with tempfile.NamedTemporaryFile(mode="w",dir=self.path.parent,delete=False) as out:
            name=Path(out.name)
            try:
                json.dump(value,out)
                out.flush()
                os.fsync(out.fileno())
                os.replace(name,self.path)
            finally:
                name.unlink(missing_ok=True)

    def delete(self):
        self.path.unlink(missing_ok=True)


MANAGED = os.environ.get("COMMA_ARCHIVE_MANAGED") == "1"


def archival_allowed():
    if not offroad():
        return False
    if not MANAGED:
        return True
    try:
        permit = float((ROOT / "state" / "managed-permit").read_text())
        return (ROOT / "state" / "enabled").is_file() and 0 <= time.monotonic() - permit < 3
    except (OSError, ValueError):
        return False


class UploadJobs(backend.UploadJobs):
    def schedule_next(self):
        return archival_allowed() and super().schedule_next()

    def run(self,job,route):
        if not archival_allowed():
            self.update(job,state="waiting",message="Waiting for archival to be enabled, offroad, and on unmetered Wi-Fi.",retry_at=time.time()+5)
            time.sleep(1)
            return
        with performance_lease():
            super().run(job,route)


class Archive(v14.Archive):
    catalog_class=LocalCatalog

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.dashboard_lock = Lock()
        self.dashboard_updated = float("-inf")
        self.dashboard_trips = self.store.get("native:recent-trips", [])
        if MANAGED and self.snapshot()["home_configured"] and not self.settings["auto_archive"]:
            self.save(dict(self.settings, auto_archive=True))

    def save(self, values):
        if MANAGED and backend.home_config(values, self.places):
            values = dict(values, auto_archive=True)
        return super().save(values)

    def snapshot(self):
        result=super().snapshot()
        result.update(archive_version="v15", offroad=offroad(),
                      device_client_status=device_client_status(ROOT / "state" / "device-client.json"))
        return result

    def refresh(self):
        if not offroad():
            return None
        count = super().refresh()
        if count is not None:
            self.recent_trips(self.snapshot(), force=True)
        return count

    def recent_trips(self, snapshot, force=False):
        with self.dashboard_lock:
            now = time.monotonic()
            if force or now - self.dashboard_updated >= 30:
                recent = recent_dashboard_trips(self, snapshot)
                if self.dashboard_trips != recent:
                    self.store.put("native:recent-trips", recent)
                    self.dashboard_trips = recent
                self.dashboard_updated = now
            return self.dashboard_trips


def recover_offroad(client,route,settings,host,directory,title,report,pause,store=None,job_id=None):
    def guarded_pause():
        if not archival_allowed():
            raise pipeline.MediaError("Waiting for archival to be enabled, offroad, and on unmetered Wi-Fi.")
        return pause()
    return parallel_upload.recover_upload(client,route,settings,host,directory,title,report,guarded_pause,store,job_id)


class DeviceYouTubeAuth(YouTubeAuth):
    def __init__(self):
        store = FileAuthorization(ROOT / "state" / "youtube-auth.json")
        self.device_authorization = store.path
        self.authorization_identity = None
        super().__init__(store=store)
        self.sync_device_authorization()

    def sync_device_authorization(self):
        with self.lock:
            try:
                stat = self.device_authorization.stat()
                identity = (stat.st_ino, stat.st_mtime_ns)
                if identity == self.authorization_identity:
                    return
                saved = self.store.read()
                self.credentials = Credentials.from_authorized_user_info(saved["credentials"])
                self.channel = saved["channel"]
                self.persisted = True
                self.message = None
                self.authorization_identity = identity
            except FileNotFoundError:
                if self.authorization_identity is not None:
                    self.credentials = None
                    self.channel = None
                    self.persisted = False
                self.authorization_identity = None
            except (OSError, ValueError, KeyError, TypeError):
                self.message = "Could not load saved YouTube authorization."

    def invalidate_authorization(self):
        # A replacement authorization may have been written by the native sign-in flow.
        try:
            stat = self.device_authorization.stat()
            if (stat.st_ino, stat.st_mtime_ns) == self.authorization_identity:
                self.store.delete()
        except FileNotFoundError:
            pass
        except OSError:
            super().invalidate_authorization()
            self.message = "YouTube authorization expired, but could not be cleared on the device."
            return
        self.authorization_identity = None
        super().invalidate_authorization()

    def snapshot(self):
        self.sync_device_authorization()
        return super().snapshot()

    def session(self, expected_channel):
        self.sync_device_authorization()
        return super().session(expected_channel)


LOCAL_NETWORKS = tuple(map(IPv4Network, ("127.0.0.0/8", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")))


def local_client(address):
    return any(IPv4Address(address) in network for network in LOCAL_NETWORKS)


def recent_dashboard_trips(app, snapshot):
    uploaded = {job["route"]: job["title"] for job in snapshot["uploads"] if job["state"] == "uploaded"}
    recent = []
    for trip in snapshot["routes"]:
        if not trip.get("closed") or not trip.get("start") or trip["duration_seconds"] < 60:
            continue
        distances = []
        for leg in trip["legs"]:
            gps = app.gps_cache.historical(leg["id"])
            sections = track_sections(gps.get("samples", []))
            pairs = [(a, b) for section in sections for a, b in zip(section, section[1:])]
            if not pairs:
                break
            distances.append(sum(distance({"lat": a[0], "lon": a[1]}, {"lat": b[0], "lon": b[1]}) for a, b in pairs))
        recent.append({
            "title": uploaded.get(trip["id"], trip["title"]),
            "date": trip["start"].get("date"),
            "duration": trip["duration_seconds"],
            "distance_km": round(sum(distances) / 1000, 1) if distances and len(distances) == len(trip["legs"]) else None,
        })
        if len(recent) == 5:
            break
    return recent


def native_upload_summary(snapshot):
    outstanding = [job for job in snapshot["uploads"]
                   if job["state"] in backend.ACTIVE | {"paused", "expired"}]
    current = next((job for job in outstanding
                    if job["state"] not in {"queued", "waiting", "paused", "expired"}),
                   outstanding[0] if outstanding else None)
    queued = [job for job in outstanding if job is not current]
    fields = ("title", "state", "message", "total_segments", "completed_segments",
              "frames", "total_frames", "segment_frames", "segment_total_frames")
    return {
        "job": {field: current.get(field) for field in fields} if current else None,
        "pending": len(queued) + snapshot["auto_pending"],
        "next": queued[0]["title"] if queued else snapshot["auto_next"],
    }


def handler_for(app, port, bind):
    Base = v14.v13.handler_for(app, port, bind)

    class Handler(Base):
        def do_GET(self):
            if self.path not in ("/api/native/upload-progress", "/api/native/dashboard"):
                return super().do_GET()
            if not self.authorize():
                return
            if self.client_address[0] != "127.0.0.1" or self.connection.getsockname()[0] != "127.0.0.1":
                self.reply(403, {"error": "Available on the 3X only."})
                return
            if self.path == "/api/native/dashboard":
                snapshot = app.snapshot()
                summary = native_upload_summary(snapshot)
                summary["trips"] = app.recent_trips(snapshot)
            else:
                summary = native_upload_summary(backend.Archive.snapshot(app))
            self.reply(200, summary)

        def do_POST(self):
            if self.path != "/api/youtube/device-client":
                return super().do_POST()
            if not self.authorize():
                return
            if (not self.same_origin() or not local_client(self.client_address[0])
                    or not local_client(self.connection.getsockname()[0])):
                self.reply(403, {"error": "Open Archive Settings on the 3X’s private LAN address to import this file."})
                return
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= 8192 or self.headers.get_content_type() != "application/json":
                    raise ValueError("Invalid JSON file.")
                data = json.loads(self.rfile.read(size))
                save_device_client(data, ROOT / "state" / "device-client.json")
            except (ValueError, UnicodeError):
                self.reply(400, {"error": "Choose a valid TVs and Limited Input devices OAuth client JSON."})
            except OSError:
                self.reply(500, {"error": "Could not save the device OAuth client."})
            else:
                self.reply(200, {"configured": True})

    return Handler


def configure():
    hardware.render_allowed=archival_allowed
    pipeline.EXTRACT_SCRIPT=HERE.parent/"v14"/"extract.py"
    pipeline.ssh=fragments.ssh=local_command
    pipeline.media_source=fragments.media_source=backend.media_source=media_source
    backend.UploadJobs=UploadJobs
    backend.recover_upload=recover_offroad
    geography.CACHE=ROOT/"state"/"map-cache"
    geography.RoadTiles=OfflineRoadTiles
    backend.hardware_available=lambda: CODEC.is_file() and os.access(CODEC,os.X_OK)
    backend.YouTubeAuth=DeviceYouTubeAuth
    v14.v13.BUILD=HERE/"frontend"/"build"


def main():
    configure()
    backend.main(frontend_handler=handler_for,version="v15",archive_factory=Archive,default_bind="0.0.0.0")


if __name__=="__main__":
    main()
