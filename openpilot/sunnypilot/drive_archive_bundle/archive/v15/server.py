"""V15 standalone comma 3X archive server."""
import base64
import importlib.util
import json
import os
from pathlib import Path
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
from offline_roads import OfflineRoadTiles
from youtube_auth import YouTubeAuth, Credentials
from hardware import CODEC, media_source, offroad
from power import performance_lease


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
        if MANAGED and self.snapshot()["home_configured"] and not self.settings["auto_archive"]:
            self.save(dict(self.settings, auto_archive=True))

    def save(self, values):
        if MANAGED and backend.home_config(values, self.places):
            values = dict(values, auto_archive=True)
        return super().save(values)

    def snapshot(self):
        result=super().snapshot()
        result.update(archive_version="v15",offroad=offroad())
        return result

    def refresh(self):
        if not offroad():
            return None
        return super().refresh()


def recover_offroad(client,route,settings,host,directory,title,report,pause,store=None,job_id=None):
    def guarded_pause():
        if not archival_allowed():
            raise pipeline.MediaError("Waiting for archival to be enabled, offroad, and on unmetered Wi-Fi.")
        return pause()
    return parallel_upload.recover_upload(client,route,settings,host,directory,title,report,guarded_pause,store,job_id)


def authorization(client, url):
    store = FileAuthorization(ROOT / "state" / "youtube-auth.json")
    auth = YouTubeAuth(client, url, store=store)
    # Limited-input credentials must refresh with the scopes actually granted.
    if auth.credentials is not None:
        saved = store.read()
        if saved["credentials"].get("scopes") == ["https://www.googleapis.com/auth/youtube"]:
            auth.credentials = Credentials.from_authorized_user_info(saved["credentials"])
    return auth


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
    backend.YouTubeAuth=authorization
    v14.v13.BUILD=HERE/"frontend"/"build"


def main():
    configure()
    backend.main(frontend_handler=v14.v13.handler_for,version="v15",archive_factory=Archive,default_bind="0.0.0.0")


if __name__=="__main__":
    main()
