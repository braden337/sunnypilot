"""Durable independently encoded MP4 checkpoints, one camera segment at a time."""

import hashlib
import json
import os
from pathlib import Path
import struct
import shlex
import subprocess
from tempfile import TemporaryDirectory

from pipeline import (FPS, LAYOUTS, MediaError, camera_timing_filter,
                      join_camera_timelines, media_source, prepare, ssh, v06)

MAX_FRAGMENT = 256 * 1024 * 1024


def durable_replace(source, target):
    with source.open("rb") as handle:
        os.fsync(handle.fileno())
    source.replace(target)
    # Flush the directory entry as well as the file contents.
    fd = os.open(target.parent, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def save_json(path, data):
    temporary = path.with_suffix(".part")
    temporary.write_text(json.dumps(data, separators=(",", ":"), allow_nan=False))
    temporary.chmod(0o600)
    durable_replace(temporary, path)


def boxes(data, start=0, end=None):
    end = len(data) if end is None else end
    while start < end:
        if start + 8 > end:
            raise MediaError("Incomplete MP4 box.")
        size, kind = struct.unpack_from(">I4s", data, start)
        header = 8
        if size == 1:
            size = struct.unpack_from(">Q", data, start + 8)[0]
            header = 16
        if size < header or start + size > end:
            raise MediaError("Invalid MP4 box length.")
        yield kind, start, start + header, start + size
        start += size


def track_info(init):
    tracks = {}
    for kind, _, body, end in boxes(init):
        if kind != b"moov":
            continue
        for kind, _, body, end in boxes(init, body, end):
            if kind != b"trak":
                continue
            track_id = scale = None
            handler = None
            for kind, _, body, end in boxes(init, body, end):
                if kind == b"tkhd":
                    track_id = struct.unpack_from(">I", init, body + (20 if init[body] else 12))[0]
                elif kind == b"mdia":
                    for sub, _, b, e in boxes(init, body, end):
                        if sub == b"mdhd":
                            scale = struct.unpack_from(">I", init, b + (20 if init[b] else 12))[0]
                        elif sub == b"hdlr":
                            handler = init[b + 8:b + 12].decode("ascii")
            if track_id is None or not scale or not handler:
                raise MediaError("MP4 initialization track is incomplete.")
            tracks[track_id] = [handler, scale]
    return tracks


def assemble(path, previous, video_frames, audio_packets):
    """Keep one initialization header and rebase independently encoded moofs.

    Files are bounded by one segment. Relative media-data offsets remain unchanged
    because box sizes stay unchanged and FFmpeg uses default-base-is-moof.
    """
    data = bytearray(path.read_bytes())
    header = bytearray()
    media = bytearray()
    sequence = previous.get("sequence", 0)
    moofs = 0
    for kind, start, body, end in boxes(data):
        if kind in (b"ftyp", b"moov"):
            if moofs:
                raise MediaError("Unexpected initialization header after media.")
            header.extend(data[start:end])
    tracks = track_info(header)
    # FFmpeg changes bitrate estimates with content. Normalize those advisory
    # fields while keeping every codec configuration byte and track field.
    canonical = bytearray(header)
    for i in range(4, len(canonical)-16):
        if canonical[i:i+4] == b"btrt" and struct.unpack_from(">I", canonical, i-4)[0] == 20:
            canonical[i+4:i+16] = bytes(12)
        if canonical[i:i+4] == b"esds":
            limit = min(len(canonical), i-4+struct.unpack_from(">I", canonical, i-4)[0])
            descriptor = canonical.find(b"\x04\x80\x80\x80", i+8, limit)
            if descriptor >= 0 and descriptor+18 <= limit:
                canonical[descriptor+10:descriptor+18] = bytes(8)
    digest = hashlib.sha256(canonical).hexdigest()
    if previous.get("header") and digest != previous["header"]:
        raise MediaError("Independent fragment codec initialization differs; stop before uploading incompatible bytes.")
    counts = dict(previous.get("ticks", {}))
    offsets = {int(k): v for k, v in counts.items()}
    durations = {k: 0 for k in tracks}
    for kind, start, body, end in boxes(data):
        if kind == b"moof":
            sequence += 1
            moofs += 1
            for child, _, b, e in boxes(data, body, end):
                if child == b"mfhd":
                    struct.pack_into(">I", data, b + 4, sequence)
                elif child == b"traf":
                    track = None
                    default_duration = None
                    for sub, _, q, z in boxes(data, b, e):
                        if sub == b"tfhd":
                            flags = int.from_bytes(data[q+1:q+4], "big")
                            if not flags & 0x020000 or flags & 1:
                                raise MediaError("MP4 fragment is not using relative data offsets.")
                            track = struct.unpack_from(">I", data, q+4)[0]
                            idx = q+8
                            if flags & 2: idx += 4
                            if flags & 8:
                                default_duration = struct.unpack_from(">I", data, idx)[0]
                        elif sub == b"tfdt":
                            if track not in tracks:
                                raise MediaError("Unknown MP4 fragment track.")
                            fmt = ">Q" if data[q] else ">I"
                            base = struct.unpack_from(fmt, data, q+4)[0]
                            if base != durations[track]:
                                raise MediaError("Independent fragment has discontinuous decode timestamps.")
                            struct.pack_into(fmt, data, q+4, base + offsets.get(track, 0))
                        elif sub == b"trun":
                            flags = int.from_bytes(data[q+1:q+4], "big")
                            count = struct.unpack_from(">I", data, q+4)[0]
                            idx = q+8 + (4 if flags & 1 else 0) + (4 if flags & 4 else 0)
                            for _ in range(count):
                                duration = struct.unpack_from(">I", data, idx)[0] if flags & 0x100 else default_duration
                                if not duration:
                                    raise MediaError("MP4 sample duration is unknown.")
                                durations[track] += duration
                                idx += 4 * sum(bool(flags & bit) for bit in (0x100,0x200,0x400,0x800))
            media.extend(data[start:end])
        elif kind == b"mdat":
            media.extend(data[start:end])
        elif kind not in (b"ftyp", b"moov", b"mfra", b"free"):
            raise MediaError(f"Unsupported MP4 fragment box {kind!r}.")
    if not moofs:
        raise MediaError("Independent segment produced no media fragments.")
    for track, (handler, scale) in tracks.items():
        expected = video_frames * scale // FPS if handler == "vide" else audio_packets * 1024 * scale // 16000
        if durations[track] != expected:
            raise MediaError(f"Independent {handler} duration {durations[track]} does not match {expected}.")
    next_state = {"header": digest, "sequence": sequence,
                  "ticks": {str(t): offsets.get(t,0)+d for t,d in durations.items()}}
    return bytes(header if not previous else b"") + bytes(media), next_state


def packet_offsets(path):
    offsets = [0]
    with path.open("rb") as handle:
        while h := handle.read(7):
            if len(h) != 7 or h[0] != 0xff or h[1] & 0xf0 != 0xf0:
                raise MediaError("Aligned audio is not valid ADTS.")
            length = ((h[3]&3)<<11)|(h[4]<<3)|(h[5]>>5)
            if length < 7:
                raise MediaError("Invalid ADTS packet size.")
            handle.seek(length-7, 1)
            offsets.append(handle.tell())
    if offsets[-1] != path.stat().st_size:
        raise MediaError("Aligned audio stream is truncated.")
    return offsets


def source_signatures(route_id, numbers, settings, host):
    names = [camera + ".hevc" for camera in LAYOUTS[settings["layout"]]] + ["rlog.zst"]
    if settings["audio"]:names.append("qcamera.ts")
    paths = [v06.segment_path(route_id, number, name) for number in numbers for name in names]
    result = subprocess.run(ssh(host)+[shlex.join(["stat","-c","%s:%Y",*paths])],
                            capture_output=True,text=True,timeout=120)
    if result.returncode:
        raise MediaError("Waiting for the comma or a required source recording.")
    values=result.stdout.splitlines()
    if len(values)!=len(paths):raise MediaError("Source recording manifest is incomplete.")
    return {str(n):values[i*len(names):(i+1)*len(names)] for i,n in enumerate(numbers)}


def leg_numbers(leg):
    return [number for start, end in leg["ranges"] for number in range(start, end+1)]


def trip_signatures(trip, settings, host):
    return {leg["id"]: source_signatures(leg["id"], leg_numbers(leg), settings, host)
            for leg in trip["legs"]}


def build_trip_audio(data, directory, host):
    # Same sample-aligned AAC construction as v06, using the real route ID
    # of each segment. Encode a single continuous audio track for the trip.
    inputs, filters, names = [], [], []
    for i, (segment, piece) in enumerate(zip(data["segments"], data["audio_plan"])):
        path = directory / f"audio-{i}.aac"
        remote_path = v06.segment_path(segment["route"], segment["segment"], "qcamera.ts")
        remote = shlex.join(["/usr/local/venv/bin/ffmpeg", "-nostdin", "-v", "error", "-xerror",
                             "-i", remote_path, "-map", "0:a:0", "-c:a", "copy", "-f", "adts", "pipe:1"])
        with path.open("wb") as output:
            subprocess.run(ssh(host) + [remote], stdout=output, check=True)
        count = subprocess.check_output(["ffprobe", "-v", "error", "-count_packets", "-select_streams", "a:0",
                                         "-show_entries", "stream=nb_read_packets", "-of", "csv=p=0", str(path)],
                                        text=True).strip()
        if count != str(segment["audio_packets"]):
            raise MediaError("Incomplete recorded AAC transfer.")
        inputs.extend(["-f", "aac", "-i", str(path)])
        audio_filter = f"atrim=start_sample={piece['trim_start']}:end_sample={piece['trim_end']},asetpts=PTS-STARTPTS"
        if piece["silence_before"]:
            audio_filter += f",adelay={piece['silence_before']}S:all=1"
        name = f"[a{i}]"
        filters.append(f"[{i}:a]{audio_filter}{name}")
        names.append(name)
    tail = len(data["frames"]) * v06.SAMPLES_PER_FRAME - data["audio_plan"][-1]["end"]
    chain = f"concat=n={len(names)}:v=0:a=1"
    if tail:
        chain += f",apad=pad_len={tail}"
    filters.append("".join(names) + f"{chain},asettb=1/{v06.RATE},asetpts=N[audio]")
    output = directory / "aligned.m4a"
    subprocess.run(v06.FFMPEG + ["-v", "error"] + inputs + ["-filter_complex", ";".join(filters),
                   "-map", "[audio]", "-c:a", "aac", "-b:a", "48k", str(output)], check=True)
    return output


def prepare_job(trip, settings, host, directory, report, store=None, job_id=None):
    manifest = directory / "media.json"
    existing = store.manifest(job_id) if store else (json.loads(manifest.read_text()) if manifest.exists() else None)
    if existing is not None:
        return existing
    signatures = trip_signatures(trip, settings, host)
    data = {"route":trip["id"], "frames":[], "segments":[], "locations":[], "timezones":[],
            "settings":settings, "timezone":trip["start"]["zone"], "notes":[], "audio_plan":[],
            "source_signatures":signatures}
    previous_audio_end = 0
    for index, leg in enumerate(trip["legs"], 1):
        report("preflight", f"Checking trip leg {index} of {len(trip['legs'])}")
        part = prepare(leg, settings, host, report)
        offset = len(data["frames"])
        data["frames"].extend(part["frames"])
        data["locations"].extend(part["locations"])
        data["timezones"].append([part["frames"][0][0], part["timezone"]])
        data["timezones"].extend(part.get("timezones", []))
        data["notes"].extend(part["notes"])
        for segment in part["segments"]:
            data["segments"].append(dict(segment, route=leg["id"], first_frame=segment["first_frame"]+offset))
        if settings["audio"]:
            shift = offset*v06.SAMPLES_PER_FRAME
            for piece in part["audio_plan"]:
                piece = dict(piece, start=piece["start"]+shift, end=piece["end"]+shift)
                piece["silence_before"] = piece["start"]-previous_audio_end
                previous_audio_end = piece["end"]
                data["audio_plan"].append(piece)
    if len(data["frames"]) / FPS > 43200:
        raise MediaError("This trip exceeds YouTube's 12-hour video limit.")
    if settings["audio"]:
        report("audio", "Preparing continuous audio for all retained trip legs")
        with TemporaryDirectory(prefix="audio-", dir=directory) as temp:
            aligned = build_trip_audio(data, Path(temp), host)
            part = directory / "audio.part"
            subprocess.run(["ffmpeg","-nostdin","-v","error","-xerror","-i",str(aligned),
                            "-map","0:a:0","-c:a","copy","-bsf:a","noise=drop=lt(pts\\,0)",
                            "-f","adts","-y",str(part)],check=True)
            durable_replace(part, directory / "audio.aac")
        data["audio_offsets"] = packet_offsets(directory / "audio.aac")
    if trip_signatures(trip,settings,host) != signatures:
        raise MediaError("Source files changed during trip preparation.")
    if store:
        store.save_manifest(job_id, data)
    else:
        save_json(manifest,data)
    return data


def encode_checkpoint(data, index, host, directory, report, software=False):
    segment = dict(data["segments"][index])
    number=segment["segment"]
    route_id=segment["route"]
    if source_signatures(route_id,[number],data["settings"],host)!={
        str(number):data["source_signatures"][route_id][str(number)]
    }:raise MediaError(f"Source files changed for segment {number}.")
    first = segment["first_frame"]
    end = data["segments"][index+1]["first_frame"] if index+1<len(data["segments"]) else len(data["frames"])
    total = end-first
    # The canonical range can include a gap at the following segment boundary.
    start_id = segment["first_id"]
    segment.update(first_id=start_id,last_id=start_id+total-1,first_frame=0)
    layout = data["settings"]["layout"]
    settings = dict(data["settings"],audio=False)
    subset = dict(data, route=route_id, settings=settings, segments=[segment], frames=data["frames"][first:end],
                  camera_alignment=join_camera_timelines([segment], LAYOUTS[layout], total))
    with TemporaryDirectory(prefix="encode-",dir=directory) as temp:
        temp=Path(temp)
        video = temp/"video.mp4"
        with media_source(subset,temp,host,report,software) as (source,verify),video.open("wb") as out:
            while block:=source.read(1024*1024):
                out.write(block)
                if out.tell()>MAX_FRAGMENT:
                    raise MediaError("Encoded checkpoint exceeds the configured disk buffer limit.")
            verify()
        cmd=["ffmpeg","-nostdin","-v","error","-xerror","-i",str(video)]
        packets=0
        if data["settings"]["audio"]:
            offsets=data["audio_offsets"]
            lo=(first*800+1023)//1024
            hi=(end*800+1023)//1024 if end<len(data["frames"]) else len(offsets)-1
            if hi>len(offsets)-1 or hi<=lo:
                raise MediaError("Continuous AAC packet coverage is incomplete.")
            chunk=temp/"audio.aac"
            with (directory/"audio.aac").open("rb") as handle:
                handle.seek(offsets[lo]);chunk.write_bytes(handle.read(offsets[hi]-offsets[lo]))
            packets=hi-lo
            cmd += ["-f","aac","-i",str(chunk),"-map","0:v:0","-map","1:a:0","-bsf:a","aac_adtstoasc"]
        else:
            cmd += ["-map","0:v:0"]
        combined=directory/"combined.part"
        cmd += ["-c","copy","-movflags","+frag_keyframe+empty_moov+default_base_moof+delay_moov",
                "-frag_duration","2000000","-f","mp4","-y",str(combined)]
        subprocess.run(cmd,check=True)
        if source_signatures(route_id,[number],data["settings"],host)!={
            str(number):data["source_signatures"][route_id][str(number)]
        }:raise MediaError(f"Source files changed while encoding segment {number}.")
        return combined,total,packets
