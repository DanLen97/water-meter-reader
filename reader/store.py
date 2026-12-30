"""Durable demo configuration, with integer millilitre storage."""
from contextlib import contextmanager
from pathlib import Path
import sqlite3
import os

from .volume import ML_PER_M3
from .camera import invalid_source, source_origin
from .images import VerifiedJpeg

SEED_ID = "00000000-0000-4000-8000-000000000001"


def record(row: sqlite3.Row) -> dict:
    volume = row["baseline_ml"]
    if volume is None:
        baseline = None
    else:
        whole, fraction = divmod(volume, ML_PER_M3)
        baseline = f"{whole}.{fraction:06d}".rstrip("0").rstrip(".")
    return {"id": row["id"], "name": row["name"], "mode": "demo",
            "baseline_m3": baseline, "source_id": row["source_id"]}


def source_record(row: sqlite3.Row) -> dict:
    return {"id": row["id"], "name": row["name"], "url": row["url"],
            "has_credentials": row["username"] is not None}


class Store:
    def __init__(self, path: Path):
        self.path = path

    @contextmanager
    def connect(self):
        connection = sqlite3.connect(self.path, timeout=5)
        connection.row_factory = sqlite3.Row
        connection.execute('PRAGMA foreign_keys = ON')
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def initialize(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # Camera credentials are stored in the private SQLite volume.
        # Create with permission 0600, including previously existing demo DBs.
        try:
            descriptor = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            pass
        else:
            os.close(descriptor)
        if os.name == "posix":
            os.chmod(self.path, 0o600)
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version == 0:
                db.execute("""
                    CREATE TABLE meters (
                        id TEXT PRIMARY KEY NOT NULL,
                        name TEXT NOT NULL CHECK(length(name) BETWEEN 1 AND 100),
                        baseline_ml INTEGER CHECK(baseline_ml IS NULL OR
                            (typeof(baseline_ml) = 'integer' AND baseline_ml >= 0))
                    )
                """)
                db.execute("INSERT INTO meters VALUES (?, ?, ?)", (SEED_ID, "Demo meter", 12_345_678))
                version = 1
            if version == 1:
                db.execute("""
                    CREATE TABLE sources (
                        id TEXT PRIMARY KEY NOT NULL,
                        name TEXT NOT NULL CHECK(length(name) BETWEEN 1 AND 100),
                        url TEXT NOT NULL,
                        username TEXT,
                        password TEXT,
                        CHECK((username IS NULL) = (password IS NULL))
                    )
                """)
                db.execute("ALTER TABLE meters ADD COLUMN source_id TEXT REFERENCES sources(id)")
                db.execute("""
                    CREATE TABLE meter_references (
                        meter_id TEXT PRIMARY KEY REFERENCES meters(id) ON DELETE CASCADE,
                        image BLOB NOT NULL,
                        digest TEXT NOT NULL,
                        width INTEGER NOT NULL,
                        height INTEGER NOT NULL
                    )
                """)
                db.execute("PRAGMA user_version = 2")
            elif version != 2:
                raise RuntimeError("Unsupported database schema version")

    def meters(self):
        with self.connect() as db:
            return [record(row) for row in db.execute(
                "SELECT * FROM meters ORDER BY rowid")]

    def get(self, meter_id: str):
        with self.connect() as db:
            row = db.execute("SELECT * FROM meters WHERE id = ?", (meter_id,)).fetchone()
            return None if row is None else record(row)

    def create(self, meter_id: str, name: str, baseline_ml: int | None, source_id: str | None = None):
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT COUNT(*) FROM meters").fetchone()[0] >= 1000:
                raise OverflowError("Demo meter limit reached")
            self.check_source(db, source_id)
            db.execute("INSERT INTO meters (id, name, baseline_ml, source_id) VALUES (?, ?, ?, ?)",
                       (meter_id, name, baseline_ml, source_id))
            return record(db.execute("SELECT * FROM meters WHERE id = ?", (meter_id,)).fetchone())

    def update(self, meter_id: str, changes: dict):
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            original = db.execute("SELECT * FROM meters WHERE id = ?", (meter_id,)).fetchone()
            if original is None:
                return None
            source_id = changes.get("source_id", original["source_id"])
            self.check_source(db, source_id)
            db.execute("UPDATE meters SET name = ?, baseline_ml = ?, source_id = ? WHERE id = ?",
                       (changes.get("name", original["name"]),
                        changes.get("baseline_ml", original["baseline_ml"]), source_id, meter_id))
            return record(db.execute("SELECT * FROM meters WHERE id = ?", (meter_id,)).fetchone())

    @staticmethod
    def check_source(db, source_id):
        if source_id is not None and db.execute("SELECT id FROM sources WHERE id = ?", (source_id,)).fetchone() is None:
            raise invalid_source("Camera source not found")

    def sources(self):
        with self.connect() as db:
            return [source_record(row) for row in db.execute("SELECT * FROM sources ORDER BY rowid")]

    def get_source(self, source_id: str):
        with self.connect() as db:
            row = db.execute("SELECT * FROM sources WHERE id = ?", (source_id,)).fetchone()
            return None if row is None else source_record(row)

    def private_source(self, source_id: str):
        with self.connect() as db:
            row = db.execute("SELECT id, url, username, password FROM sources WHERE id = ?", (source_id,)).fetchone()
            return None if row is None else dict(row)

    def create_source(self, source_id, name, url, username=None, password=None):
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT COUNT(*) FROM sources").fetchone()[0] >= 1000:
                raise OverflowError("Camera source limit reached")
            db.execute("INSERT INTO sources VALUES (?, ?, ?, ?, ?)", (source_id, name, url, username, password))
            return source_record(db.execute("SELECT * FROM sources WHERE id = ?", (source_id,)).fetchone())

    def update_source(self, source_id, changes):
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            previous = db.execute("SELECT * FROM sources WHERE id = ?", (source_id,)).fetchone()
            if previous is None:
                return None
            url = changes.get("url", previous["url"])
            if ("username" not in changes and previous["username"] is not None
                    and source_origin(url) != source_origin(previous["url"])):
                raise invalid_source("Changing the camera origin requires replacing or clearing its credentials")
            db.execute("UPDATE sources SET name=?, url=?, username=?, password=? WHERE id=?",
                       (changes.get("name", previous["name"]), url,
                        changes.get("username", previous["username"]),
                        changes.get("password", previous["password"]), source_id))
            return source_record(db.execute("SELECT * FROM sources WHERE id = ?", (source_id,)).fetchone())

    def put_reference(self, meter_id: str, image: VerifiedJpeg) -> bool:
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT id FROM meters WHERE id = ?", (meter_id,)).fetchone() is None:
                return False
            db.execute("""
                INSERT INTO meter_references (meter_id, image, digest, width, height)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(meter_id) DO UPDATE SET image=excluded.image,
                    digest=excluded.digest,width=excluded.width,height=excluded.height
            """, (meter_id, image.data, image.digest, image.width, image.height))
            return True

    def get_reference(self, meter_id: str) -> VerifiedJpeg | None:
        with self.connect() as db:
            row = db.execute("SELECT image, digest, width, height FROM meter_references WHERE meter_id = ?",
                             (meter_id,)).fetchone()
            return None if row is None else VerifiedJpeg(row["image"], row["digest"], row["width"], row["height"])
