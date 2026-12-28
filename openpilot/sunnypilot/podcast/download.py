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
    if not duration or duration > 3600 or info.get("is_live"):
        return "Choose a finished video up to one hour long."
    return None


def main():
    url, folder, binaries = sys.argv[1:]
    with YoutubeDL({
        "format": "bestaudio",
        "noplaylist": True,
        "quiet": True,
        "noprogress": True,
        "socket_timeout": 20,
        "retries": 2,
        "max_filesize": 128 * 1024**2,
        "match_filter": spoken_word,
        "js_runtimes": {"node": {"path": str(Path(binaries) / "node")}},
        "ffmpeg_location": binaries,
        "outtmpl": str(Path(folder) / "episode.%(ext)s"),
        "postprocessors": [{"key": "FFmpegExtractAudio", "preferredcodec": "mp3", "preferredquality": "96"}],
    }) as downloader:
        try:
            info = downloader.extract_info(url, download=True)
        except DownloadError:
            sys.exit("The source could not be downloaded or converted.")
    if not info or not (Path(folder) / "episode.mp3").is_file():
        sys.exit("Video unavailable or rejected by the spoken-word, duration, or size checks.")
    print(json.dumps({"title": info["title"], "duration": info["duration"]}))


if __name__ == "__main__":
    main()
