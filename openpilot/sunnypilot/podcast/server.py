"""Local web interface and RSS feed for offroad spoken-word episodes."""
from contextlib import closing, contextmanager, suppress
from datetime import datetime, timezone
from email.utils import format_datetime
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from ipaddress import IPv4Address, IPv4Network
import json
import os
from pathlib import Path
import re
import shutil
import signal
import sqlite3
import subprocess
import sys
from threading import Event, Thread
from time import monotonic
from urllib.parse import parse_qs, urlsplit
from xml.etree.ElementTree import Element, SubElement, tostring

ROOT = Path("/data/comma-podcast")
PORT = 8791
APP = Path(__file__).resolve().parent
ID = r"[A-Za-z0-9_-]{11}"
NETWORKS = tuple(map(IPv4Network, ("127.0.0.0/8", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")))
MAX_LIBRARY = 2 * 1024**3
FREE_RESERVE = 768 * 1024**2


def youtube_id(url):
    parsed = urlsplit(url.strip())
    if parsed.scheme != "https":
        raise ValueError("Enter an HTTPS YouTube video URL.")
    if parsed.netloc == "youtu.be":
        video = parsed.path.strip("/")
    elif parsed.netloc in {"youtube.com", "www.youtube.com", "m.youtube.com"}:
        video = (parse_qs(parsed.query).get("v", [""])[0] if parsed.path == "/watch"
                 else parsed.path.removeprefix("/shorts/") if parsed.path.startswith("/shorts/") else "")
    else:
        video = ""
    if not re.fullmatch(ID, video):
        raise ValueError("Enter a single YouTube video link.")
    return video


def convert(command, env, root):
    with subprocess.Popen(command, env=env, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          start_new_session=True) as process:
        try:
            while True:
                if shutil.disk_usage(root).free < FREE_RESERVE:
                    raise ValueError("Conversion stopped because the device is low on disk space.")
                try:
                    output, _ = process.communicate(timeout=1)
                    return process.returncode, output
                except subprocess.TimeoutExpired:
                    continue
        finally:
            if process.poll() is None:
                with suppress(ProcessLookupError):
                    os.killpg(process.pid, signal.SIGKILL)
                process.wait()


class Podcast:
    def __init__(self, root):
        self.root = root
        self.wake = Event()
        self.media = root / "episodes"
        self.media.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.work = root / "work"
        self.work.mkdir(mode=0o700, exist_ok=True)
        self.runtime = root / "runtime"
        self.db = root / "podcast.sqlite3"
        with self.connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS episodes (
                       id TEXT PRIMARY KEY, title TEXT NOT NULL, state TEXT NOT NULL, added TEXT NOT NULL,
                       duration INTEGER, size INTEGER, error TEXT)""")
            db.execute("CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
            db.execute("UPDATE episodes SET state='queued' WHERE state='working'")

    @contextmanager
    def connect(self):
        with closing(sqlite3.connect(self.db, timeout=3)) as db:
            db.row_factory = sqlite3.Row
            with db:
                yield db

    def feed_title(self):
        with self.connect() as db:
            row = db.execute("SELECT value FROM settings WHERE key='feed_title'").fetchone()
        return row["value"] if row else "Bench Podcast"

    def save_title(self, title):
        title = title.strip()
        if not title or len(title) > 80 or any(ord(c) < 32 for c in title):
            raise ValueError("Enter a feed title between 1 and 80 characters.")
        with self.connect() as db:
            db.execute("INSERT OR REPLACE INTO settings VALUES ('feed_title', ?)", (title,))

    def enqueue(self, video):
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            count = db.execute("SELECT count(*) FROM episodes WHERE state IN ('queued','working')").fetchone()[0]
            if count >= 32:
                raise ValueError("The episode queue is full.")
            db.execute("""INSERT INTO episodes (id,title,state,added) VALUES (?,?,'queued',?)
                          ON CONFLICT(id) DO UPDATE SET state='queued',error=NULL WHERE state='failed'""",
                       (video, video, datetime.now(timezone.utc).isoformat()))
        self.wake.set()

    def remove(self, video=None):
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if video is None:
                rows = db.execute("SELECT id,state FROM episodes").fetchall()
            else:
                rows = db.execute("SELECT id,state FROM episodes WHERE id=?", (video,)).fetchall()
            if any(row["state"] == "working" for row in rows):
                raise ValueError("Wait for the active episode to finish before deleting it.")
            for row in rows:
                (self.media / (row["id"] + ".mp3")).unlink(missing_ok=True)
                shutil.rmtree(self.work / row["id"], ignore_errors=True)
            db.executemany("DELETE FROM episodes WHERE id=?", ((row["id"],) for row in rows))

    def progress(self, video):
        try:
            return json.loads((self.work / video / "progress.json").read_text())
        except (OSError, ValueError):
            return {}

    def episodes(self):
        with self.connect() as db:
            return db.execute("SELECT * FROM episodes ORDER BY added DESC LIMIT 100").fetchall()

    def worker(self):
        while True:
            self.wake.clear()
            with self.connect() as db:
                db.execute("BEGIN IMMEDIATE")
                job = db.execute("SELECT id FROM episodes WHERE state='queued' ORDER BY added LIMIT 1").fetchone()
                if job:
                    db.execute("UPDATE episodes SET state='working' WHERE id=?", (job["id"],))
            if not job:
                self.wake.wait(5)
                continue
            video = job["id"]
            try:
                self.process(video)
            except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
                message = str(error) if isinstance(error, ValueError) else "Setup or conversion failed. Submit the URL again to retry."
                with self.connect() as db:
                    db.execute("UPDATE episodes SET state='failed',error=? WHERE id=?", (message, video))

    def process(self, video):
        size_used = sum(item.stat().st_size for item in self.media.glob("*.mp3"))
        if size_used >= MAX_LIBRARY or shutil.disk_usage(self.root).free < FREE_RESERVE:
            raise ValueError("Podcast storage limit reached.")
        folder = self.work / video
        shutil.rmtree(folder, ignore_errors=True)
        folder.mkdir(mode=0o700)
        try:
            subprocess.run(["bash", str(APP / "prepare.bash"), str(self.runtime)], check=True, timeout=240)
            env = dict(os.environ, PYTHONPATH=str(self.runtime / "yt-dlp-2026.12.12"))
            returncode, output = convert(
                [sys.executable, "-B", str(APP / "download.py"), f"https://www.youtube.com/watch?v={video}", str(folder),
                 str(self.runtime / "bin")],
                env, self.root,
            )
            try:
                info = json.loads(output)
            except ValueError:
                raise ValueError("The converter exited without a result.") from None
            if returncode:
                raise ValueError(info.get("error") or "The converter failed.")
            media = folder / "episode.mp3"
            size = media.stat().st_size
            if not size or size_used + size > MAX_LIBRARY or shutil.disk_usage(self.root).free < FREE_RESERVE:
                raise ValueError("Podcast storage limit reached.")
            media.replace(self.media / (video + ".mp3"))
            with self.connect() as db:
                db.execute("UPDATE episodes SET title=?,duration=?,size=?,state='ready' WHERE id=?",
                           (info["title"][:200], info.get("duration"), size, video))
        finally:
            shutil.rmtree(folder, ignore_errors=True)


def rss(app, origin):
    feed = Element("rss", version="2.0")
    channel = SubElement(feed, "channel")
    SubElement(channel, "title").text = app.feed_title()
    SubElement(channel, "link").text = origin
    SubElement(channel, "description").text = "Spoken-word episodes saved on the comma 3X."
    for episode in app.episodes():
        if episode["state"] != "ready":
            continue
        item = SubElement(channel, "item")
        SubElement(item, "title").text = episode["title"]
        SubElement(item, "guid", isPermaLink="false").text = "youtube:" + episode["id"]
        SubElement(item, "pubDate").text = format_datetime(datetime.fromisoformat(episode["added"]))
        SubElement(item, "enclosure", url=f"{origin}/episodes/{episode['id']}.mp3",
                   length=str(episode["size"]), type="audio/mpeg")
    return tostring(feed, encoding="utf-8", xml_declaration=True)


def episode_rows(app):
    rows = []
    for episode in app.episodes():
        video, state = episode["id"], episode["state"]
        progress = app.progress(video) if state == "working" else {}
        title = escape(progress.get("title") or episode["title"])
        status = {"working": "Preparing tools", "queued": "Queued", "ready": "Ready", "failed": "Failed"}[state]
        phase = progress.get("phase")
        status = {"metadata": "Fetching video info", "download": "Downloading audio",
                  "convert": "Converting to MP3"}.get(phase, status)
        if progress.get("began") is not None:
            elapsed = max(0, int(monotonic() - progress["began"]))
            status += f" · {elapsed // 60}:{elapsed % 60:02d}"
        bar = ""
        if phase == "download":
            downloaded = progress.get("bytes", 0)
            total = progress.get("total")
            status += f" · {downloaded / 1048576:.1f} MiB"
            if total:
                status += f" / {total / 1048576:.1f} MiB"
                bar = f'<progress max="{total}" value="{min(downloaded, total)}" aria-label="Audio download progress"></progress>'
        link = f'<a href="/episodes/{video}.mp3">Play MP3</a>' if state == "ready" else ""
        delete = "" if state == "working" else f"""
        <form class="episode-action" action="/remove" method="post" data-confirm="Remove this episode and delete its MP3 from the 3X?">
          <input type="hidden" name="id" value="{video}">
          <button class="secondary">Remove</button>
        </form>"""
        rows.append(f'<li><strong>{title}</strong><small>{escape(status)} {escape(episode["error"] or "")}</small>'
                    f'{bar}<div class="actions">{link}{delete}</div></li>')
    return "".join(rows) or "<li>No episodes yet.</li>"


def page(app, error=""):
    content = (APP / "index.html").read_text()
    return content.replace("<!--feed_title-->", escape(app.feed_title(), quote=True)).replace(
        "<!--error-->", f'<p role="alert">{escape(error)}</p>' if error else "").replace(
        "<!--episodes-->", episode_rows(app)).encode()


def handler_for(app, port):
    class Handler(BaseHTTPRequestHandler):
        def allowed(self):
            address = self.connection.getsockname()[0]
            if (self.headers.get("Host") == f"{address}:{port}"
                    and any(IPv4Address(self.client_address[0]) in net and IPv4Address(address) in net for net in NETWORKS)):
                return True
            self.send_error(403)
            return False

        def reply(self, status, content, mime):
            self.send_response(status)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(content)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", "default-src 'none'; script-src 'self'; connect-src 'self'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(content)

        def do_HEAD(self):
            self.do_GET()

        def do_GET(self):
            if not self.allowed():
                return
            path = urlsplit(self.path).path
            if path == "/":
                self.reply(200, page(app), "text/html; charset=utf-8")
            elif path == "/queue":
                self.reply(200, episode_rows(app).encode(), "text/html; charset=utf-8")
            elif path == "/podcast.js":
                self.reply(200, (APP / "podcast.js").read_bytes(), "text/javascript; charset=utf-8")
            elif path == "/feed.xml":
                self.reply(200, rss(app, "http://" + self.headers["Host"]), "application/rss+xml; charset=utf-8")
            elif match := re.fullmatch(f"/episodes/({ID})[.]mp3", path):
                self.serve_episode(match[1])
            else:
                self.send_error(404)

        def serve_episode(self, video):
            with app.connect() as db:
                episode = db.execute("SELECT size FROM episodes WHERE id=? AND state='ready'", (video,)).fetchone()
            file = app.media / (video + ".mp3")
            if not episode:
                self.send_error(404)
                return
            size = episode["size"]
            start, end = 0, size - 1
            requested = self.headers.get("Range")
            if requested:
                match = re.fullmatch(r"bytes=([0-9]{0,12})-([0-9]{0,12})", requested)
                if match and match[1]:
                    start = int(match[1])
                    if match[2]:
                        end = min(end, int(match[2]))
                elif match and match[2]:
                    start = max(0, size - int(match[2]))
                if not match or not (match[1] or match[2]) or not 0 <= start <= end:
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{size}")
                    self.end_headers()
                    return
            try:
                audio = file.open("rb")
            except FileNotFoundError:
                self.send_error(404)
                return
            with audio:
                self.send_episode(audio, size, start, end, requested)

        def send_episode(self, audio, size, start, end, requested):
            self.send_response(206 if requested else 200)
            self.send_header("Content-Type", "audio/mpeg")
            self.send_header("Accept-Ranges", "bytes")
            remaining = end - start + 1
            self.send_header("Content-Length", str(remaining))
            if requested:
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            self.end_headers()
            if self.command == "HEAD":
                return
            audio.seek(start)
            while remaining and (block := audio.read(min(remaining, 64 * 1024))):
                self.wfile.write(block)
                remaining -= len(block)

        def do_POST(self):
            if not self.allowed():
                return
            if self.path not in {"/episodes", "/settings", "/remove", "/reset"}:
                self.send_error(404)
                return
            if self.headers.get("Origin") != "http://" + self.headers["Host"]:
                self.send_error(403)
                return
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= 4096 or self.headers.get_content_type() != "application/x-www-form-urlencoded":
                    raise ValueError("Invalid submission.")
                data = parse_qs(self.rfile.read(size).decode(), max_num_fields=4)
                if self.path == "/settings":
                    app.save_title(data.get("title", [""])[0])
                elif self.path == "/episodes":
                    app.enqueue(youtube_id(data.get("url", [""])[0]))
                elif data.get("confirmed") != ["yes"]:
                    raise ValueError("Confirm removal before continuing.")
                elif self.path == "/reset":
                    app.remove()
                else:
                    video = data.get("id", [""])[0]
                    if not re.fullmatch(ID, video):
                        raise ValueError("Invalid episode.")
                    app.remove(video)
            except ValueError as error:
                self.reply(400, page(app, str(error)), "text/html; charset=utf-8")
                return
            self.send_response(303)
            self.send_header("Location", "/")
            self.end_headers()

        def setup(self):
            self.request.settimeout(10)
            super().setup()

        def handle(self):
            try:
                super().handle()
            except (ConnectionResetError, BrokenPipeError):
                pass

    return Handler


def permitted():
    try:
        age = monotonic() - float((ROOT / "permit").read_text())
        return 0 <= age < 4
    except (OSError, ValueError):
        return False


def main():
    os.umask(0o077)
    if not permitted():
        return
    app = Podcast(ROOT)
    with ThreadingHTTPServer(("0.0.0.0", PORT), handler_for(app, PORT)) as server:
        Thread(target=app.worker, daemon=True).start()
        server.timeout = 0.5
        while permitted():
            server.handle_request()


if __name__ == "__main__":
    main()
