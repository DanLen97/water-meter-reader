"""Durable demo configuration, with integer millilitre storage."""
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4
import sqlite3
import os
import threading
import time

from .volume import ML_PER_M3, parse_m3
from .camera import invalid_source, source_origin
from .images import VerifiedJpeg
from .portable_config import PortableSetup
from .calibration import (CalibrationError, validate_orientation, orientation_frame, validate_geometry,
                          geometry_anchors, project_anchored_geometry, validate_operation, require_compatible_baseline, validate_rollover_capacity, validate_static_anchors)
from .vision import require_static_anchor_coverage
from .configuration import (default_state, encode_state, load_state, insert_state, save_state,
                            reference_meta, reference_dimensions, configuration_record, bump, record_manual_baseline,
                            require_revision, ConfigurationConflict, baseline_issue, invalidate_baseline, source_revision)

SEED_ID = "00000000-0000-4000-8000-000000000001"
MAX_ENABLED_METERS = 256


def record(row: sqlite3.Row) -> dict:
    volume = row["baseline_ml"]
    if volume is None:
        baseline = None
    else:
        whole, fraction = divmod(volume, ML_PER_M3)
        baseline = f"{whole}.{fraction:06d}".rstrip("0").rstrip(".")
    return {"id": row["id"], "name": row["name"], "mode": "demo",
            "baseline_m3": baseline, "source_id": row["source_id"],
            "acquisition_enabled": row["acquisition_enabled"] == 1}


_METER_RECORDS = """SELECT m.*,json_extract(c.document,'$.operation.enabled') AS acquisition_enabled
                    FROM meters m JOIN meter_configuration c ON c.meter_id=m.id"""


def source_record(row: sqlite3.Row) -> dict:
    return {"id": row["id"], "name": row["name"], "url": row["url"],
            "has_credentials": row["username"] is not None, "revision":row["revision"]}


class Store:
    def __init__(self, path: Path):
        self.path = path
        self._optional_writer = threading.Lock()

    @contextmanager
    def connect(self, *, timeout=5):
        connection = sqlite3.connect(self.path, timeout=timeout)
        connection.row_factory = sqlite3.Row
        connection.execute('PRAGMA foreign_keys = ON')
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    @contextmanager
    def optional_write(self, deadline, allowed):
        """Serialize optional postcommit writes only, within the caller's deadline.

        Mandatory transactions never acquire this gate. A busy mandatory
        SQLite writer is still an immediate abstention (timeout=0).
        Rendering and verification stay outside the optional gate.
        """
        remaining = deadline - time.monotonic()
        if remaining <= 0 or not allowed() or not self._optional_writer.acquire(timeout=remaining):
            yield None
            return
        try:
            if time.monotonic() >= deadline or not allowed():
                yield None
                return
            with self.connect(timeout=0) as db:
                db.set_progress_handler(lambda: 0 if allowed() and time.monotonic() < deadline else 1, 1000)
                db.execute("BEGIN IMMEDIATE")
                yield db
        finally:
            self._optional_writer.release()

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
                version = 2
            if version == 2:
                db.execute("""
                    CREATE TABLE meter_configuration (
                        meter_id TEXT PRIMARY KEY REFERENCES meters(id) ON DELETE CASCADE,
                        document TEXT NOT NULL
                    )
                """)
                db.execute("INSERT INTO meter_configuration (meter_id, document) SELECT id, ? FROM meters",
                           (encode_state(default_state()),))
                db.execute("""
                    CREATE TABLE manual_baseline_events (
                        id INTEGER PRIMARY KEY,
                        meter_id TEXT NOT NULL REFERENCES meters(id) ON DELETE CASCADE,
                        baseline_ml INTEGER,
                        confirmed INTEGER NOT NULL CHECK(confirmed IN (0,1)),
                        recorded_at TEXT NOT NULL,
                        reason TEXT
                    )
                """)
                db.execute("CREATE INDEX manual_baseline_meter ON manual_baseline_events(meter_id,id)")
                version = 3
            if version == 3:
                db.execute("ALTER TABLE sources ADD COLUMN revision INTEGER NOT NULL DEFAULT 0")
                # Earlier prerelease v3 drafts could retain an old baseline
                # flag after incompatible/incomplete geometry. Preserve all
                # values and audit a required re-confirmation instead.
                for meter in db.execute("SELECT * FROM meters").fetchall():
                    state = load_state(db, meter["id"])
                    reference = reference_meta(db, meter["id"])
                    issue = baseline_issue(state, reference, meter["baseline_ml"])
                    invalidated = state["baseline_confirmed"] and issue is not None
                    if invalidated:
                        invalidate_baseline(db, meter["id"], state, meter["baseline_ml"], issue)
                    stale_geometry = (state["confirmed_geometry_revision"] is not None and
                                      configuration_record(db, meter, state, reference)["calibration_status"] != "confirmed")
                    if invalidated or stale_geometry:
                        bump(state, geometry=stale_geometry)
                        save_state(db, meter["id"], state)
                version = 4
            if version == 4:
                # A prerelease migration must never activate acquisition.
                # Preserve all previous geometry/baseline and no fabricated event.
                from .reading_store import create_reading_tables
                create_reading_tables(db)
                for meter in db.execute("SELECT id FROM meters").fetchall():
                    state = load_state(db,meter["id"])
                    state["operation"]["enabled"] = False
                    state["operation"]["rollover_capacity_m3"] = None
                    save_state(db,meter["id"],state)
                version = 5
            if version == 5:
                # Add metadata only to retained diagnostic image pairs; all
                # historic attempts and accepted measurements stay untouched.
                from .reading_store import migrate_optical_hints
                migrate_optical_hints(db)
                version = 6
            if version == 6:
                from .reading_store import migrate_operational_provenance
                migrate_operational_provenance(db)
                version = 7
            if version == 7:
                from .reading_store import migrate_attempt_metadata
                migrate_attempt_metadata(db)
                version = 8
            if version == 8:
                from .reading_store import create_digit_evidence_table
                create_digit_evidence_table(db)
                version = 9
            if version == 9:
                from .reading_store import create_context_evidence_table
                create_context_evidence_table(db)
                version = 10
            if version == 10:
                from .reading_store import create_last_center_evidence_table
                create_last_center_evidence_table(db)
                version = 11
            if version == 11:
                from .learning_store import create_learning_tables
                create_learning_tables(db)
                version = 12
            if version == 12:
                from .reading_store import create_roller_evidence_table
                create_roller_evidence_table(db)
                version = 13
            if version == 13:
                from .learning_store import migrate_learning_display
                migrate_learning_display(db)
                version = 14
            if version == 14:
                from .reading_store import migrate_attempt_stage_timings
                migrate_attempt_stage_timings(db)
                version = 15
            if version == 15:
                from .reading_store import create_bootstrap_evidence_table
                create_bootstrap_evidence_table(db)
                version = 16
            if version == 16:
                from .reading_store import create_v3_shadow_table
                create_v3_shadow_table(db)
                version = 17
            if version == 17:
                from .learning_store import migrate_learning_visual_signature
                migrate_learning_visual_signature(db)
                version = 18
            if version == 18:
                from .learning_store import migrate_learning_bursts
                migrate_learning_bursts(db)
                version = 19
            if version == 19:
                from .reading_store import create_fallback_pilot_table
                create_fallback_pilot_table(db)
                version = 20
            if version == 20:
                from .reading_store import create_r3_primary_table
                create_r3_primary_table(db)
                version = 21
            if version == 21:
                from .learning_store import migrate_learning_schedule
                from .reading_store import create_r3_sheet_table
                migrate_learning_schedule(db)
                create_r3_sheet_table(db)
                version = 22
            if version == 22:
                from .reading_store import create_r3_pipeline_table
                create_r3_pipeline_table(db)
                # A cutover to physical-display publication must not resend
                # accepted events from an earlier application version. No
                # historical readings, MQTT topics or HA statistics are edited.
                db.execute("""CREATE TABLE IF NOT EXISTS mqtt_raw_upgrade_cutoff (
                    meter TEXT PRIMARY KEY NOT NULL REFERENCES meters(id) ON DELETE CASCADE,
                    event_sequence INTEGER NOT NULL, observed_at_ms INTEGER NOT NULL)""")
                db.execute("""INSERT OR IGNORE INTO mqtt_raw_upgrade_cutoff
                    SELECT meter_id,capture_sequence,observed_at_ms FROM last_accepted""")
                version = 23
                db.execute("PRAGMA user_version = 23")
            elif version != 23:
                raise RuntimeError("Unsupported database schema version")

    def meters(self):
        with self.connect() as db:
            return [record(row) for row in db.execute(
                _METER_RECORDS+" ORDER BY m.rowid")]

    def get(self, meter_id: str):
        with self.connect() as db:
            row = db.execute(_METER_RECORDS+" WHERE m.id = ?", (meter_id,)).fetchone()
            return None if row is None else record(row)

    def create(self, meter_id: str, name: str, baseline_ml: int | None, source_id: str | None = None):
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT COUNT(*) FROM meters").fetchone()[0] >= 1000:
                raise OverflowError("Demo meter limit reached")
            self.check_source(db, source_id)
            db.execute("INSERT INTO meters (id, name, baseline_ml, source_id) VALUES (?, ?, ?, ?)",
                       (meter_id, name, baseline_ml, source_id))
            insert_state(db, meter_id)
            if baseline_ml is not None:
                record_manual_baseline(db, meter_id, baseline_ml, False)
            return record(db.execute(_METER_RECORDS+" WHERE m.id = ?", (meter_id,)).fetchone())

    def update(self, meter_id: str, changes: dict):
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            original = db.execute("SELECT * FROM meters WHERE id = ?", (meter_id,)).fetchone()
            if original is None:
                return None
            source_id = changes.get("source_id", original["source_id"])
            self.check_source(db, source_id)
            name = changes.get("name", original["name"])
            baseline = changes.get("baseline_ml", original["baseline_ml"])
            geometry_changed = source_id != original["source_id"]
            baseline_changed = baseline != original["baseline_ml"]
            if geometry_changed or baseline_changed or name != original["name"]:
                state = load_state(db, meter_id)
                if geometry_changed:
                    invalidate_baseline(db, meter_id, state, original["baseline_ml"], "baseline_source_changed")
                if baseline_changed:
                    state["baseline_confirmed"] = False
                    state["operation"]["enabled"] = False
                    record_manual_baseline(db, meter_id, baseline, False,
                                           baseline_issue(state, reference_meta(db,meter_id),baseline))
                bump(state, geometry=geometry_changed)
                save_state(db, meter_id, state)
            db.execute("UPDATE meters SET name = ?, baseline_ml = ?, source_id = ? WHERE id = ?",
                       (name, baseline, source_id, meter_id))
            return record(db.execute(_METER_RECORDS+" WHERE m.id = ?", (meter_id,)).fetchone())

    def delete_meter(self, meter_id, expected_revision):
        """Delete one meter and its FK-scoped records, never its source.

        Caller holds the idle MQTT worker guard; the same database writer
        transaction fences all settings, attempts and broker send gates.
        Existing retained ownership must be cleaned by explicitly authorized
        MQTT reconciliation before deletion, never by this endpoint.
        """
        from .mqtt_output import KINDS, meter_topic
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM meters WHERE id=?",(meter_id,)).fetchone() is None:
                return False
            require_revision(load_state(db,meter_id),expected_revision)
            settings=db.execute("SELECT installation_id,enabled FROM mqtt_settings WHERE singleton=1").fetchone()
            if settings is None or settings["enabled"]:
                raise ConfigurationConflict("Disable Home Assistant output before deleting a meter")
            installation=settings["installation_id"]
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='mqtt_owned'").fetchone():
                topics=tuple(meter_topic(installation,meter_id,kind,config) for kind in KINDS for config in (False,True))
                placeholders=','.join('?' for _ in topics)
                if db.execute(f"SELECT 1 FROM mqtt_owned WHERE installation=? AND topic IN ({placeholders}) LIMIT 1",
                              (installation,*topics)).fetchone():
                    raise ConfigurationConflict("Complete pending Home Assistant retained-topic cleanup before deleting this meter")
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='mqtt_event_floor'").fetchone():
                db.execute("DELETE FROM mqtt_event_floor WHERE installation=? AND meter=?",(installation,meter_id))
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='mqtt_raw_event_floor'").fetchone():
                db.execute("DELETE FROM mqtt_raw_event_floor WHERE installation=? AND meter=?",(installation,meter_id))
            return db.execute("DELETE FROM meters WHERE id=?",(meter_id,)).rowcount==1

    @staticmethod
    def check_source(db, source_id):
        if source_id is not None and db.execute("SELECT id FROM sources WHERE id = ?", (source_id,)).fetchone() is None:
            raise invalid_source("Camera source not found")

    @staticmethod
    def check_source_revision(db, source_id, expected):
        if source_id is None:
            if expected is not None:
                raise CalibrationError("Unassigned source must have a null revision")
            return
        if type(expected) is not int or expected < 0:
            raise CalibrationError("Selected camera source revision is required")
        if source_revision(db, source_id) != expected:
            raise ConfigurationConflict("Camera source changed; reselect and review before saving")

    def sources(self):
        with self.connect() as db:
            return [source_record(row) for row in db.execute("SELECT * FROM sources ORDER BY rowid")]

    def get_source(self, source_id: str):
        with self.connect() as db:
            row = db.execute("SELECT * FROM sources WHERE id = ?", (source_id,)).fetchone()
            return None if row is None else source_record(row)

    def private_source(self, source_id: str):
        with self.connect() as db:
            row = db.execute("SELECT id, url, username, password, revision FROM sources WHERE id = ?", (source_id,)).fetchone()
            return None if row is None else dict(row)

    def create_source(self, source_id, name, url, username=None, password=None):
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT COUNT(*) FROM sources").fetchone()[0] >= 1000:
                raise OverflowError("Camera source limit reached")
            db.execute("INSERT INTO sources (id,name,url,username,password) VALUES (?, ?, ?, ?, ?)", (source_id, name, url, username, password))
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
            name = changes.get("name", previous["name"])
            username = changes.get("username", previous["username"])
            password = changes.get("password", previous["password"])
            physical_changed = (url, username, password) != (previous["url"], previous["username"], previous["password"])
            if physical_changed or name != previous["name"]:
                db.execute("UPDATE sources SET name=?, url=?, username=?, password=?, revision=revision+1 WHERE id=?",
                           (name, url, username, password, source_id))
            if physical_changed:
                for linked in db.execute("SELECT id,baseline_ml FROM meters WHERE source_id=?", (source_id,)).fetchall():
                    state = load_state(db, linked["id"])
                    invalidate_baseline(db, linked["id"], state, linked["baseline_ml"], "baseline_source_changed")
                    state.pop("static_anchors",None)
                    bump(state, geometry=True)
                    save_state(db, linked["id"], state)
            return source_record(db.execute("SELECT * FROM sources WHERE id = ?", (source_id,)).fetchone())

    def put_reference(self, meter_id: str, image: VerifiedJpeg) -> bool:
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            meter = db.execute("SELECT id,baseline_ml FROM meters WHERE id = ?", (meter_id,)).fetchone()
            if meter is None:
                return False
            existing = reference_meta(db, meter_id)
            if existing is None or existing["digest"] != image.digest:
                self._write_reference(db, meter_id, image)
                state = load_state(db, meter_id)
                state.update(digits=[], dials=[], anchors={})
                state.pop("static_anchors",None)
                invalidate_baseline(db, meter_id, state, meter["baseline_ml"], "baseline_geometry_incomplete")
                bump(state, geometry=True)
                save_state(db, meter_id, state)
            return True

    def get_reference(self, meter_id: str) -> VerifiedJpeg | None:
        with self.connect() as db:
            row = db.execute("SELECT image, digest, width, height FROM meter_references WHERE meter_id = ?",
                             (meter_id,)).fetchone()
            return None if row is None else VerifiedJpeg(row["image"], row["digest"], row["width"], row["height"])

    def get_configuration(self, meter_id):
        with self.connect() as db:
            db.execute("BEGIN")
            meter = db.execute("SELECT * FROM meters WHERE id=?", (meter_id,)).fetchone()
            if meter is None:
                return None
            return configuration_record(db, meter, load_state(db, meter_id), reference_meta(db, meter_id))

    def portable_snapshot(self, meter_id):
        # Reference, configuration and source metadata from one read snapshot;
        # never select username/password values for an export.
        with self.connect() as db:
            db.execute("BEGIN")
            meter=db.execute("SELECT * FROM meters WHERE id=?",(meter_id,)).fetchone()
            if meter is None:return None
            state=load_state(db,meter_id)
            row=db.execute("SELECT image,digest,width,height FROM meter_references WHERE meter_id=?",(meter_id,)).fetchone()
            source=db.execute("SELECT name,url,username IS NOT NULL AS requires_credentials FROM sources WHERE id=?",(meter["source_id"],)).fetchone()
            if row is None or source is None:
                raise CalibrationError("Portable export requires a reference and camera source")
            config=configuration_record(db,meter,state,reference_meta(db,meter_id))
            image=VerifiedJpeg(row["image"],row["digest"],row["width"],row["height"])
            return PortableSetup(config["name"],{**dict(source),"requires_credentials":bool(source["requires_credentials"])},
                                 image,config["orientation"],{"digits":config["digits"],"dials":config["dials"]},config["operation"],config.get("static_anchors",[]))

    @staticmethod
    def _portable_conflicts(db, setup):
        return {"meter_name":db.execute("SELECT COUNT(*) FROM meters WHERE name=? COLLATE NOCASE",(setup.name,)).fetchone()[0],
                "camera_name":db.execute("SELECT COUNT(*) FROM sources WHERE name=? COLLATE NOCASE",(setup.camera["name"],)).fetchone()[0],
                "camera_url":db.execute("SELECT COUNT(*) FROM sources WHERE url=?",(setup.camera["url"],)).fetchone()[0]}

    def preview_portable(self, setup):
        with self.connect() as db:
            db.execute("BEGIN")
            return setup.review(self._portable_conflicts(db,setup))

    def import_portable(self, setup, token, acknowledge_conflicts, credentials, *, confirmed=False):
        # Every import explicitly creates a separate source + meter, never
        # reuses or overwrites an existing record, even on equal URL/name.
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            conflicts=self._portable_conflicts(db,setup)
            if setup.review(conflicts)["review_token"]!=token:
                raise ConfigurationConflict("Portable preview changed; review again")
            if any(conflicts.values()) and not acknowledge_conflicts:
                raise ConfigurationConflict("Confirm creating separate records despite existing matches")
            if (db.execute("SELECT COUNT(*) FROM sources").fetchone()[0]>=1000 or
                    db.execute("SELECT COUNT(*) FROM meters").fetchone()[0]>=1000):
                raise OverflowError("Meter or camera source limit reached")
            source_id,meter_id=str(uuid4()),str(uuid4())
            image=setup.image
            frame=orientation_frame({"width":image.width,"height":image.height},setup.orientation)
            geometry={kind:[{**region,"id":uuid4().hex} for region in setup.geometry[kind]] for kind in ("digits","dials")}
            operation={**setup.operation,"enabled":False,"ha_included":False}
            baseline=parse_m3(operation["baseline_m3"])
            state=default_state()
            state.update(orientation=setup.orientation,**geometry,anchors=geometry_anchors(geometry,frame),
                         operation={k:v for k,v in operation.items() if k!="baseline_m3"},
                         baseline_confirmed=confirmed)
            if setup.static_anchors:state["static_anchors"]=setup.static_anchors
            bump(state,geometry=True)
            state["operation"]["rollover_capacity_m3"]=operation["rollover_capacity_m3"]
            if confirmed:
                state.update(confirmed_geometry_revision=state["geometry_revision"],
                             confirmed_reference_digest=image.digest,confirmed_source_id=source_id)
            db.execute("INSERT INTO sources (id,name,url,username,password) VALUES (?,?,?,?,?)",
                       (source_id,setup.camera["name"],setup.camera["url"],credentials["username"],credentials["password"]))
            db.execute("INSERT INTO meters (id,name,baseline_ml,source_id) VALUES (?,?,?,?)",
                       (meter_id,setup.name,baseline,source_id))
            self._write_reference(db,meter_id,image)
            insert_state(db,meter_id,state)
            record_manual_baseline(db,meter_id,baseline,confirmed,None if confirmed else "portable_import_requires_review")
            meter=db.execute("SELECT * FROM meters WHERE id=?",(meter_id,)).fetchone()
            return configuration_record(db,meter,state,reference_meta(db,meter_id))

    def proposal_snapshot(self, meter_id, expected_revision, expected_digest):
        # Read revision, geometry and original bytes in one SQLite snapshot.
        with self.connect() as db:
            db.execute("BEGIN")
            meter = db.execute("SELECT id FROM meters WHERE id=?", (meter_id,)).fetchone()
            if meter is None:
                return None
            state = load_state(db, meter_id)
            require_revision(state, expected_revision)
            row = db.execute("SELECT image,digest,width,height FROM meter_references WHERE meter_id=?",
                             (meter_id,)).fetchone()
            if row is None or row["digest"] != expected_digest:
                raise ConfigurationConflict("Reference changed; reload before proposing regions")
            return VerifiedJpeg(row["image"],row["digest"],row["width"],row["height"]),state["geometry_revision"]

    def check_proposal_snapshot(self, meter_id, expected_revision, expected_digest, geometry_revision):
        # No blob reload on recheck. The monotonic configuration revision
        # detects replacement, reorientation and name/source/geometry edits.
        with self.connect() as db:
            db.execute("BEGIN")
            if db.execute("SELECT id FROM meters WHERE id=?", (meter_id,)).fetchone() is None:
                raise ConfigurationConflict("Meter changed; reload before proposing regions")
            state = load_state(db, meter_id)
            require_revision(state, expected_revision)
            meta = reference_meta(db,meter_id)
            if meta is None or meta["digest"] != expected_digest or state["geometry_revision"] != geometry_revision:
                raise ConfigurationConflict("Reference or geometry changed; reload before proposing regions")

    @staticmethod
    def _write_reference(db, meter_id, image):
        db.execute("""
            INSERT INTO meter_references (meter_id, image, digest, width, height)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(meter_id) DO UPDATE SET image=excluded.image,
                digest=excluded.digest,width=excluded.width,height=excluded.height
        """, (meter_id, image.data, image.digest, image.width, image.height))

    @staticmethod
    def _check_enable_capacity(db):
        # Called inside the same BEGIN IMMEDIATE as the enable mutation.
        # Disabled/demo meters do not consume a scheduler slot; preserve
        # any pre-existing enabled state if legacy data exceeds the limit.
        count=db.execute("SELECT COUNT(*) FROM meter_configuration WHERE json_type(document,'$.operation.enabled')='true'").fetchone()[0]
        if count>=MAX_ENABLED_METERS:
            raise ConfigurationConflict("Maximum 256 enabled meters; disable one before enabling another")

    def create_setup(self, meter_id, name, source_id, selected_revision, image, orientation, digits, dials, operation, static_anchors=None):
        orientation = validate_orientation(orientation)
        frame = orientation_frame({"width":image.width,"height":image.height}, orientation)
        geometry = validate_geometry(digits, dials, frame, complete=True)
        static_anchors=validate_static_anchors([] if static_anchors is None else static_anchors,frame)
        require_static_anchor_coverage(image,orientation,geometry,static_anchors)
        operation = validate_operation(operation, complete=True)
        validate_rollover_capacity(geometry,frame,operation["rollover_capacity_m3"])
        if operation["enabled"] and source_id is None:
            raise CalibrationError("Acquisition requires a selected camera source")
        baseline = parse_m3(operation["baseline_m3"])
        require_compatible_baseline(geometry, frame, baseline)
        state = default_state()
        state.update(orientation=orientation, **geometry, anchors=geometry_anchors(geometry, frame),
                     operation={k:v for k,v in operation.items() if k != "baseline_m3"},
                     baseline_confirmed=True)
        if static_anchors:state["static_anchors"]=static_anchors
        bump(state, geometry=True)
        # In a complete initial setup these two options were explicitly
        # reviewed against the just-confirmed geometry.
        state["operation"]["enabled"]=operation["enabled"]
        state["operation"]["rollover_capacity_m3"]=operation["rollover_capacity_m3"]
        state.update(confirmed_geometry_revision=state["geometry_revision"],
                     confirmed_reference_digest=image.digest, confirmed_source_id=source_id)
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT COUNT(*) FROM meters").fetchone()[0] >= 1000:
                raise OverflowError("Demo meter limit reached")
            self.check_source_revision(db, source_id, selected_revision)
            if operation["enabled"]:
                self._check_enable_capacity(db)
            db.execute("INSERT INTO meters (id,name,baseline_ml,source_id) VALUES (?,?,?,?)",
                       (meter_id, name, baseline, source_id))
            self._write_reference(db, meter_id, image)
            insert_state(db, meter_id, state)
            record_manual_baseline(db, meter_id, baseline, True)
            meter = db.execute("SELECT * FROM meters WHERE id=?", (meter_id,)).fetchone()
            return configuration_record(db, meter, state, reference_meta(db, meter_id))

    @staticmethod
    def _require_acquisition(db,meter_id,state,reference,source_id,operation,baseline,was_enabled):
        if not was_enabled:
            Store._check_enable_capacity(db)
        if (source_id is None or reference is None or not state["baseline_confirmed"]
                or baseline_issue(state,reference,baseline) is not None or operation["max_rate_m3_per_hour"] is None
                or state["confirmed_geometry_revision"]!=state["geometry_revision"]
                or state["confirmed_reference_digest"]!=reference["digest"]
                or state["confirmed_source_id"]!=source_id):
            raise CalibrationError("Acquisition requires confirmed current camera, geometry, baseline and maximum rate")
        from .reading_store import requires_resume
        if requires_resume(db,meter_id,state,reference,source_id):
            raise ConfigurationConflict("Review manual replacement or resume before enabling acquisition")

    def patch_configuration(self, meter_id, expected_revision, step, changes, image=None):
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            meter = db.execute("SELECT * FROM meters WHERE id=?", (meter_id,)).fetchone()
            if meter is None:
                return None
            state = load_state(db, meter_id)
            require_revision(state, expected_revision)
            reference = reference_meta(db, meter_id)
            before = encode_state(state)
            was_enabled=state["operation"].get("enabled") is True
            name, source_id, baseline = meter["name"], meter["source_id"], meter["baseline_ml"]
            old_issue = baseline_issue(state, reference, baseline)
            if old_issue is not None:
                invalidate_baseline(db, meter_id, state, baseline, old_issue)
            geometry_changed = False

            if step == "source":
                name = changes.get("name", name)
                source_id = changes.get("source_id", source_id)
                if "source_id" in changes:
                    self.check_source_revision(db, source_id, changes["source_revision"])
                geometry_changed = source_id != meter["source_id"]
                if geometry_changed:
                    invalidate_baseline(db, meter_id, state, baseline, "baseline_source_changed")
                    state.pop("static_anchors",None)
            elif step == "reference":
                orientation = validate_orientation(changes["orientation"])
                if image is not None and (reference is None or reference["digest"] != image.digest):
                    self._write_reference(db, meter_id, image)
                    reference = reference_meta(db, meter_id)
                    # A different raw reference must never inherit calibrated geometry.
                    state.update(digits=[], dials=[], anchors={})
                    state.pop("static_anchors",None)
                    geometry_changed = True
                dimensions = reference_dimensions(reference)
                if orientation != state["orientation"]:
                    old_frame = orientation_frame(dimensions, state["orientation"])
                    next_frame = orientation_frame(dimensions, orientation)
                    if state["digits"] or state["dials"]:
                        projected = project_anchored_geometry(
                            state, state["anchors"], old_frame, next_frame)
                        state.update(projected)
                    state["orientation"] = orientation
                    state.pop("static_anchors",None)
                    geometry_changed = True
            elif step in {"digits", "dials"}:
                frame = orientation_frame(reference_dimensions(reference), state["orientation"])
                old = {"digits":state["digits"], "dials":state["dials"]}
                chosen = dict(old)
                chosen[step] = changes[step]
                validated = validate_geometry(chosen["digits"], chosen["dials"], frame)
                if validated != old:
                    anchors = geometry_anchors(validated, frame,
                                               previous_geometry=old, previous_anchors=state["anchors"])
                    state.update(**validated, anchors=anchors)
                    geometry_changed = True
            elif step == "static_anchors":
                frame=orientation_frame(reference_dimensions(reference),state["orientation"])
                anchors=validate_static_anchors(changes["static_anchors"],frame)
                if anchors!=state.get("static_anchors",[]):
                    if anchors:
                        row=db.execute("SELECT image,digest,width,height FROM meter_references WHERE meter_id=?",(meter_id,)).fetchone()
                        require_static_anchor_coverage(VerifiedJpeg(row["image"],row["digest"],row["width"],row["height"]),state["orientation"],state,anchors)
                        state["static_anchors"]=anchors
                    else:state.pop("static_anchors",None)
                    geometry_changed=True
            elif step == "acquisition":
                # Dedicated enable-only mutation; never reconfirm, replace or
                # alter a baseline, HA inclusion, geometry or other operation.
                enabled=changes["enabled"]
                if type(enabled) is not bool:
                    raise CalibrationError("Acquisition enabled must be a boolean")
                if enabled:
                    self._require_acquisition(db,meter_id,state,reference,source_id,state["operation"],baseline,was_enabled)
                    capacity=state["operation"].get("rollover_capacity_m3")
                    if capacity is not None:
                        frame=orientation_frame(reference_dimensions(reference),state["orientation"])
                        validate_rollover_capacity(state,frame,capacity)
                state["operation"]["enabled"]=enabled
            elif step == "operation":
                operation = validate_operation(changes["operation"],previous=state["operation"])
                baseline = parse_m3(operation["baseline_m3"])
                explicit = changes["confirm_baseline"]
                refresh = changes.get("refresh_baseline",False)
                if type(refresh) is not bool or (refresh and not explicit):
                    raise CalibrationError("Fresh manual baseline review requires explicit confirmation")
                if explicit:
                    frame = orientation_frame(reference_dimensions(reference), state["orientation"])
                    require_compatible_baseline(state, frame, baseline)
                old_confirmation = state["baseline_confirmed"]
                issue = baseline_issue(state, reference, baseline)
                state["baseline_confirmed"] = (True if explicit else
                                               old_confirmation and baseline == meter["baseline_ml"] and issue is None)
                if explicit:
                    state["baseline_invalidation_reason"] = None
                manual_changed = baseline != meter["baseline_ml"] or state["baseline_confirmed"] != old_confirmation or refresh
                if manual_changed:
                    record_manual_baseline(db, meter_id, baseline, state["baseline_confirmed"], issue)
                # A renewed baseline following any accepted observation must
                # require explicit continuity review before re-enabling.
                accepted = db.execute("SELECT 1 FROM last_accepted WHERE meter_id=?",(meter_id,)).fetchone() is not None
                if manual_changed and (accepted or not state["baseline_confirmed"]):
                    if changes["operation"].get("enabled") is True:
                        raise CalibrationError("Save the manual baseline with acquisition disabled before enabling")
                    operation["enabled"] = False
                if operation["rollover_capacity_m3"] is not None:
                    frame = orientation_frame(reference_dimensions(reference),state["orientation"])
                    validate_rollover_capacity(state,frame,operation["rollover_capacity_m3"])
                if operation["enabled"]:
                    self._require_acquisition(db,meter_id,state,reference,source_id,operation,baseline,was_enabled)
                state["operation"] = {key:value for key,value in operation.items() if key != "baseline_m3"}
            else:
                raise CalibrationError("Unknown configuration step")

            if geometry_changed and state["baseline_confirmed"]:
                issue = baseline_issue(state, reference, baseline)
                if issue is not None:
                    invalidate_baseline(db, meter_id, state, baseline, issue)

            if (geometry_changed or (step == "operation" and changes.get("refresh_baseline",False))
                    or before != encode_state(state) or name != meter["name"]
                    or source_id != meter["source_id"] or baseline != meter["baseline_ml"]):
                bump(state, geometry=geometry_changed)
                db.execute("UPDATE meters SET name=?, source_id=?, baseline_ml=? WHERE id=?",
                           (name,source_id,baseline,meter_id))
                save_state(db, meter_id, state)
            current = db.execute("SELECT * FROM meters WHERE id=?", (meter_id,)).fetchone()
            return configuration_record(db, current, state, reference)

    def confirm_configuration(self, meter_id, expected_revision, digest):
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            meter = db.execute("SELECT * FROM meters WHERE id=?", (meter_id,)).fetchone()
            if meter is None:
                return None
            state = load_state(db, meter_id)
            require_revision(state, expected_revision)
            reference = reference_meta(db, meter_id)
            if reference is None or reference["digest"] != digest:
                raise ConfigurationConflict("Reference changed; reload before confirming")
            frame = orientation_frame(reference_dimensions(reference), state["orientation"])
            validate_geometry(state["digits"],state["dials"],frame,complete=True)
            if state.get("static_anchors"):
                row=db.execute("SELECT image,digest,width,height FROM meter_references WHERE meter_id=?",(meter_id,)).fetchone()
                require_static_anchor_coverage(VerifiedJpeg(row["image"],row["digest"],row["width"],row["height"]),state["orientation"],state,state["static_anchors"])
            if (state["confirmed_geometry_revision"] != state["geometry_revision"]
                    or state["confirmed_reference_digest"] != digest
                    or state["confirmed_source_id"] != meter["source_id"]):
                state.update(confirmed_geometry_revision=state["geometry_revision"],
                             confirmed_reference_digest=digest, confirmed_source_id=meter["source_id"])
                bump(state)
                save_state(db, meter_id, state)
            return configuration_record(db, meter, state, reference)
