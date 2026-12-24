"""SQLite state for v12. Encoded fragment bytes remain in checkpoint files."""
from contextlib import contextmanager
import json
from pathlib import Path
import sqlite3


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


class Store:
    def __init__(self, state_dir):
        state_dir = Path(state_dir)
        state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.path = state_dir / "archive-v12.sqlite3"
        with self.connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS preferences (key TEXT PRIMARY KEY, value TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS catalog_routes (
                    route_id TEXT PRIMARY KEY, signature TEXT NOT NULL,
                    recording TEXT NOT NULL, summary TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS upload_jobs (
                    job_id TEXT PRIMARY KEY, created TEXT NOT NULL, trip_id TEXT NOT NULL,
                    state TEXT NOT NULL, record TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS checkpoints (
                    job_id TEXT PRIMARY KEY, state TEXT NOT NULL, manifest TEXT
                );
            """)
        self.path.chmod(0o600)

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=30)
        db.execute("PRAGMA synchronous=FULL")
        try:
            with db:
                yield db
        finally:
            db.close()

    def get(self, key, default=None):
        with self.connect() as db:
            row = db.execute("SELECT value FROM preferences WHERE key=?", (key,)).fetchone()
        return json.loads(row[0]) if row else default

    def put(self, key, value):
        self.put_many({key: value})

    def put_many(self, values):
        with self.connect() as db:
            db.executemany("INSERT OR REPLACE INTO preferences VALUES (?,?)",
                           ((key, encode(value)) for key, value in values.items()))

    def catalog(self):
        with self.connect() as db:
            rows = db.execute("SELECT route_id,signature,recording,summary FROM catalog_routes").fetchall()
        return {route: {"signature": signature, "recording": json.loads(recording), "summary": json.loads(summary)}
                for route, signature, recording, summary in rows}

    def save_catalog(self, entries, host, updated):
        with self.connect() as db:
            db.execute("DELETE FROM catalog_routes")
            db.executemany("INSERT INTO catalog_routes VALUES (?,?,?,?)",
                           ((route, entry["signature"], encode(entry["recording"]), encode(entry["summary"]))
                            for route, entry in entries.items()))
            db.executemany("INSERT OR REPLACE INTO preferences VALUES (?,?)",
                           (("catalog_host", encode(host)), ("catalog_updated", encode(updated))))

    def jobs(self):
        with self.connect() as db:
            return [json.loads(row[0]) for row in db.execute("SELECT record FROM upload_jobs ORDER BY created,job_id")]

    def save_jobs(self, jobs):
        with self.connect() as db:
            db.executemany("INSERT OR REPLACE INTO upload_jobs VALUES (?,?,?,?,?)",
                           ((j["id"], j["created"], j["route"], j["state"], encode(j)) for j in jobs))

    def forget_job(self, job_id, settings):
        """Remove job and resume metadata together, with automatic scheduling off."""
        with self.connect() as db:
            db.execute("DELETE FROM checkpoints WHERE job_id=?", (job_id,))
            db.execute("DELETE FROM upload_jobs WHERE job_id=?", (job_id,))
            db.execute("INSERT OR REPLACE INTO preferences VALUES (?,?)", ("settings", encode(settings)))

    def checkpoint(self, job_id):
        with self.connect() as db:
            row = db.execute("SELECT state FROM checkpoints WHERE job_id=?", (job_id,)).fetchone()
        return json.loads(row[0]) if row else None

    def save_checkpoint(self, job_id, state):
        with self.connect() as db:
            db.execute("""INSERT INTO checkpoints(job_id,state) VALUES (?,?)
                          ON CONFLICT(job_id) DO UPDATE SET state=excluded.state""", (job_id, encode(state)))

    def manifest(self, job_id):
        with self.connect() as db:
            row = db.execute("SELECT manifest FROM checkpoints WHERE job_id=?", (job_id,)).fetchone()
        return json.loads(row[0]) if row and row[0] else None

    def save_manifest(self, job_id, manifest):
        with self.connect() as db:
            db.execute("""INSERT INTO checkpoints(job_id,state,manifest) VALUES (?,'null',?)
                          ON CONFLICT(job_id) DO UPDATE SET manifest=excluded.manifest""", (job_id, encode(manifest)))

    def clear_checkpoint(self, job_id):
        with self.connect() as db:
            db.execute("DELETE FROM checkpoints WHERE job_id=?", (job_id,))
