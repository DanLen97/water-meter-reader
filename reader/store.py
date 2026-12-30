"""Durable demo configuration, with integer millilitre storage."""
from contextlib import contextmanager
from pathlib import Path
import sqlite3

from .volume import ML_PER_M3

SEED_ID = "00000000-0000-4000-8000-000000000001"


def record(row: sqlite3.Row) -> dict:
    volume = row["baseline_ml"]
    if volume is None:
        baseline = None
    else:
        whole, fraction = divmod(volume, ML_PER_M3)
        baseline = f"{whole}.{fraction:06d}".rstrip("0").rstrip(".")
    return {"id": row["id"], "name": row["name"], "mode": "demo", "baseline_m3": baseline}


class Store:
    def __init__(self, path: Path):
        self.path = path

    @contextmanager
    def connect(self):
        connection = sqlite3.connect(self.path, timeout=5)
        connection.row_factory = sqlite3.Row
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def initialize(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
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
                db.execute("PRAGMA user_version = 1")
            elif version != 1:
                raise RuntimeError("Unsupported database schema version")

    def meters(self):
        with self.connect() as db:
            return [record(row) for row in db.execute(
                "SELECT * FROM meters ORDER BY rowid")]

    def get(self, meter_id: str):
        with self.connect() as db:
            row = db.execute("SELECT * FROM meters WHERE id = ?", (meter_id,)).fetchone()
            return None if row is None else record(row)

    def create(self, meter_id: str, name: str, baseline_ml: int | None):
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT COUNT(*) FROM meters").fetchone()[0] >= 1000:
                raise OverflowError("Demo meter limit reached")
            db.execute("INSERT INTO meters VALUES (?, ?, ?)", (meter_id, name, baseline_ml))
            return record(db.execute("SELECT * FROM meters WHERE id = ?", (meter_id,)).fetchone())

    def update(self, meter_id: str, changes: dict):
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            original = db.execute("SELECT * FROM meters WHERE id = ?", (meter_id,)).fetchone()
            if original is None:
                return None
            db.execute("UPDATE meters SET name = ?, baseline_ml = ? WHERE id = ?",
                       (changes.get("name", original["name"]),
                        changes.get("baseline_ml", original["baseline_ml"]), meter_id))
            return record(db.execute("SELECT * FROM meters WHERE id = ?", (meter_id,)).fetchone())
