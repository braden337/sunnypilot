"""Local Qualcomm camera decoding and hardware encoding of one checkpoint."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import threading
import time

HERE = Path(__file__).resolve().parent
CODEC = Path(os.environ.get("COMMA_ARCHIVE_CODEC", HERE / "codec" / "qcom-codec"))
OFFROAD = Path("/data/params/d/IsOffroad")
BASE = Path("/data/media/0/realdata")


def offroad():
    try:
        return OFFROAD.read_bytes() == b"1"
    except OSError:
        return False


render_allowed = offroad


def stop_process(process):
    if process.poll() is None:
        try:
            os.killpg(process.pid, signal.SIGTERM)
            process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGKILL)
            process.wait()
        except ProcessLookupError:
            pass


@contextmanager
def media_source(data, directory, host, report, software_test=False):
    from pipeline import MediaError, LAYOUTS, camera_timing_filter, progress_file
    from layout import grid_order
    if software_test or not render_allowed():
        raise MediaError("Qualcomm hardware rendering requires the device to be offroad.")
    if data["settings"]["audio"]:
        raise MediaError("Audio must be assembled from the continuous checkpoint audio track.")
    settings = data["settings"]
    cameras = LAYOUTS[settings["layout"]]
    grid = settings["layout"] == "grid"
    w, h = (3856, 2416) if grid else (1928, 1208)
    panel = grid or any(settings[key] for key in ("speed", "street", "clock", "logo"))
    total = len(data["frames"])
    children = []
    inputs = []
    stop = threading.Event()
    progress = directory / "progress.txt"
    error_path = directory / "hardware-errors.txt"
    monitor = None
    interrupted = threading.Event()
    stalled = threading.Event()
    def launch(args, **kwargs):
        process = subprocess.Popen(args, start_new_session=True, stderr=errors, **kwargs)
        children.append(process)
        return process
    with error_path.open("wb") as errors:
        try:
            descriptors = []
            camera_fds = {}
            native_grid = grid and os.environ.get("COMMA_FFMPEG_GRID") != "1"
            for camera in cameras:
                if len(data["segments"]) != 1:
                    raise MediaError("Hardware checkpoints must contain one segment.")
                segment = data["segments"][0]
                path = BASE / f"{data['route']}--{segment['segment']}" / f"{camera}.hevc"
                count = data["camera_alignment"][camera]["source_frame_count"]
                producer = launch([str(CODEC), "decode", str(path), str(count)], stdout=subprocess.PIPE,
                                  pipesize=1048576)
                descriptors.append(producer.stdout.fileno())
                camera_fds[camera] = producer.stdout.fileno()
                inputs += ["-f", "rawvideo", "-pixel_format", "nv12", "-video_size", "1928x1208",
                           "-framerate", "20", "-i", f"pipe:{producer.stdout.fileno()}"]
            if panel:
                metadata = directory / "telemetry.json"
                metadata.write_text(json.dumps({k:data[k] for k in ("settings","frames","timezone","locations")}
                                               | {"timezones":data.get("timezones", [])}))
                renderer = HERE/"render.py" if grid else HERE.parent/"v12"/"render.py"
                command = [sys.executable, "-B", str(renderer), str(metadata)]
                if native_grid:
                    command.append("--limited")
                producer = launch(command, stdout=subprocess.PIPE, pipesize=1048576)
                descriptors.append(producer.stdout.fileno())
                if grid:
                    inputs += ["-f","rawvideo","-pixel_format","gray","-video_size","1928x1208",
                               "-framerate","20","-i",f"pipe:{producer.stdout.fileno()}"]
                else:
                    inputs += ["-f","image2pipe","-framerate","20","-c:v","png","-i",f"pipe:{producer.stdout.fileno()}"]
            if native_grid:
                plan = directory/"grid-plan.txt"
                lines = [str(total)]
                for tile in grid_order(settings):
                    if tile == "telemetry":
                        lines.append(f"p {descriptors[-1]}")
                    else:
                        timing = data["camera_alignment"][tile]
                        gaps = timing["gaps"]
                        lines.append(" ".join(map(str,[ "c", camera_fds[tile], timing["source_frame_count"],
                                                        timing["leading"], timing["trailing"], len(gaps),
                                                        *(value for gap in gaps for value in gap)])))
                plan.write_text("\n".join(lines)+"\n")
                encoder = launch([str(CODEC),"grid","9842000",str(plan),str(progress)],
                                 stdout=subprocess.PIPE,pass_fds=tuple(descriptors),pipesize=1048576)
                for child in children[:-1]:
                    child.stdout.close()
            else:
                filters = []
                for i,camera in enumerate(cameras):
                    timing = camera_timing_filter(data["camera_alignment"][camera])
                    filters.append(f"[{i}:v]format=yuv420p"+(","+timing if timing else "")+f"[c{i}]")
                if grid:
                    from layout import grid_filter
                    filters += ["[3:v]scale=in_range=full:out_range=limited,format=yuv420p[panel]",
                                grid_filter(settings,cameras)]
                    label = "[v]"
                elif panel:
                    filters.append("[c0][1:v]overlay=shortest=1:format=yuv420[v]")
                    label = "[v]"
                else:
                    label = "[c0]"
                filters.append(label+"format=nv12[raw]")
                compositor = launch(["ffmpeg","-nostdin","-hide_banner","-xerror","-loglevel","error",
                                     "-progress",str(progress),*inputs,"-filter_complex_threads","2",
                                     "-filter_complex",";".join(filters),"-map","[raw]","-c:v","rawvideo",
                                     "-threads","1","-f","rawvideo","pipe:1"],
                                    pass_fds=tuple(descriptors),stdout=subprocess.PIPE)
                for child in children[:-1]:
                    child.stdout.close()
                encoder = launch([str(CODEC),"encode","9842000" if grid else "3500000",str(w),str(h)],
                                 stdin=compositor.stdout,stdout=subprocess.PIPE)
                compositor.stdout.close()
            # A segment is small enough to persist and independently verify; do not write raw frames to disk.
            mux = launch(["ffmpeg","-nostdin","-hide_banner","-v","error","-xerror","-r","20",
                          "-f","h264","-i","pipe:0","-c","copy","-movflags",
                          "+frag_keyframe+empty_moov+default_base_moof+delay_moov",
                          "-frag_duration","2000000","-f","mp4","pipe:1"],
                         stdin=encoder.stdout,stdout=subprocess.PIPE)
            encoder.stdout.close()
            def guard():
                started = time.monotonic()
                last_progress = started
                last_modified = None
                while not stop.wait(0.5):
                    try:
                        modified = progress.stat().st_mtime_ns
                    except FileNotFoundError:
                        modified = None
                    if modified != last_modified:
                        last_modified = modified
                        last_progress = time.monotonic()
                    if not render_allowed():
                        interrupted.set()
                    elif time.monotonic() - last_progress > 60:
                        stalled.set()
                    if interrupted.is_set() or stalled.is_set():
                        for child in reversed(children):
                            stop_process(child)
                        return
            threading.Thread(target=guard,daemon=True).start()
            monitor = threading.Thread(target=progress_file,args=(progress,stop,report,total),daemon=True)
            monitor.start()
            report("rendering",f"Hardware rendering {total:,} frames",total_frames=total,frames=0)
            def verify():
                for child in reversed(children):
                    if child.wait(timeout=30):
                        if interrupted.is_set():
                            raise MediaError("Waiting for eligible archive conditions.")
                        if stalled.is_set():
                            raise MediaError("Qualcomm codec progress stalled; retrying from the durable checkpoint.")
                        raise MediaError("Qualcomm hardware pipeline failed: "+error_path.read_text(errors="replace")[-300:])
                status=dict(line.split("=",1) for line in progress.read_text().splitlines() if "=" in line)
                if int(status.get("frame",-1))!=total or status.get("progress")!="end":
                    raise MediaError("Composite frame count does not match the recorded timeline.")
                lines=error_path.read_text(errors="replace")
                if f"Hardware encoded {total} input frames, {total} packets" not in lines:
                    raise MediaError("Hardware encoder packet count did not match the recorded timeline.")
            yield mux.stdout, verify
        finally:
            stop.set()
            if monitor:
                monitor.join(timeout=2)
            for child in reversed(children):
                stop_process(child)
                if child.stdout:
                    child.stdout.close()
