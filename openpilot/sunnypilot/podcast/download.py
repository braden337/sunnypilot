"""Convert one authorized spoken-word video to MP3."""
import json
from pathlib import Path
import sys
from time import monotonic

from yt_dlp import YoutubeDL
from yt_dlp.utils import DownloadError


def spoken_word(info, *, incomplete=False):
    if incomplete:
        return None
    if info.get("track") or "music" in {c.casefold() for c in (info.get("categories") or [])}:
        return "Choose a spoken-word video without music."
    if info.get("is_live") or info.get("live_status") == "is_upcoming":
        return "Choose a finished video."
    return None


def main():
    url, folder, binaries = sys.argv[1:]
    rejection = None
    progress_path = Path(folder) / "progress.json"
    phase, began, last = "", 0, 0

    def update(name, info=None, **values):
        nonlocal phase, began, last
        now = monotonic()
        if name == phase and now - last < 0.5:
            return
        if name != phase:
            phase, began = name, now
        last = now
        payload = {"phase": phase, "began": began, **values}
        if info and info.get("title"):
            payload["title"] = info["title"][:200]
        temp = progress_path.with_suffix(".tmp")
        temp.write_text(json.dumps(payload))
        temp.replace(progress_path)

    def download_progress(status):
        info = status.get("info_dict")
        if status.get("status") == "downloading":
            update("download", info, bytes=status.get("downloaded_bytes") or 0,
                   total=status.get("total_bytes") or status.get("total_bytes_estimate"))
        elif status.get("status") == "finished":
            update("convert", info)

    def conversion_progress(status):
        if status.get("status") == "started":
            update("convert", status.get("info_dict"))

    update("metadata")

    def match_filter(info, *, incomplete=False):
        nonlocal rejection
        reason = spoken_word(info, incomplete=incomplete)
        if reason:
            rejection = reason
        return reason

    with YoutubeDL({
        "format": "worstaudio[abr>=32]/worstaudio",
        "noplaylist": True,
        "quiet": True,
        "noprogress": True,
        "socket_timeout": 20,
        "retries": 2,
        "match_filter": match_filter,
        "progress_hooks": [download_progress],
        "postprocessor_hooks": [conversion_progress],
        "js_runtimes": {"node": {"path": str(Path(binaries) / "node")}},
        "ffmpeg_location": binaries,
        "outtmpl": str(Path(folder) / "episode.%(ext)s"),
        "postprocessor_args": {"extractaudio+ffmpeg_o": ["-ac", "1", "-ar", "24000"]},
        "postprocessors": [{"key": "FFmpegExtractAudio", "preferredcodec": "mp3", "preferredquality": "48"}],
    }) as downloader:
        try:
            info = downloader.extract_info(url, download=True)
        except DownloadError:
            print(json.dumps({"error": rejection or "YouTube download or MP3 conversion failed."}))
            return 1
    if not info or not (Path(folder) / "episode.mp3").is_file():
        print(json.dumps({"error": rejection or "No audio file was produced. Check the source's availability."}))
        return 1
    print(json.dumps({"title": info["title"], "duration": info.get("duration")}))


if __name__ == "__main__":
    sys.exit(main())
