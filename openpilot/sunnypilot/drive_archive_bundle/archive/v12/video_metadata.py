"""Build upload metadata from the selected recording and verified vehicle logs."""
from datetime import date
from bisect import bisect_left
import re
import string

TITLE_DEFAULT = "{start} to {end}"
DESCRIPTION_DEFAULT = """Recorded: {date} {time}
Stops: {stops}
Start: {start}
Destination: {end}
Duration: {duration}
Distance (estimated): {distance}
Average speed (estimated): {average_speed}
Maximum speed: {max_speed}

Software: sunnypilot {version} {branch} ({commit}, {commit_date})
Driving model: {model}"""
LEGACY_DESCRIPTION_DEFAULT = DESCRIPTION_DEFAULT.replace(" {branch} ({commit}, {commit_date})", "")
TOKENS = {"date", "time", "start", "end", "route", "duration", "distance",
          "average_speed", "max_speed", "version", "branch", "commit", "commit_date", "model", "stops", "legs"}


def validate_description(template):
    if not isinstance(template, str) or len(template) > 4000 or re.search(r"[\x00-\x08\x0b-\x1f\x7f<>]", template):
        raise ValueError("Description template must be at most 4,000 characters without angle brackets.")
    try:
        fields = list(string.Formatter().parse(template))
    except ValueError as exc:
        raise ValueError("Use balanced description placeholders.") from exc
    if any(field is not None and (field not in TOKENS or spec or conversion)
           for _, field, spec, conversion in fields):
        raise ValueError("Use only the listed description placeholders.")
    return template


def statistics(segments, duration):
    covered = sum(segment.get("trip", {}).get("covered_seconds", 0) for segment in segments)
    distance = sum(segment.get("trip", {}).get("distance_m", 0) for segment in segments)
    speeds = [s["trip"]["max_mps"] for s in segments if s.get("trip", {}).get("max_mps") is not None]
    def recorded_values(name):
        return ", ".join(dict.fromkeys(v for segment in segments
                         for v in segment.get("trip", {}).get(name, []) if v)) or "Unavailable"
    enough = duration > 0 and covered >= duration * .95
    return {"distance": f"{distance/1000:.1f} km" if enough else "Unavailable",
            "average_speed": f"{distance/duration*3.6:.1f} km/h" if enough else "Unavailable",
            "max_speed": f"{max(speeds)*3.6:.1f} km/h" if enough and speeds else "Unavailable",
            "version": recorded_values("versions"), "branch": recorded_values("branches"),
            "commit": recorded_values("commits"), "commit_date": recorded_values("commit_dates"),
            "model": recorded_values("models")}


def youtube_recording_date(route):
    """YouTube stores a UTC calendar date; submit the route's local day."""
    local_date = date.fromisoformat(route["start"]["date"])
    return local_date.isoformat() + "T00:00:00Z"


def chapter_lines(route, data):
    """Use output frame positions, never elapsed wall-clock time, for chapters."""
    frames = data["frames"]
    if not frames:
        return []
    markers = []
    if route.get("cruise"):
        entries = route.get("cruise_area_entries", [])
        timestamps = [frame[0] for frame in frames]
        for index, entry in enumerate(entries):
            frame = 0 if index == 0 else bisect_left(timestamps, entry["timestamp"] * 1_000_000)
            if frame < len(frames):
                markers.append((frame // 20, entry["name"]))
    else:
        starts = {}
        for segment in data["segments"]:
            if "route" in segment:
                starts.setdefault(segment["route"], segment["first_frame"])
        for index, leg in enumerate(route.get("legs", [])):
            names = route.get("chapter_destinations", [])
            name = names[index] if index < len(names) else (leg.get("end_location") or {}).get("name", "Unknown area")
            if leg["id"] in starts:
                markers.append((starts[leg["id"]] // 20, name))
    # Merge unusually short intervals instead of inventing timestamps.
    valid = []
    duration = len(frames) / 20
    for seconds, name in markers:
        if valid and (seconds - valid[-1][0] < 10 or duration - seconds < 10):
            valid[-1] = (valid[-1][0], valid[-1][1] + " + " + name)
        else:
            valid.append((seconds, name))
    lines = []
    for seconds, name in valid:
        hours, minute = divmod(seconds, 3600)
        minutes, secs = divmod(minute, 60)
        stamp = f"{hours:02}:{minutes:02}:{secs:02}" if hours else f"{minutes:02}:{secs:02}"
        lines.append(f"{stamp} {name}")
    return lines


def upload_metadata(route, template, data):
    start = route["start"]
    recording_date = youtube_recording_date(route)
    duration = round(len(data["frames"]) / 20)
    hours, remainder = divmod(duration, 3600)
    minutes, seconds = divmod(remainder, 60)
    values = {"date": start["date"], "time": start["time"] + " " + start["zone"],
              "start": (route.get("start_location") or {}).get("name", "Unknown"),
              "end": (route.get("end_location") or {}).get("name", "Unknown"),
              "route": route["number"], "stops": " + ".join(route.get("stops", [])) or route.get("display_title", route.get("title", "Cruise")),
              "legs": str(route.get("leg_count", 1)), "duration": f"{hours} hr {minutes} min {seconds} sec" if hours else f"{minutes} min {seconds} sec",
              **statistics(data["segments"], len(data["frames"]) / 20)}
    description = validate_description(template).format(**values)
    chapters = chapter_lines(route, data)
    if chapters:
        description = (description.rstrip() + "\n\n" + "\n".join(chapters)).lstrip()
    description = description.replace("<", "").replace(">", "")
    if any(label for _, label in data.get("locations", [])):
        attribution = "Map data: © OpenStreetMap contributors (https://www.openstreetmap.org/copyright) · OpenFreeMap © OpenMapTiles"
        if attribution not in description:
            description = (description.rstrip() + "\n\n" + attribution).lstrip()
    if len(description.encode("utf-8")) > 5000:
        raise ValueError("Generated YouTube description exceeds 5,000 UTF-8 bytes.")
    return {"description": description, "recording_date": recording_date}
