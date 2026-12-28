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
    duration = info.get("duration")
    if not duration or duration > 7200 or info.get("is_live"):
        return "Choose a finished video up to two hours long."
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
        "format": "bestaudio",
        "noplaylist": True,
        "quiet": True,
        "noprogress": True,
        "socket_timeout": 20,
        "retries": 2,
        "max_filesize": 128 * 1024**2,
        "match_filter": match_filter,
        "js_runtimes": {"node": {"path": str(Path(binaries) / "node")}},
        "ffmpeg_location": binaries,
        "outtmpl": str(Path(folder) / "episode.%(ext)s"),
        "postprocessors": [{"key": "FFmpegExtractAudio", "preferredcodec": "mp3", "preferredquality": "96"}],
    }) as downloader:
        try:
            info = downloader.extract_info(url, download=True)
        except DownloadError:
            print(json.dumps({"error": rejection or "YouTube download or MP3 conversion failed."}))
            return 1
    if not info or not (Path(folder) / "episode.mp3").is_file():
        print(json.dumps({"error": rejection or "No audio file was produced. Check the source or its download size."}))
        return 1
    print(json.dumps({"title": info["title"], "duration": info["duration"]}))


if __name__ == "__main__":
    sys.exit(main())
