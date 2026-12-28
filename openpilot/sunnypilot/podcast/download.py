"""Convert one authorized spoken-word video to MP3."""
import json
from pathlib import Path
import sys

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
