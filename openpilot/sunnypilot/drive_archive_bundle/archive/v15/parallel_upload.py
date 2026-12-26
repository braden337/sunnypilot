"""One segment of render-ahead with a single owner of upload/checkpoint state."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import shutil
from threading import Event

from fragments import assemble, durable_replace, encode_checkpoint, prepare_job, save_json, MAX_FRAGMENT
from recovery import Checkpoints, Paused
from video_metadata import DESCRIPTION_DEFAULT, upload_metadata
from youtube_upload import open_session, CHUNK_SIZE, UploadError


class StagedCheckpoints(Checkpoints):
    """Publish a validated render to disk separately from the outgoing buffer.

    Only the upload thread mutates checkpoint state. The encoder never
    replaces, truncates or reads the outgoing upload buffer.
    """

    def append_file(self, source, size, mp4, final):
        self.compact()
        old = self.buffer()
        start = self.state["ack"]
        name = f"buffer-{self.state['index']+1}-{start}.bin"
        path = self.directory/name
        part = self.directory/"buffer.part"
        with part.open("wb") as output:
            if old:
                with old.open("rb") as handle:
                    shutil.copyfileobj(handle,output,1024*1024)
            with source.open("rb") as handle:
                shutil.copyfileobj(handle,output,1024*1024)
        generated = self.state["generated"]+size
        if part.stat().st_size != generated-start:
            raise UploadError("Durable buffer size does not match checkpoint.")
        durable_replace(part,path)
        self.commit(buffer=name,buffer_start=start,generated=generated,index=self.state["index"]+1,
                    mp4=mp4,final=final,boundaries=self.state.get("boundaries",[])+[generated])
        if old:
            old.unlink(missing_ok=True)

    def clean_stages(self):
        # A stage whose index is below the committed index is already included
        # in the outgoing buffer. A stage with no descriptor was never published.
        index=self.state["index"]
        current={f"stage-{index}.bin",f"stage-{index}.json"} if not self.state["final"] else set()
        for path in self.directory.glob("stage-*"):
            if path.name not in current:
                path.unlink(missing_ok=True)


def digest_file(path):
    with path.open("rb") as handle:
        return hashlib.file_digest(handle,"sha256").hexdigest()


def staged_paths(directory,index):
    return directory/f"stage-{index}.bin",directory/f"stage-{index}.json"


def render_stage(data,index,previous,host,directory,report):
    """Render or recover the exact next independent fragment.

    The descriptor is made durable only after its payload; if the process dies
    beforehand, the uncommitted payload can be safely discarded and regenerated.
    """
    payload_path, descriptor=staged_paths(directory,index)
    if descriptor.is_file():
        try:
            saved=json.loads(descriptor.read_text())
            if (saved["index"]==index and saved["previous"]==previous and
                    0 < saved["size"] <= MAX_FRAGMENT and
                    payload_path.stat().st_size==saved["size"] and
                    digest_file(payload_path)==saved["sha256"]):
                return payload_path,descriptor,saved
        except (OSError,ValueError,KeyError):
            pass
    descriptor.unlink(missing_ok=True)
    payload_path.unlink(missing_ok=True)
    combined,frames,packets=encode_checkpoint(data,index,host,directory,report)
    payload,mp4=assemble(combined,previous,frames,packets)
    if not 0<len(payload)<=MAX_FRAGMENT:
        raise UploadError("Encoded fragment is too large or empty.")
    part=payload_path.with_suffix(".bin.part")
    with part.open("wb") as output:
        output.write(payload)
    durable_replace(part,payload_path)
    saved={"index":index,"previous":previous,"mp4":mp4,"size":len(payload),
           "sha256":hashlib.sha256(payload).hexdigest()}
    save_json(descriptor,saved)
    combined.unlink(missing_ok=True)
    return payload_path,descriptor,saved


def recover_upload(client,route,settings,host,directory,title,report,pause,store=None,job_id=None):
    cp=StagedCheckpoints(directory,store,job_id)
    cp.clean_orphans()
    cp.clean_stages()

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
        if pause():
            raise Paused()
        report("recovering","Checking YouTube's acknowledged offset",bytes_uploaded=cp.state["ack"])
        video=cp.reconcile(client)
        if video:
            cp.compact()
            progress("finalizing","YouTube confirmed private upload")
            return video

    data=None
    future=None
    sending=Event()
    frame_offset = 0
    frame_total = 0

    def render_progress(stage,message,**values):
        concurrent=sending.is_set()
        report("uploading" if concurrent else "rendering",
               message+(" · uploading previous segment" if concurrent else ""),
               frames=frame_offset + values.get("frames", 0),
               total_frames=frame_total,
               segment_frames=values.get("frames", 0), segment_total_frames=values.get("total_frames", 0))

    # There is exactly one additional render in flight. If uploading fails,
    # wait for that render to finish and persist its stage for the next retry.
    # If the device loses power mid-render, no unvalidated bytes were sent.
    with ThreadPoolExecutor(max_workers=1,thread_name_prefix="archive-render") as executor:
        while True:
            if pause():
                raise Paused()

            if not cp.state["final"] and future is None:
                if data is None:
                    data=prepare_job(route,settings,host,directory,report,store,job_id)
                index=cp.state["index"]
                if index>=len(data["segments"]):
                    raise UploadError("Checkpoint index exceeds source manifest.")
                frame_total = len(data["frames"])
                frame_offset = data["segments"][index]["first_frame"]
                next_frame = (data["segments"][index + 1]["first_frame"]
                              if index + 1 < len(data["segments"]) else frame_total)
                report("rendering",f"Encoding segment {index+1} of {len(data['segments'])}",
                       completed_segments=index,total_segments=len(data["segments"]),bytes_uploaded=cp.state["ack"],
                       frames=frame_offset,total_frames=frame_total,
                       segment_frames=0,segment_total_frames=next_frame-frame_offset)
                future=executor.submit(render_stage,data,index,cp.state["mp4"],host,directory,render_progress)

            if cp.available()>=CHUNK_SIZE or cp.state["final"]:
                if not cp.state["session"]:
                    if data is None:
                        data=prepare_job(route,settings,host,directory,report,store,job_id)
                    metadata=upload_metadata(route,settings.get("description_template",DESCRIPTION_DEFAULT),data)
                    if pause():
                        raise Paused()
                    cp.commit(session=open_session(client,title,**metadata),metadata=metadata)
                if pause():
                    raise Paused()
                if not cp.available():
                    video=cp.reconcile(client)
                    if video:
                        return video
                    raise UploadError("Final acknowledgement pending.")
                sending.set()
                try:
                    progress("uploading","Uploading durable video buffer"
                             +(" · rendering next segment" if future and not future.done() else ""))
                    video=cp.send(client)
                finally:
                    sending.clear()
                # Do not repeatedly rewrite the buffer as each chunk is sent.
                # The old generation is retained until drained or promoted.
                if cp.available()==0:
                    cp.compact()
                if video:
                    progress("finalizing","YouTube confirmed private upload")
                    return video
                continue

            # Only the sub-chunk tail remains. Wait for the next validated
            # render, then append it atomically to the outgoing checkpoint.
            if future is None:
                raise UploadError("No render available for the next checkpoint.")
            payload,descriptor,saved=future.result()
            future=None
            if pause():
                raise Paused()
            index=cp.state["index"]
            cp.append_file(payload,saved["size"],saved["mp4"],index+1==len(data["segments"]))
            report("uploading", "Encoded segment saved",
                   frames=next_frame, total_frames=frame_total, completed_segments=index+1,
                   segment_frames=next_frame-frame_offset, segment_total_frames=next_frame-frame_offset)
            payload.unlink(missing_ok=True)
            descriptor.unlink(missing_ok=True)
