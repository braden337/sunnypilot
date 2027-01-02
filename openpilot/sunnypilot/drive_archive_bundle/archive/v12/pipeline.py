"""Generalized route preflight and streamed fragmented MP4 producer."""
from contextlib import contextmanager
import importlib.util
from layout import grid_filter
from geography import valid_fixes, road_timeline, timezone_timeline
import json
import os
import re
from pathlib import Path
import shlex
import select
import shutil
import subprocess
import threading
from tempfile import TemporaryFile
import time

HERE = Path(__file__).resolve().parent
EXTRACT_SCRIPT = HERE / "extract.py"
PROJECT = HERE.parents[1]
V06 = PROJECT / "telemetry" / "v06"
V07 = PROJECT / "telemetry" / "v07"
spec = importlib.util.spec_from_file_location("comma_v06", V06 / "run.py")
v06 = importlib.util.module_from_spec(spec)
spec.loader.exec_module(v06)
spec = importlib.util.spec_from_file_location("comma_location", V07 / "location.py")
location = importlib.util.module_from_spec(spec)
spec.loader.exec_module(location)
FPS = 20
LAYOUTS = {"front": ["fcamera"], "wide": ["ecamera"], "grid": ["fcamera", "dcamera", "ecamera"]}
FFMPEG = ["ffmpeg", "-nostdin", "-hide_banner", "-xerror", "-loglevel", "verbose"]
MP4 = ["-movflags", "+frag_keyframe+empty_moov+default_base_moof+delay_moov",
       "-frag_duration", "2000000", "-f", "mp4", "pipe:1"]


class MediaError(Exception):
    pass


def ssh(host):
    return v06.SSH[:-1] + [host]


def read_segments(route, settings, host, start, end, report):
    remote = shlex.join(["/usr/local/venv/bin/python", "-B", "-", route, str(start), str(end), json.dumps(settings)])
    deadline = time.monotonic() + max(90, (end - start + 1) * 12)
    segments = []
    pending = b""
    with TemporaryFile() as errors:
        with subprocess.Popen(ssh(host) + [f"cd /data/openpilot && {remote}"],
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=errors) as process:
            try:
                process.stdin.write(EXTRACT_SCRIPT.read_bytes())
                process.stdin.close()
                while True:
                    if time.monotonic() >= deadline:
                        raise MediaError("Timed out reading route metadata.")
                    ready, _, _ = select.select([process.stdout], [], [], 2)
                    if not ready:
                        continue
                    block = os.read(process.stdout.fileno(), 65536)
                    if not block:
                        break
                    pending += block
                    lines = pending.split(b"\n")
                    pending = lines.pop()
                    if len(pending) > 2 * 1024 * 1024:
                        raise MediaError("A segment's metadata exceeded the input limit.")
                    for line in lines:
                        segments.append(json.loads(line))
                        count = len(segments)
                        report("preflight", f"Checked {count} of {end - start + 1} segments")
                if process.wait(timeout=10):
                    errors.seek(0)
                    message = errors.read().decode(errors="replace").strip().splitlines()
                    raise MediaError(message[-1][:250] if message else "Could not read selected drive metadata.")
                if pending:
                    raise MediaError("The telemetry stream ended with an incomplete record.")
            finally:
                if process.poll() is None:
                    process.terminate()
                    try:
                        process.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait()
    return segments


def continuous_frame_join(previous, current):
    step = current["first_id"] - previous["last_id"]
    elapsed = current["first_eof_ns"] - previous["last_eof_ns"]
    if not 1 <= step <= 1200 or elapsed <= 0:
        return False
    if "clock_phase_ns" in previous and "clock_phase_ns" in current:
        # V14 validates each segment's capture clock separately. Compare
        # stable phases across the join, rather than noisy individual EOFs.
        if abs(current["clock_phase_ns"] - previous["clock_phase_ns"]) <= 25_000_000:
            return True
        # Gradual drift can separate segment medians despite a clean boundary.
        return abs(elapsed - step * 50_000_000) <= 2_000_000
    return abs(elapsed - step * 50000000) <= 10000000


def join_camera_timelines(segments, cameras, total):
    """Map each camera's decoded frames to the same absolute frame-ID span."""
    start_id = segments[0]["first_id"]
    end_id = segments[-1]["last_id"]
    alignment = {}
    for camera in cameras:
        previous = None
        source_count = 0
        gaps = []
        for segment in segments:
            timing = segment["camera_timelines"][camera]
            if previous:
                step = timing["first_id"] - previous["last_id"]
                if not continuous_frame_join(previous, timing):
                    raise MediaError(f"{camera}: frame discontinuity at segment {segment['segment']}.")
                if step > 1:
                    gaps.append([source_count, step - 1])
            gaps.extend([source_count + position, missing] for position, missing in timing["gaps"])
            source_count += timing["source_frame_count"]
            previous = timing
        leading = segments[0]["camera_timelines"][camera]["first_id"] - start_id
        trailing = end_id - previous["last_id"]
        if min(leading, trailing) < 0 or max(leading, trailing) > 1200:
            raise MediaError(f"{camera}: camera endpoints do not match the recorded timeline.")
        missing = sum(count for _, count in gaps)
        if source_count + leading + missing + trailing != total:
            raise MediaError(f"{camera}: camera frame count does not match the recorded timeline.")
        alignment[camera] = {"source_frame_count": source_count, "gaps": gaps,
                             "leading": leading, "trailing": trailing}
    return alignment


def camera_timing_filter(timing):
    """Insert only the gaps verified in the source metadata."""
    filters = []
    if timing["gaps"]:
        skipped = "".join(f"+{missing}*gte(N,{position})" for position, missing in timing["gaps"])
        filters.extend([f"setpts='(N{skipped})/({FPS}*TB)'", f"fps={FPS}:start_time=0"])
    if timing["leading"] or timing["trailing"]:
        filters.append(f"tpad=start={timing['leading']}:stop={timing['trailing']}:"
                       "start_mode=add:stop_mode=clone:color=black")
    return ",".join(filters)


def prepare(route, settings, host, report):
    if route["state"] not in {"complete", "incomplete"}:
        raise MediaError("This route needs review before uploading retained footage.")
    if not route["start"] or not route["duration_seconds"]:
        raise MediaError("Recording time or duration is unavailable.")
    if route["duration_seconds"] < 60:
        raise MediaError("Recording is shorter than 60 seconds.")
    if route["duration_seconds"] > 12 * 3600:
        raise MediaError("This drive exceeds YouTube's 12-hour video limit.")
    ranges = route["ranges"]
    numbers = [number for start, end in ranges for number in range(start, end + 1)]
    report("preflight", f"Checking {len(numbers)} retained segments and recorded frame timing")
    segments = []
    for start, end in ranges:
        segments.extend(read_segments(route["id"], dict(settings, fill_missing_frames=True, per_camera_alignment=True),
                                      host, start, end, report))
    if [segment["segment"] for segment in segments] != numbers:
        raise MediaError("Telemetry does not cover all selected segments.")
    frames, raw_gps = [], []
    offset = round(route["start"]["epoch"] * 1e9) - segments[0]["road_first"]
    previous = None
    for segment in segments:
        if previous and segment["segment"] == previous["segment"] + 1:
            step = segment["first_id"] - previous["last_id"]
            elapsed = segment["first_eof_ns"] - previous["last_eof_ns"]
            if not continuous_frame_join(previous, segment):
                raise MediaError(f"Frame discontinuity at segment {segment['segment']}.")
            if step > 1:
                frames.extend([previous["last_eof_ns"] + round(elapsed * missing / step) + offset, None]
                              for missing in range(1, step))
                previous["frame_count"] += step - 1
        segment["first_frame"] = len(frames)
        frames.extend([timestamp + offset, speed] for timestamp, speed in segment.pop("readings"))
        raw_gps.append({"segment": segment["segment"], "fixes": segment.pop("gps")})
        previous = segment
    if not frames:
        raise MediaError("No recorded video frames found.")
    duration = len(frames) / FPS
    if duration < 60:
        raise MediaError("Verified retained footage is shorter than 60 seconds.")
    if abs(duration - route["duration_seconds"]) > 1.5:
        raise MediaError("Recorded frame count and catalog duration disagree. Refresh the drive.")
    # Verify each retained contiguous run independently. Missing directories
    # create a cut in the output, while recorded clock timestamps still jump.
    runs = []
    for start, end in ranges:
        run = [segment for segment in segments if start <= segment["segment"] <= end]
        run_start = run[0]["first_frame"]
        run_end = run[-1]["first_frame"] + run[-1]["frame_count"]
        runs.append((run, run_start, run_end))
    alignments = [join_camera_timelines(run, LAYOUTS[settings["layout"]], end-start)
                  for run, start, end in runs]
    notes = []
    if route["state"] == "incomplete":
        notes.append("Incomplete drive: only retained segments are included. Missing recording intervals are omitted.")
    names = {"fcamera": "Forward", "ecamera": "Wide", "dcamera": "Driver"}
    for camera in LAYOUTS[settings["layout"]]:
        timings = [alignment[camera] for alignment in alignments]
        held = sum(sum(count for _, count in timing["gaps"]) + timing["trailing"] for timing in timings)
        leading = sum(timing["leading"] for timing in timings)
        if held:
            notes.append(f"{names[camera]}: {held} missing frames ({held / FPS:.2f} s) "
                         "hold the preceding recorded image.")
        if leading:
            notes.append(f"{names[camera]}: {leading} initial missing frames are shown in black.")
    if settings["speed"] and any(speed is None for _, speed in frames):
        notes.append("Speed is hidden where no timely recorded vehicle-speed sample exists.")

    timeline = []
    zone = route["start"]["zone"]
    fixes = valid_fixes(raw_gps)
    zones = timezone_timeline(fixes, zone) if settings["clock"] else []
    if settings["street"]:
        report("preflight", "Matching recorded GPS against cached OpenStreetMap roads")
        timeline, failed = road_timeline(fixes, location.candidate)
        if failed:
            notes.append("Some road map tiles were unavailable; unmatched street labels are hidden.")
        if not any(label for _, label in timeline):
            notes.append("No street and heading matches could be confirmed.")

    summary = {"route": route["id"], "frames": frames, "segments": segments,
               "settings": settings, "timezone": zone, "timezones": zones, "locations": timeline, "notes": notes,
               "camera_alignment": alignments[0] if len(alignments) == 1 else None}
    if settings["audio"]:
        # Prevent audio from either side of a missing interval spilling across
        # the hard cut. Each run is trimmed to its own retained video span.
        audio_plan = []
        previous_end = 0
        for run, start, end in runs:
            offset_samples = start * v06.SAMPLES_PER_FRAME
            local_segments = [dict(segment, first_frame=segment["first_frame"]-start) for segment in run]
            for piece in v06.audio_plan(local_segments, (end-start) * v06.SAMPLES_PER_FRAME):
                piece["start"] += offset_samples
                piece["end"] += offset_samples
                piece["silence_before"] = piece["start"] - previous_end
                audio_plan.append(piece)
                previous_end = piece["end"]
        summary["audio_plan"] = audio_plan
        plan = summary["audio_plan"]
        silence = sum(piece["silence_before"] for piece in plan) + len(frames) * v06.SAMPLES_PER_FRAME - plan[-1]["end"]
        if silence >= 1600:
            notes.append(f"{silence / v06.RATE:.2f} s of missing recorded audio is left silent to preserve synchronization.")
    return summary


def progress_file(path, stop, report, total):
    while not stop.wait(1):
        try:
            status = dict(line.split("=", 1) for line in path.read_text().splitlines() if "=" in line)
            done = min(total, int(status.get("frame", 0)))
            report("rendering", f"Encoded {done:,} of {total:,} frames", frames=done, total_frames=total)
        except (OSError, ValueError):
            continue


@contextmanager
def media_source(data, directory, host, report, software_test=False):
    total = len(data["frames"])
    settings = data["settings"]
    cameras = LAYOUTS[settings["layout"]]
    grid = settings["layout"] == "grid"
    panel_needed = grid or any(settings[key] for key in ("speed", "clock", "street", "logo"))
    if shutil.disk_usage(directory).free < 128 * 1024**2 + (total / FPS * 20000 if settings["audio"] else 0):
        raise MediaError("Insufficient temporary storage for the aligned audio and telemetry.")
    audio = None
    if settings["audio"]:
        report("audio", "Extracting and aligning recorded AAC audio")
        v06.SSH = ssh(host)
        audio = v06.build_audio(data, data["audio_plan"], directory)

    producers, inputs, descriptors = [], [], []
    progress = directory / "progress.txt"
    stop = threading.Event()
    monitor = None
    try:
        for camera in cameras:
            paths = [v06.segment_path(data["route"], segment["segment"], camera + ".hevc")
                     for segment in data["segments"]]
            producer = subprocess.Popen(ssh(host) + [shlex.join(["cat", *paths])], stdout=subprocess.PIPE)
            producers.append((camera, producer))
            descriptors.append(producer.stdout.fileno())
            inputs += ["-thread_queue_size", "8"]
            if not software_test:
                inputs += ["-hwaccel", "videotoolbox", "-hwaccel_output_format", "videotoolbox_vld"]
            inputs += ["-r", str(FPS), "-f", "hevc", "-i", f"pipe:{producer.stdout.fileno()}"]
        if panel_needed:
            path = directory / "telemetry.json"
            path.write_text(json.dumps({key: data[key] for key in ("settings", "frames", "timezone", "locations")} | {"timezones": data.get("timezones", [])}))
            python = os.environ.get("COMMA_V05_PYTHON", "/usr/bin/python3")
            panel = subprocess.Popen([python, "-B", str(HERE / "render.py"), str(path)], stdout=subprocess.PIPE)
            producers.append(("telemetry", panel))
            descriptors.append(panel.stdout.fileno())
            inputs += ["-thread_queue_size", "8", "-f", "image2pipe", "-framerate", str(FPS),
                       "-c:v", "png", "-i", f"pipe:{panel.stdout.fileno()}"]
        audio_index = len(cameras) + int(panel_needed)
        if audio:
            inputs += ["-i", str(audio)]

        filters = []
        camera_format = "format=yuv420p" if software_test else "hwdownload,format=nv12,format=yuv420p"
        for i, camera in enumerate(cameras):
            timing = camera_timing_filter(data["camera_alignment"][camera])
            chain = camera_format + ("," + timing if timing else "")
            filters.append(f"[{i}:v]{chain}[c{i}]")
        if grid:
            filters += ["[3:v]scale=in_range=full:out_range=limited,format=yuv420p[panel]",
                        grid_filter(settings, cameras)]
            video = "[v]"
        elif panel_needed:
            filters.append("[c0][1:v]overlay=shortest=1:format=yuv420[v]")
            video = "[v]"
        else:
            video = "[c0]"
        encoding = ["-c:v", "libx264", "-preset", "ultrafast", "-crf", "24"] if software_test else [
            "-c:v", "h264_videotoolbox", "-allow_sw", "0", "-profile:v", "high",
            "-b:v", "9842k" if grid else "3500k"]
        command = FFMPEG + ["-nostats", "-progress", str(progress)] + inputs + [
            "-filter_complex", ";".join(filters), "-map", video,
        ] + encoding + ["-bf", "0", "-pix_fmt", "yuv420p"]
        if audio:
            command += ["-map", f"{audio_index}:a:0", "-c:a", "copy", "-bsf:a", "noise=drop=lt(pts\\,0)"]
        else:
            command += ["-an"]
        error_path = directory / "ffmpeg-errors.txt"
        with error_path.open("wb") as errors:
            encoder = subprocess.Popen(command + MP4, stdout=subprocess.PIPE, stderr=errors, pass_fds=tuple(descriptors))
        for _, producer in producers:
            producer.stdout.close()
        producers.append(("FFmpeg", encoder))
        report("rendering", f"Streaming {total:,} frames", total_frames=total, frames=0)
        monitor = threading.Thread(target=progress_file, args=(progress, stop, report, total), daemon=True)
        monitor.start()

        def verify():
            if encoder.wait(timeout=30):
                message = error_path.read_text(errors="replace")
                if "Cannot create compression session" in message or "Failed to create VideoToolbox" in message:
                    raise MediaError("VideoToolbox was unavailable. Start v10 in regular macOS Terminal.")
                raise MediaError("FFmpeg could not finish the selected drive: " + message[-300:].strip())
            for name, child in producers[:-1]:
                if child.wait(timeout=30):
                    raise MediaError(f"The {name} source stream failed.")
            decoded = {
                int(index): int(count)
                for index, count in re.findall(
                    r"Input stream #(\d+):0 \(video\):[^\n]*?; (\d+) frames decoded;",
                    error_path.read_text(errors="replace")
                )
            }
            for index, camera in enumerate(cameras):
                expected = data["camera_alignment"][camera]["source_frame_count"]
                if decoded.get(index) != expected:
                    raise MediaError(f"{camera}: decoded {decoded.get(index, 'unknown')} source frames; "
                                     f"expected {expected} recorded frames.")
            status = dict(line.split("=", 1) for line in progress.read_text().splitlines() if "=" in line)
            if status.get("progress") != "end" or int(status.get("frame", -1)) != total:
                raise MediaError("Encoded frame count does not match the selected drive.")
            if abs(int(status.get("out_time_us", 0)) - total / FPS * 1e6) > 150000:
                raise MediaError("Encoded duration does not match the recorded frame count.")
            stop.set()
            report("finalizing", "All recorded frames verified; finalizing the private upload", frames=total, total_frames=total)

        yield encoder.stdout, verify
    finally:
        stop.set()
        if monitor:
            monitor.join(timeout=2)
        for _, child in reversed(producers):
            if child.stdout:
                child.stdout.close()
            if child.poll() is None:
                child.terminate()
                try:
                    child.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait()
