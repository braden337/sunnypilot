"""Explicit local-only cleanup of upload records from the stopped v11 server."""
from datetime import datetime, timezone
import fcntl
from pathlib import Path
import re
import shutil

from catalog import read_json
from fragments import save_json


def list_v11(state_dir):
    for name in ("uploads.json", "uploads-v11.json"):
        for job in read_json(Path(state_dir)/name, []):
            print(job["id"], job["route"], job["state"], job["title"],
                  job.get("video_id") or "(no confirmed video ID)")


def forget_v11(state_dir, selector):
    root = Path(state_dir)
    with (root/"v11.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("Stop the v11 server before forgetting its upload records.") from None
        files = {root/name: read_json(root/name, []) for name in ("uploads.json", "uploads-v11.json")}
        matching = [j for jobs in files.values() for j in jobs
                    if selector == j.get("id") or selector == j.get("route")]
        if not matching:
            raise ValueError("No matching v11 upload record. Run --list-v11-uploads first.")
        identifiers = {j["id"] for j in matching}
        if any(not re.fullmatch(r"[0-9a-f]{32}", identifier) for identifier in identifiers):
            raise ValueError("Invalid saved upload identifier.")
        # Save a small history backup, never the buffered media or session URL.
        backup = root/("forgotten-v11-"+datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")+".json")
        save_json(backup, matching)
        for path, jobs in files.items():
            save_json(path, [job for job in jobs if job["id"] not in identifiers])
        for identifier in identifiers:
            path = root/"v11-checkpoints"/identifier
            if path.exists():
                shutil.rmtree(path)
        # The next launch should not start another upload before review.
        settings_path = root/"settings-v11.json"
        settings = read_json(settings_path, None)
        if settings is not None:
            save_json(settings_path, dict(settings, auto_archive=False))
        return matching, backup
