"""Local archive browser. The v09 server has no encoding or upload endpoints."""

import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import re
import string
import threading
from urllib.parse import urlsplit
import webbrowser

from catalog import Catalog, HERE, PROJECT, read_json, ssh_host, write_json

DEFAULTS = {
    "layout": "front",
    "speed": True, "clock": True, "street": True, "logo": True, "audio": True,
    "title_template": "Sunnypilot Drive {date} from {start} to {end}",
    "auto_archive": False,
}
TOKENS = {"date", "start", "end", "route"}


def validate_settings(values):
    if not isinstance(values, dict) or set(values) - {"grid_order"} != set(DEFAULTS):
        raise ValueError("Invalid settings fields")
    if values["layout"] not in ("front", "wide", "grid"):
        raise ValueError("Choose a supported video layout")
    for key, default in DEFAULTS.items():
        if isinstance(default, bool) and type(values[key]) is not bool:
            raise ValueError(f"Invalid setting: {key}")
    template = values["title_template"]
    if not isinstance(template, str) or not template.strip() or len(template) > 200:
        raise ValueError("Enter a title template of 1–200 characters")
    if re.search(r"[\x00-\x1f\x7f]", template):
        raise ValueError("Title cannot contain control characters")
    try:
        fields = list(string.Formatter().parse(template))
    except ValueError as exc:
        raise ValueError("Use balanced title placeholders") from exc
    if any(field is not None and (field not in TOKENS or spec or conversion)
           for _, field, spec, conversion in fields):
        raise ValueError("Use only {date}, {start}, {end} and {route} placeholders")
    return values


class Archive:
    def __init__(self, host, state_dir, interval):
        self.catalog = Catalog(host, state_dir)
        self.settings_path = state_dir / "settings.json"
        self.settings = validate_settings(read_json(self.settings_path, DEFAULTS.copy()))
        self.interval = interval
        self.lock = threading.Lock()
        self.refresh_requested = threading.Event()
        self.status = "connecting"
        self.error = None
        self.refreshing = False
        self.routes = self.catalog.rows()
        self.updated = self.catalog.updated

    def snapshot(self):
        with self.lock:
            return {
                "routes": self.routes, "settings": self.settings, "status": self.status,
                "error": self.error, "refreshing": self.refreshing,
                "updated": self.updated, "upload_available": False,
            }

    def save(self, values):
        validated = validate_settings(values)
        with self.lock:
            if "grid_order" in self.settings and "grid_order" not in validated:
                validated = dict(validated, grid_order=self.settings["grid_order"])
            write_json(self.settings_path, validated)
            self.settings = validated
        return validated

    def refresh(self):
        with self.lock:
            self.refreshing = True
        try:
            count = self.catalog.scan()
            with self.lock:
                self.routes = self.catalog.rows()
                self.updated = self.catalog.updated
                self.status, self.error = "connected", None
            return count
        except (OSError, ValueError, KeyError, TimeoutError) as exc:
            with self.lock:
                self.status, self.error = "unavailable", str(exc)
            return None
        except Exception as exc:
            with self.lock:
                self.status, self.error = "unavailable", type(exc).__name__
            return None
        finally:
            with self.lock:
                self.refreshing = False

    def worker(self):
        while True:
            self.refresh_requested.clear()
            self.refresh()
            self.refresh_requested.wait(self.interval)


def handler_for(app, port, bind="127.0.0.1"):
    loopback_hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
    if port == 80:
        loopback_hosts.update({"127.0.0.1", "localhost"})

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            pass

        def reply(self, status, content, content_type="application/json; charset=utf-8"):
            if not isinstance(content, bytes):
                content = json.dumps(content, ensure_ascii=False).encode()
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(content)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
            self.end_headers()
            self.wfile.write(content)

        def same_origin(self):
            host = self.headers.get("Host", "")
            if port == 80:
                host = host.removesuffix(":80")
            return self.headers.get("Origin") == "http://" + host

        def authorize(self):
            address = self.connection.getsockname()[0]
            allowed_hosts = set(loopback_hosts) if address == "127.0.0.1" else set()
            if bind != "127.0.0.1":
                # Match the actual destination address of the accepted socket.
                # This allows LAN and VPN IPs without accepting arbitrary Host headers.
                allowed_hosts.add(f"{address}:{port}")
                if port == 80:
                    allowed_hosts.add(address)
            if self.headers.get("Host") not in allowed_hosts:
                self.reply(403, {"error": "Open the archive using the Mac's IP address and port"})
                return False
            origin = self.headers.get("Origin")
            if origin and not self.same_origin():
                self.reply(403, {"error": "Request origin rejected"})
                return False
            return True

        def do_GET(self):
            if not self.authorize():
                return
            path = urlsplit(self.path).path
            if path == "/api/archive":
                self.reply(200, app.snapshot())
                return
            assets = {"/": ("index.html", "text/html"),
                      "/style.css": ("style.css", "text/css"),
                      "/app.js": ("app.js", "text/javascript")}
            if path in assets:
                filename, mime = assets[path]
                self.reply(200, (HERE / filename).read_bytes(), mime + "; charset=utf-8")
            elif path == "/comma-mark.png":
                self.reply(200, (PROJECT / "telemetry" / "v05" / "comma-mark-white.png").read_bytes(), "image/png")
            else:
                self.reply(404, {"error": "Not found"})

        def do_POST(self):
            if not self.authorize():
                return
            if not self.same_origin():
                self.reply(403, {"error": "Use the local webpage to change settings"})
                return
            try:
                if self.headers.get_content_type() != "application/json":
                    raise ValueError("Request must be JSON")
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= 8192:
                    raise ValueError("Invalid request length")
                data = json.loads(self.rfile.read(length))
                if self.path == "/api/settings":
                    self.reply(200, {"settings": app.save(data)})
                elif self.path == "/api/refresh":
                    app.refresh_requested.set()
                    self.reply(202, {"refresh_requested": True})
                else:
                    self.reply(404, {"error": "Not found"})
            except (ValueError, TypeError) as exc:
                self.reply(400, {"error": str(exc)})
            except OSError:
                self.reply(500, {"error": "Could not save settings"})

    return Handler


def main():
    parser = argparse.ArgumentParser(description="Browse drives on a comma 3X")
    parser.add_argument("--host", help="SSH user@host (defaults to comma.fish)")
    parser.add_argument("--port", type=int, default=8787)
    parser.add_argument("--interval", type=int, default=60, help="Refresh interval in seconds")
    parser.add_argument("--no-open", action="store_true", help="Skip opening the browser")
    parser.add_argument("--scan", action="store_true", help="Discover routes once and print a summary")
    parser.add_argument("--state-dir", type=Path, default=PROJECT / ".comma-archive")
    args = parser.parse_args()
    if not 1 <= args.port <= 65535 or args.interval < 5:
        parser.error("Use a valid port and a refresh interval of at least five seconds")
    host = args.host or ssh_host()
    if not re.fullmatch(r"[\w.-]+@[\w.:-]+", host):
        parser.error("--host must be an SSH user@host")
    app = Archive(host, args.state_dir, args.interval)
    if args.scan:
        count = app.refresh()
        snapshot = app.snapshot()
        if count is None:
            parser.exit(1, f"Discovery failed: {snapshot['error']}\n")
        routes = snapshot["routes"]
        print(f"{len(routes)} drives, {sum(r['segment_count'] for r in routes)} segments, {count} updated")
        for route in routes:
            print(route["id"], route["state"], route["duration_seconds"], route["segment_count"])
        return

    url = f"http://127.0.0.1:{args.port}/"
    with ThreadingHTTPServer(("127.0.0.1", args.port), handler_for(app, args.port)) as server:
        threading.Thread(target=app.worker, daemon=True).start()
        print(f"Drive archive: {url}\nPress Ctrl+C to stop.", flush=True)
        if not args.no_open:
            webbrowser.open(url)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
