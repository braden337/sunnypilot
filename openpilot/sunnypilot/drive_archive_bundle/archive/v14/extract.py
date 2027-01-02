"""Read the selected cameras, frame timing, speed, GPS and audio metadata on the comma."""
import json
import math
import re
import subprocess
import sys
from bisect import bisect_left
from functools import lru_cache
from datetime import datetime, timezone
from statistics import median_low
from pathlib import Path

from openpilot.cereal import log
import zstandard

BASE = Path("/data/media/0/realdata")
PROBE = "/usr/local/venv/bin/ffprobe"
CAMERAS = {"fcamera": "narrowRoadEncodeIdx", "ecamera": "wideRoadEncodeIdx", "dcamera": "cabinEncodeIdx"}
MAX_LOG = 64 * 1024 * 1024
FRAME_PERIOD_NS = 50_000_000
MAX_FRAME_PHASE_NS = FRAME_PERIOD_NS
MAX_SUSTAINED_PHASE_NS = FRAME_PERIOD_NS // 2
PHASE_WINDOW_FRAMES = 20
MAX_SMOOTH_DRIFT_NS = 250_000_000
MAX_DRIFT_PER_FRAME_NS = 2_000_000


@lru_cache(maxsize=64)
def stock_model_name(commit):
    """Read the default model at the exact recorded revision, never HEAD."""
    if not re.fullmatch(r"[0-9a-fA-F]{40}", commit):
        return None
    for filename in ("sunnypilot/models/model_name.py", "openpilot/sunnypilot/models/model_name.py"):
        try:
            result = subprocess.run(
                ["git", "show", f"{commit}:{filename}"],
                capture_output=True, text=True, timeout=5, check=True,
            )
        except (OSError, subprocess.SubprocessError):
            continue
        match = re.search(r'^DEFAULT_MODEL\s*=\s*["\']([^"\']+)["\']\s*$', result.stdout, re.MULTILINE)
        if match:
            return match.group(1)
    return None


def catalog_display_name(name, catalog):
    """Match the recorded identifier or unambiguous display-name stem."""
    normalized = name.strip().casefold()
    matches = set()
    for bundle in catalog:
        if not isinstance(bundle, dict):
            continue
        display = bundle.get("display_name") or bundle.get("displayName")
        short = bundle.get("short_name") or bundle.get("internalName") or ""
        if not isinstance(display, str) or not isinstance(short, str):
            continue
        stem = re.sub(r"\s*\([^()]+\)\s*$", "", display).strip()
        aliases = {short.casefold(), stem.casefold(),
                   re.sub(r"\s+model$", "", stem, flags=re.IGNORECASE).casefold()}
        if normalized in aliases:
            matches.add(display)
    return next(iter(matches)) if len(matches) == 1 else name


def model_from_init(init):
    params = {entry.key: entry.value for entry in init.params.entries
              if entry.key in ("ModelManager_ActiveBundle", "ModelRunnerTypeCache", "ModelManager_ModelsCache")}
    try:
        catalog = json.loads(params.get("ModelManager_ModelsCache", b"{}")).get("bundles", [])
        if not isinstance(catalog, list):
            catalog = []
    except (ValueError, TypeError, AttributeError):
        catalog = []
    try:
        active = json.loads(params.get("ModelManager_ActiveBundle", b"{}"))
        name = (active.get("displayName") or active.get("display_name")
                or active.get("internalName") or active.get("short_name"))
        if isinstance(name, str) and name and params.get("ModelRunnerTypeCache") != b"2":
            return "custom", catalog_display_name(name, catalog)
    except (ValueError, TypeError, AttributeError):
        pass
    # Runner 2 is stock in sunnypilot's recorded schema. Resolve its name
    # against the historical checkout, not the model installed today.
    if params.get("ModelRunnerTypeCache") == b"2":
        name = stock_model_name(str(init.gitCommit))
        if name:
            return "stock", catalog_display_name(name, catalog)
    return None, None


def release_metadata(init):
    # The home screen reads these manager-written parameters. initData.version
    # can be a different build version from the one shown to the driver.
    keys = {"Version", "GitBranch", "GitCommit", "GitCommitDate"}
    params = {entry.key: entry.value.decode("utf-8", errors="replace")
              for entry in init.params.entries if entry.key in keys}
    commit_date = params.get("GitCommitDate") or str(init.gitCommitDate)
    try:
        timestamp = int(commit_date.strip("'").split()[0])
        date_label = datetime.fromtimestamp(timestamp, timezone.utc).strftime("%b %d, %Y")
    except (ValueError, IndexError, OSError, OverflowError):
        date_label = ""
    return {
        "version": params.get("Version", ""),
        "branch": params.get("GitBranch") or str(init.gitBranch),
        "commit": (params.get("GitCommit") or str(init.gitCommit))[:7],
        "commit_date": date_label,
    }


def audio_timing(path, frame_ns, frame_count):
    streams = json.loads(subprocess.check_output([
        PROBE, "-v", "error", "-show_entries",
        "stream=codec_type,codec_name,profile,time_base,start_pts,sample_rate,channels",
        "-of", "json", str(path)
    ]))["streams"]
    video = next((s for s in streams if s["codec_type"] == "video"), {})
    audio = next((s for s in streams if s["codec_type"] == "audio"), {})
    if (video.get("time_base"), audio.get("time_base"), audio.get("codec_name"),
            audio.get("profile"), audio.get("sample_rate"), audio.get("channels")) != (
            "1/90000", "1/90000", "aac", "LC", "16000", 1):
        raise ValueError("Recorded audio is absent or has an unsupported format. Turn off audio to export this drive.")
    modulus = 1 << 33
    first_pts = round(frame_ns * 90000 / 1e9)

    def delta(a, b):
        return (a - b + modulus // 2) % modulus - modulus // 2

    if abs(delta(int(video["start_pts"]), first_pts)) > 180000:
        raise ValueError("qcamera and selected camera start times differ by over two seconds")
    audio_pts = int(audio["start_pts"])
    packets = json.loads(subprocess.check_output([
        PROBE, "-v", "error", "-select_streams", "a:0", "-show_packets",
        "-show_entries", "packet=pts,duration", "-of", "json", str(path)
    ]))["packets"]
    if not packets or any(delta(int(packet["pts"]), audio_pts) != 5760 * i
                          or int(packet["duration"]) != 5760 for i, packet in enumerate(packets)):
        raise ValueError("Recorded AAC packets are missing or discontinuous")
    offset = round(delta(audio_pts, first_pts) * 16000 / 90000)
    # A recording can begin before its audio input is initialized. Preserve the
    # actual leading gap and align the available samples. Reject timestamps that
    # have no coverage within the video segment.
    if offset >= frame_count * 800 or offset + len(packets) * 1024 <= 0:
        raise ValueError("Recorded audio has no timestamp overlap with the selected camera")
    return {"audio_packets": len(packets), "audio_offset_samples": offset}


def frame_phase(frames):
    """Estimate the capture clock phase from recorded frame IDs and EOF times."""
    return median_low([timestamp - frame_id * FRAME_PERIOD_NS for frame_id, timestamp in frames])


def frame_timeline(frames, number, allow_gaps):
    if not frames:
        raise ValueError(f"Segment {number}: no camera frames")
    phases = [timestamp - frame_id * FRAME_PERIOD_NS for frame_id, timestamp in frames]
    center = median_low(phases)
    # Individual EOF times can jitter and compensate on the next frame. Check
    # the stable frame-ID clock and require a bounded, monotonic capture
    # timeline. A sustained phase shift is a different problem from jitter.
    outside_clock = any(abs(phase - center) > MAX_FRAME_PHASE_NS for phase in phases)
    smooth_drift = outside_clock and max(phases) - min(phases) <= MAX_SMOOTH_DRIFT_NS and all(
        abs(after - before) <= MAX_DRIFT_PER_FRAME_NS * (next_frame[0] - previous_frame[0])
        for before, after, previous_frame, next_frame in zip(phases, phases[1:], frames, frames[1:])
    )
    if outside_clock and not smooth_drift:
        raise ValueError(f"Segment {number}: camera timestamp is outside the frame-ID clock")
    # Compare neighboring windows so smooth drift within the bounded
    # frame-ID clock does not look like a jump. Slide the boundary so an
    # abrupt change cannot hide inside one window.
    window = PHASE_WINDOW_FRAMES
    local_phases = [median_low(phases[start:start + window])
                    for start in range(len(phases) - window + 1)]
    if not smooth_drift and any(abs(after - before) > MAX_SUSTAINED_PHASE_NS
           for before, after in zip(local_phases, local_phases[window:])):
        raise ValueError(f"Segment {number}: camera clock has a sustained timing discontinuity")

    gaps = []
    timestamps = [frames[0][1]]
    for i, ((frame_id, timestamp), (next_id, next_time)) in enumerate(zip(frames, frames[1:]), 1):
        step = next_id - frame_id
        elapsed = next_time - timestamp
        if step < 1 or elapsed <= 0:
            raise ValueError(f"Segment {number}: camera frame IDs or timestamps are not increasing")
        if step > 1:
            if not allow_gaps or step > 1200:
                raise ValueError(f"Segment {number}: camera frame gap or timestamp discontinuity")
            gaps.append([i, step - 1])
            timestamps.extend(timestamp + round(elapsed * missing / step) for missing in range(1, step))
        timestamps.append(next_time)
    return timestamps, gaps


def camera_timing(frames, number, allow_gaps):
    _, gaps = frame_timeline(frames, number, allow_gaps)
    return {
        "first_id": frames[0][0], "last_id": frames[-1][0],
        "first_eof_ns": frames[0][1], "last_eof_ns": frames[-1][1],
        "clock_phase_ns": frame_phase(frames),
        "source_frame_count": len(frames), "gaps": gaps,
    }


def segment(route, number, cameras, settings, first, final):
    path = BASE / f"{route}--{number}"
    required = [name + ".hevc" for name in cameras] + ["rlog.zst"]
    if settings["audio"]:
        required.append("qcamera.ts")
    for filename in required:
        if not (path / filename).is_file() or not (path / filename).stat().st_size:
            raise ValueError(f"Segment {number} has no usable {filename}")

    indices = {CAMERAS[camera]: {} for camera in cameras}
    # The road index supplies a known route-start clock reference for wide-only exports.
    indices.setdefault("narrowRoadEncodeIdx", {})
    speeds, gps = [], []
    versions, logged_versions, models = set(), set(), set()
    release_versions, branches, commits, commit_dates = set(), set(), set(), set()
    initial_models, running_models = set(), set()
    with (path / "rlog.zst").open("rb") as handle, zstandard.ZstdDecompressor().stream_reader(handle) as stream:
        raw = stream.read(MAX_LOG + 1)
    if len(raw) > MAX_LOG:
        raise ValueError(f"Segment {number} exceeds the log limit")
    for event in log.Event.read_multiple_bytes(raw):
        kind = event.which()
        if kind in indices:
            item = getattr(event, kind)
            if item.type == "fullHEVC" and item.segmentNum == number:
                if item.segmentId in indices[kind]:
                    raise ValueError(f"Duplicate frame position in segment {number}")
                indices[kind][item.segmentId] = (item.frameId, item.timestampEof)
        elif kind == "carState" and event.valid and math.isfinite(event.carState.vEgo):
            speeds.append((event.logMonoTime, event.carState.vEgo))
        elif kind == "initData":
            init = event.initData
            if init.version:
                versions.add(str(init.version))
            release = release_metadata(init)
            for key, values in (("version", release_versions), ("branch", branches),
                                ("commit", commits), ("commit_date", commit_dates)):
                if release[key]:
                    values.add(release[key])
            runner, name = model_from_init(init)
            if name:
                initial_models.add((runner, name))
        elif kind == "managerState":
            running_models.update(str(process.name) for process in event.managerState.processes
                                  if process.running and process.name in ("modeld", "modeld_tinygrad"))
        elif kind in ("logMessage", "errorLogMessage"):
            try:
                context = json.loads(str(getattr(event, kind))).get("ctx", {})
                if "sunnypilot" in str(context.get("origin", "")).lower() and context.get("version"):
                    logged_versions.add(str(context["version"]))
            except (ValueError, TypeError, AttributeError):
                pass
        elif kind == "modelManagerSP" and event.valid:
            bundle = event.modelManagerSP.activeBundle
            if bundle.displayName and "modeld" not in running_models:
                models.add(str(bundle.displayName))
        elif kind in ("gpsLocationExternal", "gpsLocation") and (settings["street"] or settings["clock"]):
            fix = getattr(event, kind)
            gps.append({"unix_ms": fix.unixTimestampMillis, "valid": bool(event.valid),
                        "fix": bool(fix.hasFix), "lat": fix.latitude, "lon": fix.longitude,
                        "speed": fix.speed, "bearing": fix.bearingDeg})

    # Corroborate the init snapshot with the actual running daemon when
    # managerState is present. Custom names from active events take priority.
    if running_models == {"modeld"}:
        models.clear()
    for runner, name in initial_models:
        expected = "modeld" if runner == "stock" else "modeld_tinygrad"
        if not running_models or expected in running_models:
            if runner == "stock" or not models:
                models.add(name)

    ordered = {}
    for kind, values in indices.items():
        if not values or set(values) != set(range(len(values))):
            raise ValueError(f"Segment {number}: missing or noncontiguous {kind} file positions")
        ordered[kind] = [values[i] for i in range(len(values))]
    selected = {camera: ordered[CAMERAS[camera]] for camera in cameras}
    independent = settings.get("per_camera_alignment", False)
    allow_gaps = settings.get("fill_missing_frames", False)
    counts = [len(frames) for frames in selected.values()]

    if independent:
        # Frame IDs are shared between cameras, but their encoded frame counts
        # can differ. The road camera anchors the grid clock. Match actual
        # frame IDs and retain the complete time span at the route endpoints.
        reference = selected["fcamera"] if len(cameras) > 1 else selected[cameras[0]]
        timestamps, gaps = frame_timeline(reference, number, allow_gaps)
        first_id, last_id = reference[0][0], reference[-1][0]
        camera_timelines = {
            camera: camera_timing(frames, number, allow_gaps)
            for camera, frames in selected.items()
        }
        if len(cameras) > 1:
            if first:
                first_id = min(frames[0][0] for frames in selected.values())
            if final:
                last_id = max(frames[-1][0] for frames in selected.values())

            leading = reference[0][0] - first_id
            trailing = last_id - reference[-1][0]
            if leading > 1200 or trailing > 1200:
                raise ValueError(f"Segment {number}: camera endpoints are too far apart")
            first_time, last_time = timestamps[0], timestamps[-1]
            timestamps = ([first_time - i * 50000000 for i in range(leading, 0, -1)] +
                          timestamps +
                          [last_time + i * 50000000 for i in range(1, trailing + 1)])

            reference_phase = frame_phase(reference)
            for camera, timing in camera_timelines.items():
                if abs(timing["clock_phase_ns"] - reference_phase) >= FRAME_PERIOD_NS:
                    raise ValueError(f"Segment {number}: {camera} clock differs from the road camera by at least one frame")
        length = len(reference)
    else:
        # Keep the legacy response for any archive server that is still running
        # the previous pipeline in memory. It cannot apply independent gaps.
        length = min(counts)
        frames = selected[cameras[0]][:length]
        if len(cameras) > 1:
            maximum_difference = 2 if final else 0
            if max(counts) - length > maximum_difference:
                raise ValueError(f"Segment {number}: camera frame counts differ; choose a single camera")
            for camera in cameras[1:]:
                for a, b in zip(frames, selected[camera][:length]):
                    if a[0] != b[0]:
                        raise ValueError(f"Segment {number}: cameras do not align; choose a single camera")
        reference_phase = frame_phase(frames)
        for camera in cameras[1:]:
            frame_timeline(selected[camera][:length], number, allow_gaps)
            if abs(frame_phase(selected[camera][:length]) - reference_phase) >= FRAME_PERIOD_NS:
                raise ValueError(f"Segment {number}: {camera} clock differs from the reference camera by at least one frame")
        timestamps, gaps = frame_timeline(frames, number, allow_gaps)
        first_id, last_id = frames[0][0], frames[-1][0]
        reference = frames
    speeds.sort()
    times = [timestamp for timestamp, _ in speeds]
    covered = distance = 0.0
    maximum = None
    for (a, av), (b, bv) in zip(speeds, speeds[1:]):
        left, right = max(a, timestamps[0]), min(b, timestamps[-1] + 50000000)
        if right <= left or not 0 < b-a <= 500000000:
            continue
        dt = (right-left) / 1e9
        va = max(0, av + (bv-av)*(left-a)/(b-a))
        vb = max(0, av + (bv-av)*(right-a)/(b-a))
        covered += dt
        distance += (va+vb)/2*dt
        maximum = max(va, vb, maximum or 0)
    readings = []
    for timestamp in timestamps:
        speed = None
        if settings["speed"] and times:
            i = bisect_left(times, timestamp)
            sample = min(speeds[max(0, i - 1):i + 1], key=lambda item: abs(item[0] - timestamp))
            if abs(sample[0] - timestamp) <= 125000000:
                speed = max(0, math.floor(sample[1] * 3.6 + 0.5))
        readings.append([timestamp, speed])
    result = {
        "segment": number, "frame_count": len(timestamps), "source_frame_count": length,
        "gaps": gaps, "first_id": first_id, "last_id": last_id,
        "first_eof_ns": timestamps[0], "last_eof_ns": timestamps[-1],
        "clock_phase_ns": frame_phase(reference),
        "road_first": ordered["narrowRoadEncodeIdx"][0][1],
        "camera_counts": counts,
        "readings": readings, "gps": gps,
        "trip": {"covered_seconds": covered, "distance_m": distance, "max_mps": maximum,
                 "versions": sorted(release_versions or logged_versions or versions),
                 "branches": sorted(branches), "commits": sorted(commits),
                 "commit_dates": sorted(commit_dates), "models": sorted(models)},
    }
    if independent:
        result["camera_timelines"] = camera_timelines
    if settings["audio"]:
        result.update(audio_timing(path / "qcamera.ts", timestamps[0], len(timestamps)))
    return result


if __name__ == "__main__":
    route, start, end, settings_json = sys.argv[1:]
    settings = json.loads(settings_json)
    cameras = {"front": ["fcamera"], "wide": ["ecamera"], "grid": ["ecamera", "fcamera", "dcamera"]}[settings["layout"]]
    try:
        for number in range(int(start), int(end) + 1):
            print(json.dumps(segment(route, number, cameras, settings, number == int(start), number == int(end)),
                             separators=(",", ":")), flush=True)
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        sys.exit(str(exc))
