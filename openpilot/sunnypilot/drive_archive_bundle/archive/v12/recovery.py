"""Crash-safe byte checkpoints for a single manually selected upload job."""
import hashlib
import json
from pathlib import Path
import re
import shutil

from fragments import assemble, durable_replace, encode_checkpoint, prepare_job, save_json, MAX_FRAGMENT
from video_metadata import DESCRIPTION_DEFAULT, upload_metadata
from youtube_upload import open_session, acknowledge, CHUNK_SIZE, TIMEOUT, UploadError

class SessionExpired(UploadError):
    pass

class Paused(Exception):
    pass

class Checkpoints:
    def __init__(self, directory, store=None, job_id=None):
        self.directory = Path(directory)
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.store, self.job_id = store, job_id
        self.path = self.directory / "checkpoint.json"
        saved = store.checkpoint(job_id) if store else (json.loads(self.path.read_text()) if self.path.exists() else None)
        self.state = saved or {
            "session":None,"ack":0,"generated":0,"index":0,"mp4":{},"buffer":None,"final":False,"boundaries":[],
        }

    def commit(self, **values):
        state = dict(self.state, **values)
        if self.store:
            self.store.save_checkpoint(self.job_id, state)
        else:
            save_json(self.path,state)
        self.state=state

    def buffer(self):
        return self.directory / self.state["buffer"] if self.state["buffer"] else None

    def available(self):
        return self.state["generated"]-self.state["ack"]

    def compact(self):
        old=self.buffer()
        if old is None:return
        if self.available()==0:
            self.commit(buffer=None,buffer_start=self.state["ack"])
            old.unlink(missing_ok=True)
            return
        if self.state["buffer_start"]==self.state["ack"]:return
        # Copy only unacknowledged bytes, then commit before removing old file.
        name=f"buffer-{self.state['index']}-{self.state['ack']}.bin"
        path=self.directory/name
        tmp=self.directory/"buffer.part"
        with old.open("rb") as src,tmp.open("wb") as dst:
            src.seek(self.state["ack"]-self.state["buffer_start"])
            shutil.copyfileobj(src,dst,1024*1024)
        durable_replace(tmp,path)
        self.commit(buffer=name,buffer_start=self.state["ack"])
        if old!=path:old.unlink(missing_ok=True)

    def append(self, payload, mp4, final):
        self.compact()
        old=self.buffer()
        start=self.state["ack"]
        name=f"buffer-{self.state['index']+1}-{start}.bin"
        path=self.directory/name
        part=self.directory/"buffer.part"
        with part.open("wb") as out:
            if old:
                with old.open("rb") as source:shutil.copyfileobj(source,out,1024*1024)
            out.write(payload)
        durable_replace(part,path)
        generated=self.state["generated"]+len(payload)
        if path.stat().st_size!=generated-start:
            raise UploadError("Durable buffer size does not match checkpoint.")
        self.commit(buffer=name,buffer_start=start,generated=generated,
                    index=self.state["index"]+1,mp4=mp4,final=final,
                    boundaries=self.state.get("boundaries",[])+[generated])
        if old:old.unlink(missing_ok=True)

    def clean_orphans(self):
        # Uncommitted files were never sent; remove only our own scratch files.
        for path in self.directory.glob("buffer-*.bin"):
            if path!=self.buffer():path.unlink(missing_ok=True)
        for pattern in ("encode-*","audio-*"):
            for path in self.directory.glob(pattern):
                if path.is_dir():shutil.rmtree(path)
        for name in ("buffer.part","combined.part","checkpoint.part","audio.part","media.part"):
            (self.directory/name).unlink(missing_ok=True)
        if self.buffer() and self.buffer().stat().st_size!=self.state["generated"]-self.state["buffer_start"]:
            raise UploadError("Persisted buffer is incomplete. Restart requires review.")

    def response(self, response):
        if response.status_code in (404,410):
            raise SessionExpired("YouTube upload session expired. Review Studio before restarting.")
        return acknowledge(response)

    def reconcile(self, client):
        size=self.state["generated"] if self.state["final"] else "*"
        with client.put(self.state["session"],headers={"Content-Range":f"bytes */{size}",
                        "Content-Length":"0"},data=b"",timeout=TIMEOUT,allow_redirects=False) as response:
            offset,video=self.response(response)
        if video:
            if not self.state["final"]:raise UploadError("Unexpected completed upload.")
            self.commit(ack=self.state["generated"],video=video)
            return video
        self.accept(offset)
        return None

    def accept(self,offset):
        if not isinstance(offset,int) or not self.state["ack"]<=offset<=self.state["generated"]:
            raise UploadError("YouTube offset is outside durable checkpoint coverage.")
        if offset>self.state["ack"]:
            self.commit(ack=offset)

    def send(self,client):
        count=min(CHUNK_SIZE,self.available())
        if not count:raise UploadError("No buffered data to send.")
        final=self.state["final"] and count==self.available()
        if not final and count!=CHUNK_SIZE:raise UploadError("Nonfinal chunk is not aligned.")
        offset=self.state["ack"]
        with self.buffer().open("rb") as handle:
            handle.seek(offset-self.state["buffer_start"])
            payload=handle.read(count)
        if len(payload)!=count:raise UploadError("Durable buffer read was incomplete.")
        total=self.state["generated"] if final else "*"
        with client.put(self.state["session"],headers={"Content-Type":"video/mp4",
                          "Content-Range":f"bytes {offset}-{offset+count-1}/{total}"},
                        data=payload,timeout=TIMEOUT,allow_redirects=False) as response:
            next_offset,video=self.response(response)
        if video:
            if not final:raise UploadError("YouTube completed before the last checkpoint.")
            self.commit(ack=self.state["generated"],video=video)
            return video
        if next_offset>offset+count:raise UploadError("Acknowledgement exceeds the sent chunk.")
        self.accept(next_offset)
        if next_offset==offset:raise UploadError("YouTube has not yet acknowledged the chunk.")
        return None


def recover_upload(client, route, settings, host, directory, title, report, pause, store=None, job_id=None):
    cp=Checkpoints(directory, store, job_id)
    cp.clean_orphans()
    def progress(stage,message):
        report(stage,message,bytes_uploaded=cp.state["ack"],
               completed_segments=cp.state["index"],
               acknowledged_segments=sum(end<=cp.state["ack"] for end in cp.state.get("boundaries",[])),
               buffer_bytes=cp.available())
    if cp.state.get("video"):
        cp.compact()
        progress("finalizing","YouTube confirmed private upload")
        return cp.state["video"]
    if cp.state["session"]:
        report("recovering","Checking YouTube's acknowledged offset",bytes_uploaded=cp.state["ack"])
        video=cp.reconcile(client)
        if video:
            cp.compact()
            progress("finalizing","YouTube confirmed private upload")
            return video
    # Upload any retained bytes even when the comma is offline.
    data=None
    while True:
        if pause():raise Paused()
        if cp.available()>=CHUNK_SIZE or cp.state["final"]:
            if not cp.state["session"]:
                if data is None:
                    data=prepare_job(route,settings,host,directory,report,store,job_id)
                metadata=upload_metadata(route, settings.get("description_template", DESCRIPTION_DEFAULT), data)
                cp.commit(session=open_session(client,title,**metadata), metadata=metadata)
            if not cp.available():
                video=cp.reconcile(client)
                if video:return video
                raise UploadError("Final acknowledgement pending.")
            progress("uploading","Uploading durable video buffer")
            video=cp.send(client)
            cp.compact()
            if video:
                progress("finalizing","YouTube confirmed private upload")
                return video
            continue
        # The remaining sub-chunk tail is durable before rendering the next segment.
        if data is None:
            data=prepare_job(route,settings,host,directory,report,store,job_id)
        i=cp.state["index"]
        if i>=len(data["segments"]):raise UploadError("Checkpoint index exceeds source manifest.")
        report("rendering",f"Encoding segment {i+1} of {len(data['segments'])}",
               completed_segments=i,total_segments=len(data["segments"]),bytes_uploaded=cp.state["ack"])
        combined,frames,packets=encode_checkpoint(data,i,host,directory,
                       lambda stage,message,**values: report("rendering",message))
        payload,mp4=assemble(combined,cp.state["mp4"],frames,packets)
        if len(payload)>MAX_FRAGMENT:raise UploadError("Encoded fragment is too large.")
        combined.unlink(missing_ok=True)
        cp.append(payload,mp4,i+1==len(data["segments"]))
