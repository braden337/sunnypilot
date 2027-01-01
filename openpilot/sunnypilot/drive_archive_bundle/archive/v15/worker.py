"""Local Archive operations for the SvelteKit server, framed as JSON lines."""
from concurrent.futures import ThreadPoolExecutor
import fcntl
import json
import os
import sys
from threading import Lock, Thread

from server import Archive, ROOT, backend, configure, native_upload_summary
from trip_map import map_for_trip
from youtube_auth import AuthError


def operations(app):
    map_lock = Lock()

    def trip_map(identifier):
        trip = next((trip for trip in app.snapshot()["routes"] if trip["id"] == identifier), None)
        if trip is None:
            return 404, {"error": "Trip is no longer in the catalog"}
        if not map_lock.acquire(blocking=False):
            return 202, {"pending": True}
        try:
            return 200, map_for_trip(app, trip, app.gps_cache)
        finally:
            map_lock.release()

    def disconnect(_):
        if app.uploads.active():
            raise ValueError("Wait for the current upload to finish before changing accounts.")
        app.auth.disconnect()
        return 200, {"youtube": app.auth.snapshot()}

    def refresh(_):
        app.refresh_requested.set()
        return 202, {"refresh_requested": True}

    def dashboard(_):
        snapshot = app.snapshot()
        return 200, dict(native_upload_summary(snapshot), trips=app.recent_trips(snapshot))

    return {
        "archive": lambda _: (200, app.snapshot()),
        "refresh": refresh,
        "settings": lambda data: (200, {"settings": app.save(data)}),
        "places": lambda data: (200, {"places": app.save_place(data)}),
        "upload": lambda data: (202, {"job": app.uploads.start(data)}),
        "upload/action": lambda data: (200, {"job": app.uploads.action(data)}),
        "youtube/disconnect": disconnect,
        "native/dashboard": dashboard,
        "native/upload-progress": lambda _: (200, native_upload_summary(backend.Archive.snapshot(app))),
        "trip-map": trip_map,
    }


def serve(app, output):
    dispatch = operations(app)
    output_lock = Lock()

    def respond(request):
        try:
            status, body = dispatch[request["operation"]](request.get("data"))
        except (AuthError, ValueError, TypeError) as error:
            status, body = 400, {"error": str(error)}
        except Exception as error:
            print(f"Archive operation failed: {type(error).__name__}", file=sys.stderr)
            status, body = 500, {"error": "Archive operation failed."}
        with output_lock:
            output.write(json.dumps({"id": request["id"], "status": status, "body": body}) + "\n")
            output.flush()

    with ThreadPoolExecutor(max_workers=4) as pool:
        for line in sys.stdin:
            pool.submit(respond, json.loads(line))


def main():
    # Keep logs from local helpers and their subprocesses out of the reply stream.
    with os.fdopen(os.dup(sys.stdout.fileno()), "w") as output:
        os.dup2(sys.stderr.fileno(), sys.stdout.fileno())
        configure()
        state_dir = ROOT / "state"
        state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        with (state_dir / "v12.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            app = Archive("comma@127.0.0.1", state_dir, 60)
            Thread(target=app.worker, daemon=True).start()
            Thread(target=app.uploads.process_queue, daemon=True).start()
            serve(app, output)


if __name__ == "__main__":
    main()
