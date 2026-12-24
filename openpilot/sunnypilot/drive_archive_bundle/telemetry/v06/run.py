"""Select one comma route range and export its v05 layout and recorded audio."""

import argparse
from datetime import datetime
from fractions import Fraction
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from zoneinfo import ZoneInfo

HERE = Path(__file__).resolve().parent
REMOTE_ROOT = "/data/media/0/realdata"
REMOTE_PYTHON = "/usr/local/venv/bin/python"
SSH = [
    "ssh", "-T", "-o", "Compression=no", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10",
    "-o", "ServerAliveInterval=10", "-o", "ServerAliveCountMax=3", "comma@127.0.0.1",
]
FFMPEG = ["ffmpeg", "-nostdin", "-hide_banner", "-xerror"]
RATE = 16_000
FPS = 20
SAMPLES_PER_FRAME = RATE // FPS
CAMERAS = ("ecamera", "fcamera", "dcamera")
WINNIPEG = ZoneInfo("America/Winnipeg")

COMPOSITION = (
    "[0:v]hwdownload,format=nv12,format=yuv420p[wide];"
    "[1:v]hwdownload,format=nv12,format=yuv420p[front];"
    "[2:v]hwdownload,format=nv12,format=yuv420p[driver];"
    "[3:v]scale=in_range=full:out_range=limited,format=yuv420p[telemetry];"
    "[wide][front][driver][telemetry]"
    "xstack=inputs=4:layout=0_0|1928_0|0_1208|1928_1208:shortest=1[v]"
)


def select_route(request, start, end):
    if not re.fullmatch(r"(?:[0-9]{1,8}|[0-9]{8}--[0-9a-f]{10})", request):
        raise ValueError("Use a route number such as 885 or a full route ID such as 00000885--1d3bdc7b16")
    listing = subprocess.check_output(SSH + [f"ls -1 {REMOTE_ROOT}"], text=True)
    matches = {}
    for entry in listing.splitlines():
        match = re.fullmatch(r"([0-9]{8}--[0-9a-f]{10})--([0-9]+)", entry)
        if match:
            route, segment = match.groups()
            if route == request or route.split("--", 1)[0] == request.zfill(8):
                matches.setdefault(route, set()).add(int(segment))
    if len(matches) != 1:
        description = "not found" if not matches else f"ambiguous ({', '.join(sorted(matches))})"
        raise ValueError(f"Route {request} is {description}")
    route, available = next(iter(matches.items()))
    missing = next((number for number in range(start, end + 1) if number not in available), None)
    if missing is not None:
        raise ValueError(f"Route {route} is missing requested segment {missing}")
    return route


def read_telemetry(route, start, end):
    command = shlex.join([REMOTE_PYTHON, "-B", "-", route, str(start), str(end)])
    result = subprocess.check_output(SSH + [f"cd /data/openpilot && {command}"],
                                     input=(HERE / "extract.py").read_bytes())
    return json.loads(result)


def segment_path(route, segment, filename):
    return f"{REMOTE_ROOT}/{route}--{segment}/{filename}"


def audio_plan(segments, total_samples):
    origins = [
        s["first_frame"] * SAMPLES_PER_FRAME + s["audio_offset_samples"] for s in segments
    ]
    limits = [origin + s["audio_packets"] * 1024 for origin, s in zip(origins, segments)]
    starts, ends = [max(0, origins[0])], []
    for i, segment in enumerate(segments[1:], start=1):
        boundary = segment["first_frame"] * SAMPLES_PER_FRAME
        end = min(limits[i - 1], max(boundary, origins[i]))
        ends.append(end)
        starts.append(max(end, origins[i]))
    ends.append(min(total_samples, limits[-1]))

    plan = []
    previous_end = 0
    for segment, origin, start, end in zip(segments, origins, starts, ends):
        if end <= start or start < previous_end or start < origin:
            raise ValueError(f"Unexpected audio coverage for segment {segment['segment']}")
        plan.append({
            "segment": segment["segment"], "trim_start": start - origin, "trim_end": end - origin,
            "start": start, "end": end, "silence_before": start - previous_end,
        })
        previous_end = end
    return plan


def format_time(ns):
    return datetime.fromtimestamp(ns / 1_000_000_000, WINNIPEG).isoformat(timespec="milliseconds")


def report_joins(data, plan):
    frames, segments = data["frames"], data["segments"]
    print(f"{data['route']}, segments {segments[0]['segment']}–{segments[-1]['segment']}: "
          f"{len(frames)} frames, {len(frames) / FPS:.3f} s", flush=True)
    print(f"Winnipeg clock: {format_time(frames[0][0])} through {format_time(frames[-1][0])}", flush=True)
    for previous, current, splice in zip(segments, segments[1:], plan[1:]):
        pos = current["first_frame"]
        previous_wall, previous_speed, previous_gap = frames[pos - 1]
        current_wall, speed, gap = frames[pos]
        boundary_samples = pos * SAMPLES_PER_FRAME
        print(
            f"Join {previous['segment']}→{current['segment']} at {pos / FPS:.3f} s: "
            f"frame IDs {previous['last_id']}→{current['first_id']}; "
            f"clock {format_time(previous_wall)} → {format_time(current_wall)} "
            f"({(current_wall - previous_wall) / 1e6:.3f} ms); "
            f"speed {previous_speed}→{speed} KM/H "
            f"(samples {previous_gap / 1e6:.1f}/{gap / 1e6:.1f} ms from frames); "
            f"audio splice {splice['start'] / RATE:.6f} s "
            f"({(splice['start'] - boundary_samples) * 1000 / RATE:+.2f} ms from video boundary, "
            f"{splice['silence_before']} silence samples).",
            flush=True,
        )
    silence = sum(piece["silence_before"] for piece in plan) + len(frames) * SAMPLES_PER_FRAME - plan[-1]["end"]
    print(f"Uncovered audio: {silence} samples. Maximum speed sample distance: "
          f"{data['max_speed_gap_ns'] / 1e6:.1f} ms.", flush=True)


def build_audio(data, plan, directory):
    inputs, filters, names = [], [], []
    for i, (segment, piece) in enumerate(zip(data["segments"], plan)):
        path = directory / f"audio-{segment['segment']}.aac"
        remote_path = segment_path(data["route"], segment["segment"], "qcamera.ts")
        remote = shlex.join([
            "/usr/local/venv/bin/ffmpeg", "-nostdin", "-v", "error", "-xerror",
            "-i", remote_path, "-map", "0:a:0", "-c:a", "copy", "-f", "adts", "pipe:1",
        ])
        with path.open("wb") as output:
            subprocess.run(SSH + [remote], stdout=output, check=True)
        count = subprocess.check_output([
            "ffprobe", "-v", "error", "-count_packets", "-select_streams", "a:0",
            "-show_entries", "stream=nb_read_packets", "-of", "csv=p=0", str(path),
        ], text=True).strip()
        if count != str(segment["audio_packets"]):
            raise ValueError(f"Incomplete AAC transfer from segment {segment['segment']}")
        inputs.extend(["-f", "aac", "-i", str(path)])
        audio_filter = f"atrim=start_sample={piece['trim_start']}:end_sample={piece['trim_end']},asetpts=PTS-STARTPTS"
        if piece["silence_before"]:
            audio_filter += f",adelay={piece['silence_before']}S:all=1"
        name = f"[a{i}]"
        filters.append(f"[{i}:a]{audio_filter}{name}")
        names.append(name)

    total = len(data["frames"]) * SAMPLES_PER_FRAME
    tail = total - plan[-1]["end"]
    chain = f"concat=n={len(plan)}:v=0:a=1"
    if tail:
        chain += f",apad=pad_len={tail}"
    filters.append("".join(names) + f"{chain},asettb=1/{RATE},asetpts=N[audio]")
    audio_path = directory / "aligned.m4a"
    subprocess.run(FFMPEG + ["-v", "error"] + inputs + [
        "-filter_complex", ";".join(filters), "-map", "[audio]", "-c:a", "aac", "-b:a", "48k", str(audio_path),
    ], check=True)
    return audio_path


def compose(route, segments, readings, audio, partial):
    producers, inputs = [], []
    try:
        for camera in CAMERAS:
            paths = [segment_path(route, entry["segment"], f"{camera}.hevc") for entry in segments]
            producer = subprocess.Popen(SSH + [shlex.join(["cat", *paths])], stdout=subprocess.PIPE)
            producers.append(producer)
            inputs.extend([
                "-hwaccel", "videotoolbox", "-hwaccel_output_format", "videotoolbox_vld",
                "-r", str(FPS), "-f", "hevc", "-i", f"pipe:{producer.stdout.fileno()}",
            ])

        panel = subprocess.Popen([sys.executable, "-B", str(HERE / "render.py"), str(readings)],
                                 stdout=subprocess.PIPE)
        producers.append(panel)
        descriptors = tuple(producer.stdout.fileno() for producer in producers)
        subprocess.run(FFMPEG + ["-benchmark"] + inputs + [
            "-thread_queue_size", "8", "-f", "image2pipe", "-framerate", str(FPS), "-c:v", "png",
            "-i", f"pipe:{panel.stdout.fileno()}", "-i", str(audio),
            "-filter_complex", COMPOSITION, "-map", "[v]", "-map", "4:a:0",
            "-c:v", "h264_videotoolbox", "-allow_sw", "0", "-profile:v", "high",
            "-b:v", "9842k", "-pix_fmt", "yuv420p", "-c:a", "copy", "-movflags", "+faststart",
            str(partial),
        ], pass_fds=descriptors, check=True)
        for producer in producers:
            producer.stdout.close()
        for name, producer in zip((*CAMERAS, "telemetry"), producers):
            if producer.wait(timeout=15):
                raise ValueError(f"Incomplete {name} stream")
    finally:
        for producer in producers:
            producer.stdout.close()
            if producer.poll() is None:
                producer.terminate()
                try:
                    producer.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    producer.kill()
                    producer.wait()


def validate_output(video, audio, frames):
    streams = json.loads(subprocess.check_output(["ffprobe", "-v", "error", "-show_streams",
                                                 "-of", "json", str(video)]))["streams"]
    duration = Fraction(frames, FPS)
    visual, sound = streams
    if (visual["codec_name"], visual["width"], visual["height"], visual["avg_frame_rate"], int(visual["nb_frames"])) != (
            "h264", 3856, 2416, "20/1", frames):
        raise ValueError("Output video geometry, rate or frame count is incorrect")
    if (sound["codec_name"], sound["sample_rate"], sound["channels"]) != ("aac", str(RATE), 1):
        raise ValueError("Output audio format is incorrect")
    for stream in streams:
        if int(stream["start_pts"]) or int(stream["duration_ts"]) * Fraction(stream["time_base"]) != duration:
            raise ValueError("Output track start or duration does not match the video timeline")
    hashes = [
        subprocess.check_output(FFMPEG + ["-v", "error", "-i", str(path), "-map", "0:a:0",
                                         "-c", "copy", "-f", "streamhash", "-"])
        for path in (audio, video)
    ]
    if hashes[0] != hashes[1]:
        raise ValueError("Output audio packets differ from the aligned audio input")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--route", required=True, help="route number or full route ID")
    parser.add_argument("--start", required=True, type=int, help="first segment, inclusive")
    parser.add_argument("--end", required=True, type=int, help="last segment, inclusive")
    parser.add_argument("--output", type=Path, help="new MP4 path")
    parser.add_argument("--check", action="store_true", help="check source alignment without rendering")
    args = parser.parse_args()
    if args.start < 0 or args.end < args.start:
        parser.error("choose nonnegative segment numbers with --start followed by --end")
    if not args.check and (not args.output or args.output.suffix.lower() != ".mp4"):
        parser.error("--output must be an MP4 path for a video export")

    route = select_route(args.route, args.start, args.end)
    print(f"Reading telemetry and AAC timing for {route}", flush=True)
    data = read_telemetry(route, args.start, args.end)
    frames = len(data["frames"])
    plan = audio_plan(data["segments"], frames * SAMPLES_PER_FRAME)
    report_joins(data, plan)
    if args.check:
        return

    output = args.output.absolute()
    if output.exists() or output.is_symlink():
        raise ValueError(f"Output already exists: {output}")
    if not output.parent.is_dir():
        raise ValueError(f"Output directory does not exist: {output.parent}")
    estimate = frames / FPS * 10_000_000 / 8
    if shutil.disk_usage(output.parent).free < estimate * 1.1 + 64 * 1024 * 1024:
        raise ValueError("Insufficient space for the estimated video size")
    try:
        from PIL import Image
    except ImportError as error:
        raise ValueError(f"Pillow is unavailable in {sys.executable}. Set COMMA_V06_PYTHON to a Python with Pillow.") from error

    with TemporaryDirectory(prefix=".comma-v06.", dir=output.parent) as working:
        directory = Path(working)
        readings = directory / "readings.json"
        readings.write_text(json.dumps(data))
        print("Extracting recorded audio and aligning sample positions", flush=True)
        audio = build_audio(data, plan, directory)
        partial = directory / "output.mp4"
        print("Exporting the four-quadrant video with VideoToolbox", flush=True)
        compose(route, data["segments"], readings, audio, partial)
        validate_output(partial, audio, frames)
        os.link(partial, output)
    print(f"Completed {output} with {frames} frames and verified audio packets.")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        sys.exit(f"v06: {error}")
