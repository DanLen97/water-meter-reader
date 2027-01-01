"""Transactional #8/#9 persistence seam, not a scheduler or publication adapter.

Volumes are exact integer millilitres; timestamps are actual UTC capture
milliseconds. Only a vetted consensus Decision may create an accepted event.
Manual baseline/resume is distinct. Config and accepted-state snapshots are
fenced again inside BEGIN IMMEDIATE immediately before mutation.
"""
from __future__ import annotations

from contextlib import nullcontext
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import time
import json
import re
import sqlite3
from typing import Callable, Mapping
from uuid import uuid4

from .configuration import configuration_record, load_state, reference_meta
from .calibration import format_m3
from .volume import parse_m3
from .consensus import (
    AcceptedReading, CompleteCandidate, Confirmed, Decision, Layout, Reason, Region, Snapshot, Status, Watermark,
)
from .images import VerifiedJpeg, verify_jpeg
from .digit_evidence import (CapturedDigitEvidence, MAX_FRAMES, MAX_SHEET_BYTES,
                             prepare_retained_frames, evidence_envelope, verified_sheet)
from .operational_identity import OperationalIdentity, V2_OPERATIONAL_POLICY,V2_CONTEXT_POLICY,V2_LAST_CENTER_POLICY,V2_ROLLER_POLICY,V2_BOOTSTRAP_POLICY, operational_layout_supported, approved_r3_identity, is_r3_primary_identity, parse_r3_identity, R3_PRIMARY_POLICY_ID, R3_SINGLE_POLICY_ID
from .digit_evidence import contextualize_retained_frames,label_last_center_frames,label_roller_frames,label_bootstrap_frames
from .physics_context import (Identity as ContextIdentity,Prior as ContextPrior,Context as PhysicsContext,
    operational_limits,context_proof,native_attempt,serialize_context,deserialize_context)
from .last_center import (LastCenterContext,last_center_proof,native_attempt as last_center_attempt,
    serialize_context as serialize_last_center,deserialize_context as deserialize_last_center)
from .consensus import Policy,evaluate_burst
from .roller_corroboration import RollerContext,roller_proof,native_attempt as roller_attempt,serialize_context as serialize_roller,deserialize_context as deserialize_roller
from .window_operational import roller_bounds
from .manual_bootstrap import BootstrapContext,bootstrap_proof,serialize_context as serialize_bootstrap,deserialize_context as deserialize_bootstrap
from .store import Store
from .volume import MAX_VOLUME_ML
from .attempt_timing import MAX_ATTEMPT_DURATION_MS, STAGES, normalize_stages

_MAX_MS = MAX_VOLUME_ML

_STAGE_COLUMNS = {stage: stage+"_duration_ms" for stage in STAGES}
_REASON = re.compile(r"[a-z0-9_]{1,64}\Z")
_EPOCH = datetime(1970,1,1,tzinfo=timezone.utc)


class ReadingConflict(ValueError):
    """Stale configuration/accepted state or manual review required."""


def _integer(value, low=0, high=MAX_VOLUME_ML):
    return type(value) is int and low <= value <= high


def _token(*values):
    return hashlib.sha256(json.dumps(values,separators=(",",":"),sort_keys=True,allow_nan=False).encode()).hexdigest()


def _utc_ms(value):
    try:
        dt=datetime.fromisoformat(value)
        if dt.tzinfo is None:
            raise ValueError
        delta=dt.astimezone(timezone.utc)-_EPOCH
        result=delta.days*86400000+delta.seconds*1000+delta.microseconds//1000
    except (ValueError,TypeError,OverflowError):
        raise ReadingConflict("Manual baseline timestamp is invalid") from None
    if not _integer(result):
        raise ReadingConflict("Manual baseline timestamp is invalid")
    return result


@dataclass(frozen=True)
class Retention:
    history_count: int = 1000
    attempt_count: int = 200
    diagnostic_count: int = 10
    diagnostic_total_bytes: int = 64*1024*1024

    def __post_init__(self):
        if not (_integer(self.history_count,1,10_000) and _integer(self.attempt_count,1,1000)
                and _integer(self.diagnostic_count,0,50)
                and _integer(self.diagnostic_total_bytes,0,128*1024*1024)):
            raise ValueError("Invalid retention limits")

    @classmethod
    def from_environment(cls, environment: Mapping[str,str]) -> Retention:
        """Trusted deployment limits; invalid settings fail startup closed."""
        defaults=cls()
        values={}
        for key,field in (
            ("WMR_HISTORY_COUNT","history_count"),
            ("WMR_ATTEMPT_COUNT","attempt_count"),
            ("WMR_DIAGNOSTIC_COUNT","diagnostic_count"),
            ("WMR_DIAGNOSTIC_TOTAL_BYTES","diagnostic_total_bytes"),
        ):
            value=environment.get(key)
            if value is None:
                values[field]=getattr(defaults,field)
            elif not re.fullmatch(r"[0-9]{1,9}",value):
                raise ValueError(f"Invalid retention setting: {key}")
            else:
                values[field]=int(value)
        return cls(**values)


@dataclass(frozen=True)
class OpticalDiagnosticHint:
    """Unqualified raw digits from exactly the paired observed window frame.

    This is deliberately separate from consensus, the confirmed baseline and
    accepted reading evidence. The store derives the number from fenced weights.
    """
    capture_id: str
    capture_sequence: int
    calibration_revision: str
    acquisition_revision: str
    original_digest: str
    overlay_digest: str
    digits: tuple[tuple[str,int], ...]


@dataclass(frozen=True)
class DiagnosticPair:
    original: VerifiedJpeg
    overlay: VerifiedJpeg
    optical_hint: OpticalDiagnosticHint | None = None
    digit_evidence: tuple[CapturedDigitEvidence,...] = ()


@dataclass(frozen=True)
class AcceptedEvent:
    observation_id: str
    meter_id: str
    raw_ml: int
    total_ml: int
    observed_at_ms: int
    calibration_revision: str
    acquisition_revision: str
    capture_sequence: int
    provenance: str | None = None
    accepted_digests: tuple[str,...] = ()


@dataclass(frozen=True)
class AttemptRecord:
    observation_id: str
    meter_id: str
    completed_at_ms: int
    status: str
    reason: str
    candidate_raw_ml: int | None
    quality_ppm: int | None
    consecutive_failures: int
    has_diagnostic: bool
    optical_hint_ml: int | None = None
    duration_ms: int | None = None
    model_score_ppm: int | None = None
    has_digit_evidence: bool = False
    camera_duration_ms: int | None = None
    preparation_duration_ms: int | None = None
    recognition_duration_ms: int | None = None


@dataclass(frozen=True)
class AttemptFence:
    observation_id: str
    generation: int
    source_revision: int
    reference_digest: str
    geometry_revision: int
    manual_event_id: int
    first_sequence: int
    last_sequence: int
    snapshot: Snapshot
    layout: Layout
    accepted_digests: tuple[str,...] = ()
    context_latest: ContextPrior | None = None
    context_anchor: ContextPrior | None = None
    clock_session: str | None = None
    bootstrap_identity: ContextIdentity | None = None
    bootstrap_start: tuple[int,int] | None = None

    def capture_id(self, sequence: int) -> str:
        if not _integer(sequence,self.first_sequence,self.last_sequence):
            raise ValueError("Capture sequence outside reserved attempt")
        return f"{self.observation_id}:{sequence}"


@dataclass(frozen=True)
class _Context:
    meter_id: str
    generation: int
    source_revision: int
    reference_digest: str
    geometry_revision: int
    manual_event_id: int
    manual_raw_ml: int
    manual_at_ms: int
    acquisition_revision: str
    layout: Layout
    frame_count: int
    max_ml_per_hour: int
    operational_layout: bool
    roller_geometry: tuple | None = None


def create_reading_tables(db):
    """Additive DDL; caller owns migration transaction and user_version."""
    statements=(
        """CREATE TABLE IF NOT EXISTS reading_state (
            meter_id TEXT PRIMARY KEY REFERENCES meters(id) ON DELETE CASCADE,
            calibration_revision TEXT NOT NULL, manual_event_id INTEGER NOT NULL,
            raw_ml INTEGER NOT NULL CHECK(raw_ml>=0), total_ml INTEGER NOT NULL CHECK(total_ml>=0),
            observed_at_ms INTEGER NOT NULL CHECK(observed_at_ms>=0),
            watermark_sequence INTEGER NOT NULL DEFAULT 0 CHECK(watermark_sequence>=0),
            watermark_at_ms INTEGER NOT NULL DEFAULT -1,
            reserved_sequence INTEGER NOT NULL DEFAULT 0 CHECK(reserved_sequence>=watermark_sequence),
            active_attempt_id TEXT, active_acquisition TEXT,
            consecutive_failures INTEGER NOT NULL DEFAULT 0 CHECK(consecutive_failures>=0))""",
        """CREATE TABLE IF NOT EXISTS accepted_history (
            observation_id TEXT PRIMARY KEY,
            meter_id TEXT NOT NULL REFERENCES meters(id) ON DELETE CASCADE,
            raw_ml INTEGER NOT NULL CHECK(raw_ml>=0), total_ml INTEGER NOT NULL CHECK(total_ml>=0),
            observed_at_ms INTEGER NOT NULL CHECK(observed_at_ms>=0),
            calibration_revision TEXT NOT NULL, acquisition_revision TEXT NOT NULL,
            capture_sequence INTEGER NOT NULL CHECK(capture_sequence>0),
            provenance TEXT CHECK(provenance IS NULL OR length(provenance)<=1024),
            accepted_digests TEXT CHECK(accepted_digests IS NULL OR length(accepted_digests)<=671),
            UNIQUE(meter_id,capture_sequence))""",
        """CREATE TABLE IF NOT EXISTS last_accepted (
            meter_id TEXT PRIMARY KEY REFERENCES meters(id) ON DELETE CASCADE,
            observation_id TEXT NOT NULL UNIQUE,
            raw_ml INTEGER NOT NULL CHECK(raw_ml>=0), total_ml INTEGER NOT NULL CHECK(total_ml>=0),
            observed_at_ms INTEGER NOT NULL CHECK(observed_at_ms>=0),
            calibration_revision TEXT NOT NULL, acquisition_revision TEXT NOT NULL,
            capture_sequence INTEGER NOT NULL CHECK(capture_sequence>0),
            provenance TEXT CHECK(provenance IS NULL OR length(provenance)<=1024),
            accepted_digests TEXT CHECK(accepted_digests IS NULL OR length(accepted_digests)<=671))""",
        """CREATE TABLE IF NOT EXISTS reading_attempts (
            observation_id TEXT PRIMARY KEY,
            meter_id TEXT NOT NULL REFERENCES meters(id) ON DELETE CASCADE,
            completed_at_ms INTEGER NOT NULL CHECK(completed_at_ms>=0),
            status TEXT NOT NULL CHECK(status IN ('accepted','rejected','provisional','failed')),
            reason TEXT NOT NULL CHECK(length(reason) BETWEEN 1 AND 64),
            candidate_raw_ml INTEGER CHECK(candidate_raw_ml>=0),
            quality_ppm INTEGER CHECK(quality_ppm BETWEEN 0 AND 1000000),
            consecutive_failures INTEGER NOT NULL CHECK(consecutive_failures>=0),
            duration_ms INTEGER CHECK(duration_ms IS NULL OR
                (typeof(duration_ms)='integer' AND duration_ms BETWEEN 0 AND 9007199254740991)),
            camera_duration_ms INTEGER CHECK(camera_duration_ms IS NULL OR
                (typeof(camera_duration_ms)='integer' AND camera_duration_ms BETWEEN 0 AND 9007199254740991)),
            preparation_duration_ms INTEGER CHECK(preparation_duration_ms IS NULL OR
                (typeof(preparation_duration_ms)='integer' AND preparation_duration_ms BETWEEN 0 AND 9007199254740991)),
            recognition_duration_ms INTEGER CHECK(recognition_duration_ms IS NULL OR
                (typeof(recognition_duration_ms)='integer' AND recognition_duration_ms BETWEEN 0 AND 9007199254740991)),
            model_score_ppm INTEGER CHECK(model_score_ppm IS NULL OR
                (typeof(model_score_ppm)='integer' AND model_score_ppm BETWEEN 900000 AND 1000000
                 AND status='accepted' AND quality_ppm IS NULL)))""",
        """CREATE TABLE IF NOT EXISTS reading_diagnostics (
            observation_id TEXT PRIMARY KEY REFERENCES reading_attempts(observation_id) ON DELETE CASCADE,
            original BLOB NOT NULL, overlay BLOB NOT NULL,
            size_bytes INTEGER NOT NULL CHECK(size_bytes=length(original)+length(overlay)),
            optical_hint_ml INTEGER CHECK(optical_hint_ml IS NULL OR
                (typeof(optical_hint_ml) = 'integer' AND optical_hint_ml >= 0)))""",
        """CREATE TABLE IF NOT EXISTS reading_resumes (
            id INTEGER PRIMARY KEY,
            meter_id TEXT NOT NULL REFERENCES meters(id) ON DELETE CASCADE,
            manual_event_id INTEGER NOT NULL, source_revision INTEGER NOT NULL,
            calibration_revision TEXT NOT NULL, previous_observation_id TEXT NOT NULL,
            raw_ml INTEGER NOT NULL, retained_total_ml INTEGER NOT NULL,
            observed_at_ms INTEGER NOT NULL)""",
        "CREATE INDEX IF NOT EXISTS accepted_by_meter ON accepted_history(meter_id,capture_sequence DESC)",
        "CREATE INDEX IF NOT EXISTS attempts_by_meter ON reading_attempts(meter_id,completed_at_ms DESC)",
        "CREATE INDEX IF NOT EXISTS resumes_by_meter ON reading_resumes(meter_id,id DESC)",
    )
    for statement in statements:
        db.execute(statement)
    create_digit_evidence_table(db)
    create_context_evidence_table(db)
    create_last_center_evidence_table(db)
    create_r3_primary_table(db)


def create_r3_primary_table(db):
    db.execute("""CREATE TABLE IF NOT EXISTS reading_r3_primary(
        observation_id TEXT PRIMARY KEY, meter_id TEXT NOT NULL REFERENCES meters(id) ON DELETE CASCADE,
        proof TEXT NOT NULL CHECK(length(proof) BETWEEN 1 AND 32768),
        proof_sha256 TEXT NOT NULL CHECK(length(proof_sha256)=64))""")
    db.execute("CREATE INDEX IF NOT EXISTS r3_primary_by_meter ON reading_r3_primary(meter_id)")


def _r3_saved(db,meter_id,observation_id):
    from .r3_primary import read_proof
    row=db.execute("SELECT proof,proof_sha256 FROM reading_r3_primary WHERE meter_id=? AND observation_id=?",
                   (meter_id,observation_id)).fetchone()
    if row is None or hashlib.sha256(row["proof"].encode()).hexdigest()!=row["proof_sha256"]:return None
    doc=read_proof(row["proof"])
    if doc is None or type(doc.get("current")) is not dict:return None
    identity=parse_r3_identity(doc["current"].get("identity"))
    if identity is None:return None
    if identity.policy_id==R3_SINGLE_POLICY_ID:
        return doc if set(doc)=={"current"} else None
    if set(doc)!={"current","previous"} or (doc["previous"] is not None and type(doc["previous"]) is not dict):return None
    return doc


def _previous_r3_digests(db,meter_id,event):
    """Keep replay protection across either R3 policy and policy rollback."""
    from .r3_primary import digests_of
    if event is None:return set()
    result=set(event.accepted_digests)
    identity=parse_r3_identity(event.provenance)
    if identity is not None:
        doc=_r3_saved(db,meter_id,event.observation_id)
        if doc is None or doc["current"]["identity"]!=event.provenance or digests_of(doc["current"])!=event.accepted_digests:return None
        if identity.policy_id==R3_PRIMARY_POLICY_ID:
            if doc["previous"] is None:return None
            result.update(digests_of(doc["previous"]))
    return result


def r3_event_valid(db,event,context,identity):
    """Publication re-derives the exact accepted, versioned R3 durable proof."""
    from .r3_primary import direct_decision,pair_decision,policy_for,digests_of,snapshot_of
    from .v3_shadow_r3 import geometry_fingerprint
    try:
        if event is None or not is_r3_primary_identity(identity) or event.provenance!=identity.serialized:return False
        doc=_r3_saved(db,context.meter_id,event.observation_id)
        if doc is None:return False
        current=doc["current"];snapshot=snapshot_of(current)
        meter=db.execute("SELECT * FROM meters WHERE id=?",(context.meter_id,)).fetchone()
        cfg=configuration_record(db,meter,load_state(db,context.meter_id),reference_meta(db,context.meter_id))
        if (current["observation_id"]!=event.observation_id or current["identity"]!=identity.serialized
                or current["geometry_fingerprint"]!=geometry_fingerprint(cfg)
                or current["reference_digest"]!=context.reference_digest
                or (current["generation"],current["source_revision"],current["geometry_revision"],current["manual_event_id"])!=
                   (context.generation,context.source_revision,context.geometry_revision,context.manual_event_id)
                or (snapshot.meter_id,snapshot.calibration_revision,snapshot.acquisition_revision)!=
                   (context.meter_id,context.layout.calibration_revision,context.acquisition_revision)
                or digests_of(current)!=event.accepted_digests):return False
        policy=policy_for(context.layout,context.max_ml_per_hour,context.frame_count,identity.policy_id)
        if identity.policy_id==R3_SINGLE_POLICY_ID:
            if (set(doc)!={"current"} or not _clock_session(current["clock_session"])
                    or any(f["capture_id"]!=f'{event.observation_id}:{f["optical"]["sequence"]}' for f in current["frames"])):return False
            decision=direct_decision(current,context.layout,policy,identity)
            # The direct proof also rechecks the exact durable clock marker
            # written transactionally with the accepted native observation.
            marker=db.execute("SELECT session,monotonic_ms FROM reading_context_clock WHERE observation_id=?",
                              (event.observation_id,)).fetchone()
            if (marker is None or marker["session"]!=current["clock_session"]
                    or marker["monotonic_ms"]!=current["frames"][-1]["monotonic_ms"]):return False
        else:
            if doc["previous"] is None:return False
            decision,used=pair_decision(current,doc["previous"],context.layout,policy,identity)
            if not used:return False
        if decision is None or decision.status!=Status.ACCEPTED:return False
        accepted=decision.accepted
        return (accepted.raw_ml,accepted.total_ml,accepted.observed_at_ms,accepted.capture_sequence)==(
                event.raw_ml,event.total_ml,event.observed_at_ms,event.capture_sequence)
    except (ValueError,TypeError,KeyError,AttributeError,OverflowError):return False


def create_last_center_evidence_table(db):
    """v10 -> v11; distinct proof, no existing row requalification."""
    db.execute("""CREATE TABLE IF NOT EXISTS reading_last_center_evidence(
        observation_id TEXT PRIMARY KEY, meter_id TEXT NOT NULL REFERENCES meters(id) ON DELETE CASCADE,
        proof TEXT NOT NULL CHECK(length(proof) BETWEEN 1 AND 32768),
        proof_sha256 TEXT NOT NULL CHECK(length(proof_sha256)=64),
        raw_score_ppm INTEGER NOT NULL CHECK(typeof(raw_score_ppm)='integer' AND raw_score_ppm BETWEEN 900000 AND 1000000),
        complete_last_score_ppm INTEGER NOT NULL CHECK(typeof(complete_last_score_ppm)='integer' AND complete_last_score_ppm BETWEEN 950000 AND 1000000),
        complete_capture_index INTEGER NOT NULL CHECK(typeof(complete_capture_index)='integer' AND complete_capture_index IN (0,1)))""")
    db.execute("CREATE INDEX IF NOT EXISTS last_center_by_meter ON reading_last_center_evidence(meter_id)")


def create_roller_evidence_table(db):
    """Additive bounded durable per-roller proof, no historical requalification."""
    db.execute("""CREATE TABLE IF NOT EXISTS reading_roller_evidence(
        observation_id TEXT PRIMARY KEY, meter_id TEXT NOT NULL REFERENCES meters(id) ON DELETE CASCADE,
        proof TEXT NOT NULL CHECK(length(proof) BETWEEN 1 AND 32768),
        proof_sha256 TEXT NOT NULL CHECK(length(proof_sha256)=64),
        raw_score_ppm INTEGER NOT NULL CHECK(typeof(raw_score_ppm)='integer' AND raw_score_ppm BETWEEN 500001 AND 1000000),
        last_score_ppm INTEGER NOT NULL CHECK(typeof(last_score_ppm)='integer' AND last_score_ppm BETWEEN 900000 AND 1000000),
        observation_index INTEGER NOT NULL CHECK(typeof(observation_index)='integer' AND observation_index IN (0,1)),
        sources TEXT NOT NULL CHECK(length(sources)=17))""")
    db.execute("CREATE INDEX IF NOT EXISTS roller_by_meter ON reading_roller_evidence(meter_id)")


def create_bootstrap_evidence_table(db):
    db.execute("""CREATE TABLE IF NOT EXISTS reading_bootstrap_evidence(
        observation_id TEXT PRIMARY KEY, meter_id TEXT UNIQUE NOT NULL REFERENCES meters(id) ON DELETE CASCADE,
        proof TEXT NOT NULL CHECK(length(proof) BETWEEN 1 AND 32768),
        proof_sha256 TEXT NOT NULL CHECK(length(proof_sha256)=64))""")


def create_context_evidence_table(db):
    """v9 -> v10; context survives optional diagnostic retention. No backfill."""
    db.execute("""CREATE TABLE IF NOT EXISTS reading_context_evidence(
        observation_id TEXT PRIMARY KEY, meter_id TEXT NOT NULL REFERENCES meters(id) ON DELETE CASCADE,
        proof TEXT NOT NULL CHECK(length(proof) BETWEEN 1 AND 32768),
        proof_sha256 TEXT NOT NULL CHECK(length(proof_sha256)=64),
        raw_score_ppm INTEGER NOT NULL CHECK(typeof(raw_score_ppm)='integer' AND raw_score_ppm BETWEEN 500001 AND 899999))""")
    db.execute("CREATE INDEX IF NOT EXISTS context_by_meter ON reading_context_evidence(meter_id)")
    db.execute("""CREATE TABLE IF NOT EXISTS reading_context_clock(
        observation_id TEXT PRIMARY KEY REFERENCES accepted_history(observation_id) ON DELETE CASCADE,
        session TEXT NOT NULL CHECK(length(session) BETWEEN 38 AND 60),
        monotonic_ms INTEGER NOT NULL CHECK(typeof(monotonic_ms)='integer' AND monotonic_ms>=0))""")


def create_v3_shadow_table(db):
    """Optional optical-only metadata, never a reading or a proof."""
    db.execute("""CREATE TABLE IF NOT EXISTS reading_v3_shadow(
        observation_id TEXT PRIMARY KEY REFERENCES reading_diagnostics(observation_id) ON DELETE CASCADE,
        metadata TEXT NOT NULL CHECK(typeof(metadata)='text' AND length(CAST(metadata AS BLOB)) BETWEEN 1 AND 16384))""")


def create_r3_sheet_table(db):
    """Optional, bounded aligned visual crops; cascade with V3 diagnostics."""
    db.execute("""CREATE TABLE IF NOT EXISTS reading_r3_sheets(
        observation_id TEXT NOT NULL REFERENCES reading_v3_shadow(observation_id) ON DELETE CASCADE,
        frame_index INTEGER NOT NULL CHECK(typeof(frame_index)='integer' AND frame_index BETWEEN 0 AND 9),
        capture_digest TEXT NOT NULL CHECK(length(capture_digest)=64),
        sheet BLOB NOT NULL CHECK(typeof(sheet)='blob' AND length(sheet) BETWEEN 1 AND 65536),
        size_bytes INTEGER NOT NULL CHECK(size_bytes=length(sheet)+64),
        PRIMARY KEY(observation_id,frame_index))""")


def create_r3_pipeline_table(db):
    """One compact optional diagnostic preview per exact R3 acquisition frame."""
    db.execute("""CREATE TABLE IF NOT EXISTS reading_r3_pipeline(
        observation_id TEXT NOT NULL REFERENCES reading_v3_shadow(observation_id) ON DELETE CASCADE,
        frame_index INTEGER NOT NULL CHECK(typeof(frame_index)='integer' AND frame_index BETWEEN 0 AND 1),
        metadata TEXT NOT NULL CHECK(typeof(metadata)='text' AND length(CAST(metadata AS BLOB)) BETWEEN 1 AND 4096),
        image BLOB NOT NULL CHECK(typeof(image)='blob' AND length(image) BETWEEN 1 AND 262144),
        size_bytes INTEGER NOT NULL CHECK(size_bytes=length(CAST(metadata AS BLOB))+length(image)),
        PRIMARY KEY(observation_id,frame_index))""")


def create_fallback_pilot_table(db):
    """Diagnostic-only retention follows the existing shadow row's lifetime."""
    db.execute("""CREATE TABLE IF NOT EXISTS reading_fallback_pilot(
        observation_id TEXT PRIMARY KEY REFERENCES reading_v3_shadow(observation_id) ON DELETE CASCADE,
        metadata TEXT NOT NULL CHECK(typeof(metadata)='text' AND length(CAST(metadata AS BLOB)) BETWEEN 1 AND 16384))""")


def create_digit_evidence_table(db):
    """v8 -> v9: attach bounded frame metadata/sheets to retained diagnostics.

    A row cannot outlive its existing diagnostic pair. No backfill or new
    independent retention budget is created.
    """
    db.execute("""CREATE TABLE IF NOT EXISTS reading_digit_evidence(
        observation_id TEXT NOT NULL REFERENCES reading_diagnostics(observation_id) ON DELETE CASCADE,
        frame_index INTEGER NOT NULL CHECK(typeof(frame_index)='integer' AND frame_index BETWEEN 0 AND 9),
        metadata TEXT NOT NULL CHECK(typeof(metadata)='text' AND length(CAST(metadata AS BLOB)) BETWEEN 1 AND 8192),
        sheet BLOB CHECK(sheet IS NULL OR (typeof(sheet)='blob' AND length(sheet) BETWEEN 1 AND 65536)),
        size_bytes INTEGER NOT NULL CHECK(size_bytes=length(CAST(metadata AS BLOB))+COALESCE(length(sheet),0)),
        PRIMARY KEY(observation_id,frame_index))""")


def migrate_optical_hints(db):
    """v5 -> v6: add nullable metadata to retained pairs, never infer old values."""
    columns={row[1] for row in db.execute("PRAGMA table_info(reading_diagnostics)")}
    if "optical_hint_ml" not in columns:
        db.execute("""ALTER TABLE reading_diagnostics ADD COLUMN optical_hint_ml INTEGER
                      CHECK(optical_hint_ml IS NULL OR
                            (typeof(optical_hint_ml) = 'integer' AND optical_hint_ml >= 0))""")


def migrate_operational_provenance(db):
    """v6 -> v7: nullable accepted-event identity and last burst, no backfill."""
    for table in ("accepted_history","last_accepted"):
        columns={row[1] for row in db.execute(f"PRAGMA table_info({table})")}
        if "provenance" not in columns:
            db.execute(f"ALTER TABLE {table} ADD COLUMN provenance TEXT CHECK(provenance IS NULL OR length(provenance)<=1024)")
        if "accepted_digests" not in columns:
            db.execute(f"ALTER TABLE {table} ADD COLUMN accepted_digests TEXT CHECK(accepted_digests IS NULL OR length(accepted_digests)<=671)")


def migrate_attempt_metadata(db):
    """v7 -> v8: nullable observational metadata; never infer older attempts."""
    columns={row[1] for row in db.execute("PRAGMA table_info(reading_attempts)")}
    if "duration_ms" not in columns:
        db.execute("""ALTER TABLE reading_attempts ADD COLUMN duration_ms INTEGER
                   CHECK(duration_ms IS NULL OR
                         (typeof(duration_ms)='integer' AND duration_ms BETWEEN 0 AND 9007199254740991))""")
    if "model_score_ppm" not in columns:
        db.execute("""ALTER TABLE reading_attempts ADD COLUMN model_score_ppm INTEGER
                   CHECK(model_score_ppm IS NULL OR
                         (typeof(model_score_ppm)='integer' AND model_score_ppm BETWEEN 900000 AND 1000000
                          AND status='accepted' AND quality_ppm IS NULL))""")


def migrate_attempt_stage_timings(db):
    """v14 -> v15: optional measured stage time, never backfill history."""
    columns={row[1] for row in db.execute("PRAGMA table_info(reading_attempts)")}
    for name in _STAGE_COLUMNS.values():
        if name not in columns:
            # The column names come only from the fixed internal vocabulary.
            db.execute(f"""ALTER TABLE reading_attempts ADD COLUMN {name} INTEGER
                       CHECK({name} IS NULL OR
                             (typeof({name})='integer' AND {name} BETWEEN 0 AND 9007199254740991))""")


def _optical_hint_value(hint, fence, original, overlay):
    """Derive an exact non-consensus display hint or abstain on any mismatch."""
    if (not isinstance(hint,OpticalDiagnosticHint)
            or not _integer(hint.capture_sequence,fence.last_sequence,fence.last_sequence)
            or hint.capture_id!=fence.capture_id(hint.capture_sequence)
            or hint.calibration_revision!=fence.snapshot.calibration_revision
            or hint.acquisition_revision!=fence.snapshot.acquisition_revision
            or hint.original_digest!=original.digest or hint.overlay_digest!=overlay.digest
            or not isinstance(hint.digits,tuple) or len(hint.digits)!=len(fence.layout.regions)
            or not fence.layout.regions or any(r.kind!="roller" for r in fence.layout.regions)):
        return None
    total=0
    for region,raw in zip(fence.layout.regions,hint.digits):
        if (not isinstance(raw,tuple) or len(raw)!=2 or type(raw[0]) is not str or raw[0]!=region.id
                or not _integer(raw[1],0,9)):
            return None
        total+=region.weight_ml*raw[1]
    if (not _integer(total,0,fence.layout.maximum_raw_ml) or total%fence.layout.resolution_ml
            or parse_m3(format_m3(total))!=total):
        return None
    return total


def _calibration_identity(meter_id,source_id,state,reference):
    return _token(meter_id,source_id,state["geometry_revision"],reference["digest"],
                  state["orientation"],state["digits"],state["dials"],
                  *([state["static_anchors"]] if state.get("static_anchors") else []))


def requires_resume(db,meter_id,state,reference,source_id):
    row=_state(db,meter_id)
    if _last(db,meter_id) is None:
        return False
    if row is None:
        # Corrupt/incomplete durable state must never fabricate a new
        # starting baseline over existing accepted history.
        return True
    manual=db.execute("SELECT id,confirmed FROM manual_baseline_events WHERE meter_id=? ORDER BY id DESC LIMIT 1",
                      (meter_id,)).fetchone()
    return (reference is None or source_id is None or manual is None or manual["confirmed"]!=1
            or not state["baseline_confirmed"]
            or row["manual_event_id"]!=manual["id"]
            or row["calibration_revision"]!=_calibration_identity(meter_id,source_id,state,reference))


def _context(db,meter_id,generation,capacity_ml=None,*,require_enabled=True):
    meter=db.execute("SELECT * FROM meters WHERE id=?",(meter_id,)).fetchone()
    if meter is None:
        raise ReadingConflict("Unknown meter")
    state=load_state(db,meter_id)
    reference=reference_meta(db,meter_id)
    config=configuration_record(db,meter,state,reference)
    if (not _integer(generation) or config["revision"]!=generation
            or config["calibration_status"]!="confirmed"
            or config["operation"]["baseline_confirmed"] is not True
            or (require_enabled and config["operation"]["enabled"] is not True)
            or config["source_id"] is None or config["source_revision"] is None
            or reference is None or config["resolution_ml"] is None):
        raise ReadingConflict("Current source, calibration and confirmed manual baseline are required")
    manual=db.execute("SELECT * FROM manual_baseline_events WHERE meter_id=? ORDER BY id DESC LIMIT 1",
                      (meter_id,)).fetchone()
    if manual is None or manual["confirmed"]!=1 or manual["baseline_ml"]!=meter["baseline_ml"]:
        raise ReadingConflict("Explicit confirmed manual baseline required")
    calibration=_calibration_identity(meter_id,config["source_id"],state,reference)
    configured_capacity=parse_m3(config["operation"]["rollover_capacity_m3"])
    if capacity_ml is not None and (type(capacity_ml) is not int or capacity_ml!=configured_capacity):
        raise ReadingConflict("Rollover capacity does not match explicit persisted configuration")
    capacity_ml=configured_capacity
    try:
        layout=Layout(calibration,int(config["resolution_ml"]),
                tuple(Region(region["id"],10**(region["exponent"]+6),kind)
                      for kind,regions in (("roller",config["digits"]),("dial",config["dials"])) for region in regions),
                capacity_ml)
    except (TypeError,ValueError):
        raise ReadingConflict("Unsupported reading layout or rollover capacity") from None
    max_flow=parse_m3(config["operation"]["max_rate_m3_per_hour"])
    if not _integer(max_flow,1):
        raise ReadingConflict("Explicit maximum flow required")
    acquisition=_token(calibration,generation,config["source_revision"],manual["id"],
                       config["operation"],capacity_ml)
    return _Context(meter_id,generation,config["source_revision"],reference["digest"],
                    config["geometry_revision"],manual["id"],manual["baseline_ml"],
                    _utc_ms(manual["recorded_at"]),acquisition,layout,
                    config["operation"]["frames_per_attempt"],max_flow,operational_layout_supported(config),roller_bounds(config))


def _state(db,meter_id):
    return db.execute("SELECT * FROM reading_state WHERE meter_id=?",(meter_id,)).fetchone()


def _snapshot(context,row):
    return Snapshot(context.meter_id,context.layout.calibration_revision,context.acquisition_revision,
                    Confirmed(row["raw_ml"],row["total_ml"],row["observed_at_ms"]),
                    Watermark(row["watermark_sequence"],row["watermark_at_ms"]))


def _valid_digests(digests, count=None):
    return (type(digests) is tuple and 2<=len(digests)<=10
            and (count is None or len(digests)==count)
            and all(type(d) is str and re.fullmatch(r"[a-f0-9]{64}",d) for d in digests)
            and len(set(digests))==len(digests))


def _digest_tuple(encoded):
    if type(encoded) is not str or len(encoded)>671:
        return ()
    try:
        values=json.loads(encoded)
    except (ValueError,TypeError):
        return ()
    if type(values) is not list:
        return ()
    result=tuple(values)
    return result if _valid_digests(result) and json.dumps(result,separators=(",",":"))==encoded else ()


def _event(row):
    if row is None:return None
    values={field:row[field] for field in AcceptedEvent.__dataclass_fields__}
    values["accepted_digests"]=_digest_tuple(values["accepted_digests"])
    return AcceptedEvent(**values)


def _last(db,meter_id):
    return _event(db.execute("SELECT * FROM last_accepted WHERE meter_id=?",(meter_id,)).fetchone())


def _physics_identity(context):
    return ContextIdentity(context.meter_id,str(context.source_revision),
        context.layout.calibration_revision,context.acquisition_revision,
        str(context.manual_event_id),str(context.generation))


def _physics_prior(event,context,monotonic_ms=None):
    if (event is None or event.meter_id!=context.meter_id or
            event.calibration_revision!=context.layout.calibration_revision or
            event.acquisition_revision!=context.acquisition_revision or
            event.provenance not in (V2_OPERATIONAL_POLICY.serialized,V2_CONTEXT_POLICY.serialized)
            or not _valid_digests(event.accepted_digests,context.frame_count)):
        return None
    return ContextPrior(_physics_identity(context),event.observation_id,event.raw_ml,event.total_ml,
        event.observed_at_ms,event.capture_sequence,
        V2_OPERATIONAL_POLICY.policy_id if event.provenance==V2_OPERATIONAL_POLICY.serialized else V2_CONTEXT_POLICY.policy_id,
        event.accepted_digests,monotonic_ms)


def context_event_valid(db,event,context):
    """Publication and next-anchor eligibility revalidate canonical bound proof."""
    if event is None or event.provenance!=V2_CONTEXT_POLICY.serialized:return False
    stored=db.execute("SELECT proof,proof_sha256,raw_score_ppm FROM reading_context_evidence WHERE meter_id=? AND observation_id=?",
                      (event.meter_id,event.observation_id)).fetchone()
    if stored is None or type(stored["proof"]) is not str or hashlib.sha256(stored["proof"].encode()).hexdigest()!=stored["proof_sha256"]:return False
    evidence=deserialize_context(stored["proof"])
    marker=db.execute("SELECT session,monotonic_ms FROM reading_context_clock WHERE observation_id=?",(event.observation_id,)).fetchone()
    if (evidence is None or marker is None or marker["session"]!=evidence.clock_session
            or marker["monotonic_ms"]!=evidence.frames[-1].monotonic_ms
            or not _clock_session(evidence.clock_session)):return False
    if evidence.identity!=_physics_identity(context) or evidence.limits!=operational_limits(
            context.layout,context.frame_count,context.max_ml_per_hour):return False
    proof=context_proof(evidence)
    last=evidence.frames[-1]
    if (proof.raw_ml!=event.raw_ml or evidence.latest.total_ml+event.raw_ml-evidence.latest.raw_ml!=event.total_ml
            or last.time_ms!=event.observed_at_ms or last.sequence!=event.capture_sequence
            or tuple(f.digest for f in evidence.frames)!=event.accepted_digests
            or any(f.capture_id!=f"{event.observation_id}:{f.sequence}" for f in evidence.frames)
            or tuple(f.sequence for f in evidence.frames)!=tuple(range(event.capture_sequence-context.frame_count+1,event.capture_sequence+1))
            or stored["raw_score_ppm"]!=min(d.raw_score_ppm for f in evidence.frames for d in f.digits)):
        return False
    # If retained historical events exist, require exact equality to the
    # already transaction-validated embedded history references. Retention
    # can remove old rows, but never silently renew the independent anchor.
    for prior in (evidence.anchor,evidence.latest):
        row=db.execute("SELECT * FROM accepted_history WHERE meter_id=? AND observation_id=?",
                       (event.meter_id,prior.observation_id)).fetchone()
        if row is not None:
            marker=db.execute("SELECT session,monotonic_ms FROM reading_context_clock WHERE observation_id=?",(prior.observation_id,)).fetchone()
            if marker is None or marker["session"]!=evidence.clock_session or _physics_prior(_event(row),context,marker["monotonic_ms"])!=prior:return False
    return True


def _clock_session(value):
    return type(value) is str and re.fullmatch(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}:[0-9]{1,19}",value) is not None


def _cross_session_pilot_prior(db,context,state,fence):
    """Exact persisted independent V2 event, explicitly NOT a current-clock prior.

    Never used by native reading or MQTT code. A former session's monotonic
    sample is checked for provenance but deliberately never returned.
    """
    if not _clock_session(fence.clock_session) or not context.operational_layout or context.layout.capacity_ml is not None:
        return None
    latest=_last(db,context.meter_id)
    if (latest is None or latest.provenance!=V2_OPERATIONAL_POLICY.serialized
            or (latest.raw_ml,latest.total_ml,latest.observed_at_ms)!=(state["raw_ml"],state["total_ml"],state["observed_at_ms"])
            or _snapshot(context,state).confirmed!=fence.snapshot.confirmed
            or latest.accepted_digests!=fence.accepted_digests
            or _event(db.execute("SELECT * FROM accepted_history WHERE meter_id=? AND observation_id=?",
                (context.meter_id,latest.observation_id)).fetchone())!=latest):
        return None
    prior=_physics_prior(latest,context)
    marker=db.execute("SELECT session,monotonic_ms FROM reading_context_clock WHERE observation_id=?",
                      (latest.observation_id,)).fetchone()
    if (prior is None or marker is None or not _clock_session(marker["session"])
            or marker["session"]==fence.clock_session or not _integer(marker["monotonic_ms"])
            or prior.monotonic_ms is not None or prior.sequence>fence.snapshot.watermark.sequence
            or prior.time_ms>fence.snapshot.watermark.observed_at_ms):
        return None
    return prior,marker["session"]


def _physics_priors(db,context,row,clock_session):
    if not _clock_session(clock_session):return None,None
    latest=_last(db,context.meter_id)
    prior=_physics_prior(latest,context)
    if (prior is None or not context.operational_layout or context.layout.capacity_ml is not None
            or (prior.raw_ml,prior.total_ml,prior.time_ms)!=(row["raw_ml"],row["total_ml"],row["observed_at_ms"])
            or _event(db.execute("SELECT * FROM accepted_history WHERE meter_id=? AND observation_id=?",
                (context.meter_id,latest.observation_id)).fetchone())!=latest
            or (latest.provenance==V2_CONTEXT_POLICY.serialized and not context_event_valid(db,latest,context))):
        return None,None
    anchor=_event(db.execute("""SELECT * FROM accepted_history WHERE meter_id=? AND calibration_revision=?
        AND acquisition_revision=? AND provenance=? AND capture_sequence<=?
        ORDER BY capture_sequence DESC LIMIT 1""",(context.meter_id,context.layout.calibration_revision,
        context.acquisition_revision,V2_OPERATIONAL_POLICY.serialized,latest.capture_sequence)).fetchone())
    independent=_physics_prior(anchor,context)
    if independent is None:return None,None
    marked=[]
    for event in (latest,anchor):
        mark=db.execute("SELECT session,monotonic_ms FROM reading_context_clock WHERE observation_id=?",(event.observation_id,)).fetchone()
        if mark is None or mark["session"]!=clock_session or not _integer(mark["monotonic_ms"]):return None,None
        marked.append(_physics_prior(event,context,mark["monotonic_ms"]))
    return tuple(marked)


def _verify_context(db,fence,context,row,decision,evidence,completed,digests):
    """Independently rederive the native decision from the bound original evidence."""
    latest,anchor=_physics_priors(db,context,row,fence.clock_session)
    if (type(evidence) is not PhysicsContext or latest is None or anchor is None
            or latest!=fence.context_latest or anchor!=fence.context_anchor
            or evidence.latest!=latest or evidence.anchor!=anchor or evidence.identity!=_physics_identity(context)
            or evidence.clock_session!=fence.clock_session
            or evidence.limits!=operational_limits(context.layout,context.frame_count,context.max_ml_per_hour)
            or evidence.completed_ms!=completed or context_proof(evidence) is None
            or tuple(f.digest for f in evidence.frames)!=digests
            or tuple(f.sequence for f in evidence.frames)!=tuple(range(fence.first_sequence,fence.last_sequence+1))
            or any(f.capture_id!=fence.capture_id(f.sequence) for f in evidence.frames)):
        return False
    p=evidence.limits
    policy=Policy(p.max_ml_per_hour,p.frame_count,900_000,900_000,p.min_spacing_ms,p.max_span_ms,p.max_age_ms,
        p.long_gap_ms,min(MAX_VOLUME_ML,max(1,p.resolution_ml*10)),300_000,
        min(MAX_VOLUME_ML,max(1,p.resolution_ml*2)),V2_CONTEXT_POLICY.policy_id)
    return (decision is not None and decision.status==Status.ACCEPTED
            and evaluate_burst(fence.snapshot,fence.layout,native_attempt(evidence,fence.layout),policy,
                               physics_context=evidence)==decision)


def _verify_last_center(db,fence,context,row,decision,evidence,completed,digests):
    """Derive exact candidate/accepted time from durable independent prior and original frames."""
    latest,anchor=_physics_priors(db,context,row,fence.clock_session)
    if (type(evidence) is not LastCenterContext or latest is None or latest!=anchor
            or latest!=fence.context_latest or anchor!=fence.context_anchor
            or latest.policy_id!=V2_OPERATIONAL_POLICY.policy_id or evidence.prior!=latest
            or evidence.identity!=_physics_identity(context) or evidence.clock_session!=fence.clock_session
            or evidence.limits!=operational_limits(context.layout,context.frame_count,context.max_ml_per_hour)
            or evidence.completed_ms!=completed):
        return None
    proof=last_center_proof(evidence)
    if (proof is None or tuple(f.digest for f in evidence.frames)!=digests
            or tuple(f.sequence for f in evidence.frames)!=tuple(range(fence.first_sequence,fence.last_sequence+1))
            or any(f.capture_id!=fence.capture_id(f.sequence) for f in evidence.frames)):
        return None
    p=evidence.limits
    policy=Policy(p.max_ml_per_hour,p.frame_count,900_000,900_000,p.min_spacing_ms,p.max_span_ms,p.max_age_ms,
        p.long_gap_ms,min(MAX_VOLUME_ML,max(1,p.resolution_ml*10)),300_000,
        min(MAX_VOLUME_ML,max(1,p.resolution_ml*2)),V2_LAST_CENTER_POLICY.policy_id)
    if (not isinstance(decision,Decision) or decision.status!=Status.ACCEPTED or
            evaluate_burst(fence.snapshot,fence.layout,last_center_attempt(evidence,fence.layout),policy,
                           last_center_context=evidence)!=decision):return None
    return proof


def last_center_event_valid(db,event,context):
    """Revalidate the original bounded accepted proof for current publication or detail."""
    if (event is None or event.provenance!=V2_LAST_CENTER_POLICY.serialized
            or event.meter_id!=context.meter_id or event.calibration_revision!=context.layout.calibration_revision
            or event.acquisition_revision!=context.acquisition_revision or not _valid_digests(event.accepted_digests,2)):
        return False
    stored=db.execute("""SELECT proof,proof_sha256,raw_score_ppm,complete_last_score_ppm,complete_capture_index
        FROM reading_last_center_evidence WHERE meter_id=? AND observation_id=?""",(event.meter_id,event.observation_id)).fetchone()
    if stored is None or type(stored["proof"]) is not str or hashlib.sha256(stored["proof"].encode()).hexdigest()!=stored["proof_sha256"]:
        return False
    evidence=deserialize_last_center(stored["proof"])
    if (evidence is None or evidence.identity!=_physics_identity(context) or not _clock_session(evidence.clock_session)
            or evidence.limits!=operational_limits(context.layout,context.frame_count,context.max_ml_per_hour)):
        return False
    proof=last_center_proof(evidence)
    full=evidence.frames[proof.complete_index]
    marker=db.execute("SELECT session,monotonic_ms FROM reading_context_clock WHERE observation_id=?",(event.observation_id,)).fetchone()
    if (marker is None or marker["session"]!=evidence.clock_session or marker["monotonic_ms"]!=full.monotonic_ms
            or proof.raw_ml!=event.raw_ml or evidence.prior.total_ml+event.raw_ml-evidence.prior.raw_ml!=event.total_ml
            or (full.time_ms,full.sequence)!=(event.observed_at_ms,event.capture_sequence)
            or tuple(f.digest for f in evidence.frames)!=event.accepted_digests
            or tuple(f.sequence for f in evidence.frames)!=tuple(range(full.sequence-proof.complete_index,full.sequence-proof.complete_index+2))
            or any(f.capture_id!=f"{event.observation_id}:{f.sequence}" for f in evidence.frames)
            or (stored["raw_score_ppm"],stored["complete_last_score_ppm"],stored["complete_capture_index"])!=
               (proof.minimum_raw_score_ppm,proof.complete_last_score_ppm,proof.complete_index)):
        return False
    prior=evidence.prior
    row=db.execute("SELECT * FROM accepted_history WHERE meter_id=? AND observation_id=?",
                   (event.meter_id,prior.observation_id)).fetchone()
    if row is not None:
        mark=db.execute("SELECT session,monotonic_ms FROM reading_context_clock WHERE observation_id=?",(prior.observation_id,)).fetchone()
        if mark is None or mark["session"]!=evidence.clock_session or _physics_prior(_event(row),context,mark["monotonic_ms"])!=prior:
            return False
    return True


def _verify_roller(db,fence,context,row,decision,evidence,completed,digests):
    latest,anchor=_physics_priors(db,context,row,fence.clock_session)
    if (type(evidence) is not RollerContext or latest is None or latest!=anchor
            or latest!=fence.context_latest or anchor!=fence.context_anchor or latest.policy_id!=V2_OPERATIONAL_POLICY.policy_id
            or evidence.prior!=latest or evidence.identity!=_physics_identity(context) or evidence.clock_session!=fence.clock_session
            or evidence.limits!=operational_limits(context.layout,context.frame_count,context.max_ml_per_hour)
            or evidence.completed_ms!=completed or evidence.bounds!=context.roller_geometry):
        return None
    proof=roller_proof(evidence)
    if (proof is None or tuple(f.digest for f in evidence.frames)!=digests
            or tuple(f.sequence for f in evidence.frames)!=tuple(range(fence.first_sequence,fence.last_sequence+1))
            or any(f.capture_id!=fence.capture_id(f.sequence) for f in evidence.frames)):
        return None
    p=evidence.limits
    policy=Policy(p.max_ml_per_hour,p.frame_count,900_000,900_000,p.min_spacing_ms,p.max_span_ms,p.max_age_ms,
        p.long_gap_ms,min(MAX_VOLUME_ML,max(1,p.resolution_ml*10)),300_000,
        min(MAX_VOLUME_ML,max(1,p.resolution_ml*2)),V2_ROLLER_POLICY.policy_id)
    if (not isinstance(decision,Decision) or decision.status!=Status.ACCEPTED or
            evaluate_burst(fence.snapshot,fence.layout,roller_attempt(evidence,fence.layout),policy,roller_context=evidence)!=decision):
        return None
    return proof


def roller_event_valid(db,event,context):
    if (event is None or event.provenance!=V2_ROLLER_POLICY.serialized
            or event.meter_id!=context.meter_id or event.calibration_revision!=context.layout.calibration_revision
            or event.acquisition_revision!=context.acquisition_revision or not _valid_digests(event.accepted_digests,2)):
        return False
    stored=db.execute("""SELECT proof,proof_sha256,raw_score_ppm,last_score_ppm,observation_index,sources
        FROM reading_roller_evidence WHERE meter_id=? AND observation_id=?""",(event.meter_id,event.observation_id)).fetchone()
    if stored is None or type(stored["proof"]) is not str or hashlib.sha256(stored["proof"].encode()).hexdigest()!=stored["proof_sha256"]:
        return False
    evidence=deserialize_roller(stored["proof"])
    if (evidence is None or evidence.identity!=_physics_identity(context) or not _clock_session(evidence.clock_session)
            or evidence.limits!=operational_limits(context.layout,context.frame_count,context.max_ml_per_hour)
            or evidence.bounds!=context.roller_geometry):
        return False
    proof=roller_proof(evidence)
    selected=evidence.frames[proof.observation_index]
    marker=db.execute("SELECT session,monotonic_ms FROM reading_context_clock WHERE observation_id=?",(event.observation_id,)).fetchone()
    if (marker is None or marker["session"]!=evidence.clock_session or marker["monotonic_ms"]!=selected.monotonic_ms
            or proof.raw_ml!=event.raw_ml or evidence.prior.total_ml+event.raw_ml-evidence.prior.raw_ml!=event.total_ml
            or (selected.time_ms,selected.sequence)!=(event.observed_at_ms,event.capture_sequence)
            or tuple(f.digest for f in evidence.frames)!=event.accepted_digests
            or tuple(f.sequence for f in evidence.frames)!=tuple(range(selected.sequence-proof.observation_index,selected.sequence-proof.observation_index+2))
            or any(f.capture_id!=f"{event.observation_id}:{f.sequence}" for f in evidence.frames)
            or (stored["raw_score_ppm"],stored["last_score_ppm"],stored["observation_index"],stored["sources"])!=
               (proof.minimum_raw_score_ppm,proof.last_score_ppm,proof.observation_index,json.dumps(proof.sources,separators=(",",":")))):
        return False
    prior=evidence.prior
    row=db.execute("SELECT * FROM accepted_history WHERE meter_id=? AND observation_id=?",(event.meter_id,prior.observation_id)).fetchone()
    if row is not None:
        mark=db.execute("SELECT session,monotonic_ms FROM reading_context_clock WHERE observation_id=?",(prior.observation_id,)).fetchone()
        if mark is None or mark["session"]!=evidence.clock_session or _physics_prior(_event(row),context,mark["monotonic_ms"])!=prior:
            return False
    return True


def _bootstrap_identity(db,context,row):
    if (row is None or not context.operational_layout or context.frame_count!=2 or context.layout.capacity_ml is not None
            or (row["raw_ml"],row["total_ml"],row["observed_at_ms"])!=(context.manual_raw_ml,context.manual_raw_ml,context.manual_at_ms)
            or _last(db,context.meter_id) is not None
            or db.execute("SELECT 1 FROM accepted_history WHERE meter_id=? LIMIT 1",(context.meter_id,)).fetchone()
            or db.execute("SELECT 1 FROM reading_bootstrap_evidence WHERE meter_id=?",(context.meter_id,)).fetchone()):
        return None
    return _physics_identity(context)


def _verify_bootstrap(db,fence,context,row,decision,evidence,completed,digests):
    identity=_bootstrap_identity(db,context,row)
    if (identity is None or identity!=fence.bootstrap_identity or type(evidence) is not BootstrapContext or evidence.identity!=identity
            or evidence.clock_session!=fence.clock_session or evidence.bounds!=context.roller_geometry
            or (evidence.started_ms,evidence.started_mono_ms)!=fence.bootstrap_start
            or (evidence.baseline_ml,evidence.baseline_ms)!=(context.manual_raw_ml,context.manual_at_ms)
            or evidence.limits!=operational_limits(context.layout,context.frame_count,context.max_ml_per_hour)
            or evidence.completed_ms!=completed):
        return None
    proof=bootstrap_proof(evidence)
    if (proof is None or tuple(f.digest for f in evidence.frames)!=digests
            or tuple(f.sequence for f in evidence.frames)!=tuple(range(fence.first_sequence,fence.last_sequence+1))
            or any(f.capture_id!=fence.capture_id(f.sequence) for f in evidence.frames)):return None
    p=evidence.limits
    policy=Policy(p.max_ml_per_hour,p.frame_count,900000,900000,p.min_spacing_ms,p.max_span_ms,p.max_age_ms,
        p.long_gap_ms,min(MAX_VOLUME_ML,max(1,p.resolution_ml*10)),300000,min(MAX_VOLUME_ML,max(1,p.resolution_ml*2)),V2_BOOTSTRAP_POLICY.policy_id)
    if (not isinstance(decision,Decision) or decision.status!=Status.ACCEPTED or
            evaluate_burst(fence.snapshot,fence.layout,roller_attempt(evidence,fence.layout),policy,bootstrap_context=evidence)!=decision):return None
    return proof


def _check_bound(fence,context,row):
    return (row is not None and row["active_attempt_id"]==fence.observation_id
            and row["active_acquisition"]==context.acquisition_revision
            and row["reserved_sequence"]==fence.last_sequence
            and fence.first_sequence==fence.last_sequence-context.frame_count+1
            and fence.generation==context.generation and fence.reference_digest==context.reference_digest
            and fence.source_revision==context.source_revision and fence.geometry_revision==context.geometry_revision
            and fence.manual_event_id==context.manual_event_id and fence.layout==context.layout
            and _snapshot(context,row)==fence.snapshot)


def _decision_fields(fence,context,decision,completed_at_ms,failed_reason,provenance=None):
    old=fence.snapshot.watermark
    if decision is None:
        if not isinstance(failed_reason,str) or not _REASON.fullmatch(failed_reason):
            raise ValueError("Failed attempt needs a safe reason code")
        return "failed",failed_reason,old,None,None,None
    if (not isinstance(decision,Decision) or not isinstance(decision.status,Status)
            or not isinstance(decision.reason,Reason) or not isinstance(decision.watermark,Watermark)
            or not isinstance(decision.candidates,tuple) or len(decision.candidates)>context.frame_count):
        raise ValueError("Invalid consensus decision")
    watermark=decision.watermark
    if (not _integer(watermark.sequence,old.sequence,fence.last_sequence)
            or not _integer(watermark.observed_at_ms,old.observed_at_ms,completed_at_ms)
            or (watermark.sequence==old.sequence and watermark!=old)
            or (watermark.sequence!=old.sequence and watermark.sequence<fence.first_sequence)):
        raise ValueError("Decision watermark is outside the reserved attempt")
    operational=provenance is not None
    last=None
    for candidate in decision.candidates:
        if (not isinstance(candidate,CompleteCandidate)
                or not _integer(candidate.capture_sequence,fence.first_sequence,fence.last_sequence)
                or candidate.capture_id!=fence.capture_id(candidate.capture_sequence)
                or not _integer(candidate.raw_ml,0,context.layout.maximum_raw_ml)
                or candidate.raw_ml%context.layout.resolution_ml
                or not _integer(candidate.observed_at_ms,0,completed_at_ms)
                or candidate.capture_sequence>watermark.sequence or candidate.observed_at_ms>watermark.observed_at_ms
                or (last and (last.capture_sequence>=candidate.capture_sequence or last.observed_at_ms>=candidate.observed_at_ms))):
            raise ValueError("Consensus candidate is outside the reserved attempt")
        raw_score=getattr(candidate,"minimum_raw_score_ppm",None)
        registered=getattr(candidate,"registration_gate",False)
        if operational:
            if (candidate.minimum_confidence_ppm is not None or candidate.alignment_ppm is not None
                    or not _integer(raw_score,500_001 if provenance==V2_CONTEXT_POLICY else 700_000 if is_r3_primary_identity(provenance) else 900_000,1_000_000) or registered is not True):
                raise ValueError("Operational candidate lacks exact raw optical and registration gates")
        elif (not _integer(candidate.minimum_confidence_ppm,0,1_000_000)
                or not _integer(candidate.alignment_ppm,0,1_000_000) or raw_score is not None or registered is not False):
            raise ValueError("Consensus candidate confidence/evidence type mismatch")
        last=candidate
    candidate_raw=None if last is None else last.raw_ml
    quality=None if last is None or operational else min(min(c.minimum_confidence_ppm,c.alignment_ppm) for c in decision.candidates)
    if decision.status!=Status.ACCEPTED:
        if decision.accepted is not None:
            raise ValueError("Nonaccepted decision cannot contain a measurement")
        return ("provisional" if decision.status==Status.CORROBORATION_REQUIRED else "rejected",
                decision.reason.value,watermark,None,candidate_raw,quality)
    reading=decision.accepted
    if provenance in (V2_ROLLER_POLICY,V2_BOOTSTRAP_POLICY):
        # The already rederived durable proof authorizes a fused reading,
        # not a complete candidate. Retain the actual accepted value/time and
        # consume both captures without inventing any native candidate.
        prior=fence.snapshot.confirmed
        if (not isinstance(reading,AcceptedReading) or decision.candidates or decision.reason!=(Reason.MANUAL_BOOTSTRAP if provenance==V2_BOOTSTRAP_POLICY else Reason.ROLLER_CORROBORATED)
                or decision.provisional is not None or reading.meter_id!=context.meter_id
                or reading.calibration_revision!=context.layout.calibration_revision or reading.acquisition_revision!=context.acquisition_revision
                or not _integer(reading.capture_sequence,fence.first_sequence,fence.last_sequence)
                or reading.capture_id!=fence.capture_id(reading.capture_sequence)
                or watermark.sequence!=fence.last_sequence or not _integer(reading.observed_at_ms,prior.observed_at_ms+1,watermark.observed_at_ms)
                or not _integer(reading.raw_ml,prior.raw_ml,context.layout.maximum_raw_ml) or reading.raw_ml%context.layout.resolution_ml
                or (reading.raw_ml-prior.raw_ml)*3_600_000>context.max_ml_per_hour*(reading.observed_at_ms-prior.observed_at_ms)
                or not _integer(reading.total_ml) or reading.total_ml!=prior.total_ml+reading.raw_ml-prior.raw_ml):
            raise ValueError("Invalid proven per-roller acceptance")
        event=AcceptedEvent(fence.observation_id,context.meter_id,reading.raw_ml,reading.total_ml,
            reading.observed_at_ms,reading.calibration_revision,reading.acquisition_revision,reading.capture_sequence,provenance.serialized)
        return "accepted",decision.reason.value,watermark,event,None,None
    partial=provenance==V2_LAST_CENTER_POLICY
    if (not isinstance(reading,AcceptedReading) or last is None or len(decision.candidates)!=(1 if partial else context.frame_count)
            or decision.reason!=Reason.COHERENT or decision.provisional is not None
            or reading.meter_id!=context.meter_id or reading.calibration_revision!=context.layout.calibration_revision
            or reading.acquisition_revision!=context.acquisition_revision
            or (reading.raw_ml,reading.observed_at_ms,reading.capture_sequence,reading.capture_id)!=
               (last.raw_ml,last.observed_at_ms,last.capture_sequence,last.capture_id)
            or (watermark.sequence!=fence.last_sequence if partial else watermark!=Watermark(last.capture_sequence,last.observed_at_ms))
            or not _integer(reading.total_ml)):
        raise ValueError("Accepted measurement does not match final coherent capture")
    prior=fence.snapshot.confirmed
    if operational and (len({c.raw_ml for c in decision.candidates})!=1 or last.raw_ml<prior.raw_ml):
        raise ValueError("Operational policy requires a static whole-reading burst without rollover")
    total,raw,observed=prior.total_ml,prior.raw_ml,prior.observed_at_ms
    wraps=0
    for index,candidate in enumerate(decision.candidates):
        delta=candidate.raw_ml-raw
        if delta<0:
            if index==0 or context.layout.capacity_ml is None or wraps:
                raise ValueError("Unconfigured or ambiguous rollover")
            delta+=context.layout.capacity_ml
            wraps+=1
        elapsed=candidate.observed_at_ms-observed
        if elapsed<=0 or delta*3_600_000>context.max_ml_per_hour*elapsed:
            raise ValueError("Accepted measurement violates elapsed maximum flow")
        total+=delta
        raw,observed=candidate.raw_ml,candidate.observed_at_ms
    if total!=reading.total_ml:
        raise ValueError("Accepted cumulative volume is inconsistent")
    event=AcceptedEvent(fence.observation_id,context.meter_id,reading.raw_ml,reading.total_ml,
                        reading.observed_at_ms,reading.calibration_revision,reading.acquisition_revision,
                        reading.capture_sequence,provenance.serialized if provenance is not None else None)
    return "accepted",decision.reason.value,watermark,event,candidate_raw,quality


class ReadingStore:
    """SQLite-only persistence boundary; no automatic capture or publication."""

    def __init__(self,store: Store,retention: Retention|None=None,*,operational_identity:OperationalIdentity|None=None,r3_spec=None):
        if operational_identity is not None and operational_identity!=V2_OPERATIONAL_POLICY:
            if not is_r3_primary_identity(operational_identity) or approved_r3_identity(r3_spec,operational_identity.policy_id)!=operational_identity:
                raise ValueError("Unreviewed operational policy")
        elif r3_spec is not None:raise ValueError("R3 specification without primary policy")
        self._r3_spec=r3_spec
        self.store=store
        self.retention=retention or Retention()
        self._operational_identity=operational_identity

    def initialize(self):
        # Migration is owned by Store.initialize(); the idempotent standalone
        # helper remains useful for controlled storage tests.
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            create_reading_tables(db)
            migrate_optical_hints(db)
            migrate_operational_provenance(db)
            migrate_attempt_metadata(db)
            migrate_attempt_stage_timings(db)
            create_context_evidence_table(db)
            create_last_center_evidence_table(db)
            create_roller_evidence_table(db)
            create_bootstrap_evidence_table(db)
            create_r3_primary_table(db)
            create_r3_sheet_table(db)
            create_r3_pipeline_table(db)

    def prepare(self,meter_id,generation,frame_count,*,capacity_ml=None,clock_session=None,bootstrap_start=None)->AttemptFence:
        """Reserve never-reused capture sequences and snapshot current eligibility.

        A new reservation supersedes an unfinished earlier reservation. The
        scheduler must separately hold its lifetime acquisition/transport lock.
        Capacity is an internal explicit policy input, never inferred.
        """
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            context=_context(db,meter_id,generation,capacity_ml)
            if type(frame_count) is not int or frame_count!=context.frame_count:
                raise ReadingConflict("Configured frame count changed")
            row=_state(db,meter_id)
            if row is None:
                if _last(db,meter_id) is not None:
                    raise ReadingConflict("Durable accepted state is incomplete; manual review required")
                db.execute("""INSERT INTO reading_state(meter_id,calibration_revision,manual_event_id,raw_ml,total_ml,observed_at_ms)
                              VALUES(?,?,?,?,?,?)""",
                           (meter_id,context.layout.calibration_revision,context.manual_event_id,
                            context.manual_raw_ml,context.manual_raw_ml,context.manual_at_ms))
                row=_state(db,meter_id)
            elif (row["manual_event_id"]!=context.manual_event_id
                    or row["calibration_revision"]!=context.layout.calibration_revision):
                if _last(db,meter_id) is not None:
                    raise ReadingConflict("Explicit replacement or resume review is required")
                db.execute("""UPDATE reading_state SET calibration_revision=?,manual_event_id=?,raw_ml=?,total_ml=?,
                              observed_at_ms=?,active_attempt_id=NULL,active_acquisition=NULL WHERE meter_id=?""",
                           (context.layout.calibration_revision,context.manual_event_id,context.manual_raw_ml,
                            context.manual_raw_ml,context.manual_at_ms,meter_id))
                row=_state(db,meter_id)
            first=row["reserved_sequence"]+1
            final=first+frame_count-1
            if final>MAX_VOLUME_ML:
                raise ReadingConflict("Capture sequence exhausted")
            oid=str(uuid4())
            db.execute("""UPDATE reading_state SET reserved_sequence=?,active_attempt_id=?,active_acquisition=?
                          WHERE meter_id=?""",(final,oid,context.acquisition_revision,meter_id))
            previous=_last(db,meter_id)
            latest,anchor=_physics_priors(db,context,row,clock_session) if self._operational_identity==V2_OPERATIONAL_POLICY else (None,None)
            return AttemptFence(oid,generation,context.source_revision,context.reference_digest,
                    context.geometry_revision,context.manual_event_id,first,final,_snapshot(context,row),context.layout,
                    previous.accepted_digests if previous else (),latest,anchor,clock_session if _clock_session(clock_session) else None,
                    _bootstrap_identity(db,context,row) if self._operational_identity==V2_OPERATIONAL_POLICY and _clock_session(clock_session) else None,
                    bootstrap_start if type(bootstrap_start) is tuple and len(bootstrap_start)==2 and all(_integer(v) for v in bootstrap_start) else None)

    def confirm_resume(self,meter_id,generation,reference_digest,manual_event_id,previous_observation_id):
        """Explicit owner-reviewed physical replacement/resume, not a reading.

        A fresh manual confirmation establishes the new physical starting
        point, never a measurement. Replayed confirmation fails.
        """
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            context=_context(db,meter_id,generation,require_enabled=False)
            row=_state(db,meter_id)
            previous=_last(db,meter_id)
            if (row is None or previous is None or previous.observation_id!=previous_observation_id
                    or context.reference_digest!=reference_digest or context.manual_event_id!=manual_event_id
                    or row["manual_event_id"]==manual_event_id or context.manual_at_ms<=row["observed_at_ms"]
                    or context.manual_at_ms<=row["watermark_at_ms"]):
                raise ReadingConflict("Fresh explicit manual replacement baseline and previous observation required")
            db.execute("""INSERT INTO reading_resumes(meter_id,manual_event_id,source_revision,calibration_revision,
                          previous_observation_id,raw_ml,retained_total_ml,observed_at_ms) VALUES(?,?,?,?,?,?,?,?)""",
                       (meter_id,manual_event_id,context.source_revision,context.layout.calibration_revision,
                        previous_observation_id,context.manual_raw_ml,row["total_ml"],context.manual_at_ms))
            db.execute("""UPDATE reading_state SET calibration_revision=?,manual_event_id=?,raw_ml=?,total_ml=?,observed_at_ms=?,
                          active_attempt_id=NULL,active_acquisition=NULL WHERE meter_id=?""",
                       (context.layout.calibration_revision,manual_event_id,context.manual_raw_ml,context.manual_raw_ml,
                        context.manual_at_ms,meter_id))
            db.execute("""DELETE FROM reading_resumes WHERE meter_id=? AND id NOT IN
                       (SELECT id FROM reading_resumes WHERE meter_id=? ORDER BY id DESC LIMIT 1000)""",(meter_id,meter_id))

    def record(self,fence:AttemptFence,decision:Decision|None,*,completed_at_ms:int,failed_reason=None,
               lease_check:Callable[[],bool],diagnostic:DiagnosticPair|None=None,
               provenance:OperationalIdentity|None=None,accepted_digests:tuple[str,...]=(),
               duration_ms:int|None=None,physics_context:PhysicsContext|None=None,clock_session=None,clock_monotonic_ms=None,
               last_center_context:LastCenterContext|None=None,roller_context:RollerContext|None=None,bootstrap_context:BootstrapContext|None=None,
               stage_timings_ms:dict|None=None,r3_proof:dict|None=None)->bool:
        """Atomically consume an outcome. False means stale/already committed.

        Accepted history, durable last event, accepted baseline and watermark
        share one transaction. Rejected/provisional results consume only valid
        watermark evidence. A failed/replayed/stale attempt cannot publish.
        """
        if not _integer(completed_at_ms) or not isinstance(fence,AttemptFence):
            raise ValueError("Invalid attempt completion")
        # Optional display metadata must never change a consensus outcome.
        if not _integer(duration_ms,0,MAX_ATTEMPT_DURATION_MS):duration_ms=None
        measured=normalize_stages(stage_timings_ms,duration_ms)
        pair=None;hint_ml=None
        if diagnostic is not None:
            if not isinstance(diagnostic,DiagnosticPair):
                raise ValueError("Invalid diagnostic pair")
            # Verify actual bounded pixels and bytes before SQLite transaction.
            original,overlay=verify_jpeg(diagnostic.original.data),verify_jpeg(diagnostic.overlay.data)
            if original!=diagnostic.original or overlay!=diagnostic.overlay:
                raise ValueError("Diagnostic identity mismatch")
            pair=(original.data,overlay.data,len(original.data)+len(overlay.data))
            hint_ml=_optical_hint_value(diagnostic.optical_hint,fence,original,overlay)
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                context=_context(db,fence.snapshot.meter_id,fence.generation,fence.layout.capacity_ml)
            except ReadingConflict:
                return False
            row=_state(db,context.meter_id)
            if not lease_check() or not _check_bound(fence,context,row):
                return False
            # Only the normal application can construct a store with the
            # reviewed operational identity. The runtime binds this provenance
            # to its actual adapter/clock lease; validate the exact current
            # persisted layout and never accept with missing or foreign metadata.
            primary=is_r3_primary_identity(self._operational_identity)
            v2_policies=(V2_OPERATIONAL_POLICY,V2_CONTEXT_POLICY,V2_LAST_CENTER_POLICY,V2_ROLLER_POLICY,V2_BOOTSTRAP_POLICY)
            approved=(self._operational_identity,) if primary else v2_policies
            if provenance is not None and (type(provenance) is not OperationalIdentity
                    or (not primary and self._operational_identity!=V2_OPERATIONAL_POLICY)
                    or provenance not in approved or not context.operational_layout):
                return False
            if (isinstance(decision,Decision) and decision.status==Status.ACCEPTED
                    and self._operational_identity is not None and provenance not in approved):
                return False
            if clock_session is not None and (not _clock_session(clock_session) or clock_session!=fence.clock_session
                    or provenance not in approved or not _integer(clock_monotonic_ms)):
                return False
            r3_encoded=None
            if primary and provenance is not None:
                from .r3_primary import (canonical,current_bound,direct_decision,pair_decision,policy_for,digests_of)
                try:
                    direct=provenance.policy_id==R3_SINGLE_POLICY_ID
                    expected={"current"} if direct else {"current","previous"}
                    if type(r3_proof) is not dict or set(r3_proof)!=expected:return False
                    current=r3_proof["current"];previous=r3_proof.get("previous")
                    meter=db.execute("SELECT * FROM meters WHERE id=?",(context.meter_id,)).fetchone()
                    cfg=configuration_record(db,meter,load_state(db,context.meter_id),reference_meta(db,context.meter_id))
                    if (not self._r3_spec.matches(cfg,fence.reference_digest)
                            or not current_bound(current,fence,provenance,self._r3_spec.geometry_fingerprint,completed_at_ms)
                            or pair is None or digests_of(current)[-1]!=original.digest):return False
                    policy=policy_for(context.layout,context.max_ml_per_hour,context.frame_count,provenance.policy_id)
                    if direct:
                        derived=direct_decision(current,context.layout,policy,provenance)
                        if derived!=decision or decision.status!=Status.ACCEPTED:return False
                    else:
                        derived,used=pair_decision(current,previous,context.layout,policy,provenance)
                        if derived!=decision or decision.status not in (Status.ACCEPTED,Status.CORROBORATION_REQUIRED):return False
                        if (decision.status==Status.ACCEPTED)!=used:return False
                        if used:
                            prior_row=db.execute("SELECT observation_id,status FROM reading_attempts WHERE meter_id=? ORDER BY rowid DESC LIMIT 1",(context.meter_id,)).fetchone()
                            if (prior_row is None or prior_row["status"]!="provisional" or prior_row["observation_id"]!=previous["observation_id"]
                                  or _r3_saved(db,context.meter_id,previous["observation_id"])!={"current":previous,"previous":None}):return False
                        elif previous is not None:return False
                    if decision.status==Status.ACCEPTED:
                        if (tuple(accepted_digests)!=digests_of(current) or clock_session is None
                                or clock_monotonic_ms!=current["frames"][-1]["monotonic_ms"]):return False
                        old=_last(db,context.meter_id)
                        old_digests=_previous_r3_digests(db,context.meter_id,old)
                        if old_digests is None:return False
                        current_digests=digests_of(current)+(digests_of(previous) if previous is not None else ())
                        if old_digests.intersection(current_digests):return False
                        if direct:
                            # A mode switch must not reinterpret a pending legacy
                            # seed as fresh capture evidence, even with new IDs.
                            pending_row=db.execute("""SELECT p.observation_id FROM reading_attempts a
                                JOIN reading_r3_primary p USING(observation_id)
                                WHERE a.meter_id=? AND a.status='provisional'
                                  AND a.rowid>coalesce((SELECT max(rowid) FROM reading_attempts
                                    WHERE meter_id=? AND status='accepted'),0)
                                ORDER BY a.rowid DESC LIMIT 1""",
                                (context.meter_id,context.meter_id)).fetchone()
                            if pending_row is not None:
                                pending=_r3_saved(db,context.meter_id,pending_row["observation_id"])
                                if pending is None or set(digests_of(pending["current"])).intersection(current_digests):return False
                    r3_encoded=canonical(r3_proof)
                except (ValueError,TypeError,KeyError,AttributeError,OverflowError):return False
            elif r3_proof is not None:return False
            if clock_monotonic_ms is not None and clock_session is None:return False
            if provenance==V2_CONTEXT_POLICY:
                if clock_session is None:return False
                if not _verify_context(db,fence,context,row,decision,physics_context,completed_at_ms,accepted_digests):
                    return False
                if physics_context.frames[-1].monotonic_ms!=clock_monotonic_ms:return False
            elif physics_context is not None:return False
            partial_proof=None
            if provenance==V2_LAST_CENTER_POLICY:
                if clock_session is None:return False
                partial_proof=_verify_last_center(db,fence,context,row,decision,last_center_context,completed_at_ms,accepted_digests)
                if partial_proof is None or last_center_context.frames[partial_proof.complete_index].monotonic_ms!=clock_monotonic_ms:
                    return False
            elif last_center_context is not None:return False
            fused=None
            if provenance==V2_ROLLER_POLICY:
                if clock_session is None:return False
                fused=_verify_roller(db,fence,context,row,decision,roller_context,completed_at_ms,accepted_digests)
                if fused is None or roller_context.frames[fused.observation_index].monotonic_ms!=clock_monotonic_ms:return False
            elif roller_context is not None:return False
            if provenance==V2_BOOTSTRAP_POLICY:
                if clock_session is None:return False
                bootstrap=_verify_bootstrap(db,fence,context,row,decision,bootstrap_context,completed_at_ms,accepted_digests)
                if bootstrap is None or bootstrap_context.frames[bootstrap.observation_index].monotonic_ms!=clock_monotonic_ms:return False
            elif bootstrap_context is not None:return False
            status,reason,watermark,event,candidate_raw,quality=_decision_fields(
                fence,context,decision,completed_at_ms,failed_reason,provenance)
            # Real native acceptance must bind one distinct verified capture
            # digest per frame; a new reservation/clock cannot make old bytes
            # independent evidence. Check against durable last accepted inside
            # the writer transaction even if the runtime precheck was skipped.
            encoded_digests=None
            if event is not None and provenance is not None:
                previous=_last(db,context.meter_id)
                if (not _valid_digests(accepted_digests,context.frame_count)
                        or (pair is not None and original.digest!=accepted_digests[-1])
                        or (previous is not None and set(previous.accepted_digests).intersection(accepted_digests))):
                    return False
                encoded_digests=json.dumps(accepted_digests,separators=(",",":"))
            elif accepted_digests!=():
                return False
            if completed_at_ms<row["observed_at_ms"] or completed_at_ms<row["watermark_at_ms"]:
                raise ValueError("Completion timestamp predates prior verified observation")
            failures=0 if event else min(MAX_VOLUME_ML,row["consecutive_failures"]+1)
            # Native V2 candidates already passed every existing raw-score
            # and identity gate. Report only the minimum actual raw model
            # score of the full accepted burst, never an accuracy probability.
            model_score=(min(c.minimum_raw_score_ppm for c in decision.candidates)
                         if event is not None and provenance==V2_OPERATIONAL_POLICY else None)
            db.execute("""INSERT INTO reading_attempts(observation_id,meter_id,completed_at_ms,status,reason,
                           candidate_raw_ml,quality_ppm,consecutive_failures,duration_ms,model_score_ppm,
                           camera_duration_ms,preparation_duration_ms,recognition_duration_ms)
                           VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                       (fence.observation_id,context.meter_id,completed_at_ms,status,reason,candidate_raw,quality,
                        failures,duration_ms,model_score,*(measured.get(stage) for stage in STAGES)))
            if event:
                fields=(event.observation_id,event.meter_id,event.raw_ml,event.total_ml,event.observed_at_ms,
                        event.calibration_revision,event.acquisition_revision,event.capture_sequence,event.provenance,encoded_digests)
                db.execute("""INSERT INTO accepted_history(observation_id,meter_id,raw_ml,total_ml,observed_at_ms,
                           calibration_revision,acquisition_revision,capture_sequence,provenance,accepted_digests) VALUES(?,?,?,?,?,?,?,?,?,?)""",fields)
                db.execute("""INSERT INTO last_accepted(observation_id,meter_id,raw_ml,total_ml,observed_at_ms,
                          calibration_revision,acquisition_revision,capture_sequence,provenance,accepted_digests) VALUES(?,?,?,?,?,?,?,?,?,?)
                          ON CONFLICT(meter_id) DO UPDATE SET observation_id=excluded.observation_id,
                          raw_ml=excluded.raw_ml,total_ml=excluded.total_ml,observed_at_ms=excluded.observed_at_ms,
                          calibration_revision=excluded.calibration_revision,acquisition_revision=excluded.acquisition_revision,
                          capture_sequence=excluded.capture_sequence,provenance=excluded.provenance,accepted_digests=excluded.accepted_digests""",fields)
            if event is not None and clock_session is not None:
                db.execute("INSERT INTO reading_context_clock VALUES(?,?,?)",(event.observation_id,clock_session,clock_monotonic_ms))
            if r3_encoded is not None:
                db.execute("INSERT INTO reading_r3_primary VALUES(?,?,?,?)",(fence.observation_id,context.meter_id,
                    r3_encoded,hashlib.sha256(r3_encoded.encode()).hexdigest()))
            if event is not None and provenance==V2_CONTEXT_POLICY:
                encoded_context=serialize_context(physics_context)
                db.execute("INSERT INTO reading_context_evidence VALUES(?,?,?,?,?)",(event.observation_id,event.meter_id,
                    encoded_context,hashlib.sha256(encoded_context.encode()).hexdigest(),
                    min(d.raw_score_ppm for f in physics_context.frames for d in f.digits)))
            if event is not None and provenance==V2_LAST_CENTER_POLICY:
                encoded_partial=serialize_last_center(last_center_context)
                db.execute("INSERT INTO reading_last_center_evidence VALUES(?,?,?,?,?,?,?)",(event.observation_id,event.meter_id,
                    encoded_partial,hashlib.sha256(encoded_partial.encode()).hexdigest(),partial_proof.minimum_raw_score_ppm,
                    partial_proof.complete_last_score_ppm,partial_proof.complete_index))
            if event is not None and provenance==V2_ROLLER_POLICY:
                encoded_roller=serialize_roller(roller_context)
                db.execute("INSERT INTO reading_roller_evidence VALUES(?,?,?,?,?,?,?,?)",(event.observation_id,event.meter_id,
                    encoded_roller,hashlib.sha256(encoded_roller.encode()).hexdigest(),fused.minimum_raw_score_ppm,
                    fused.last_score_ppm,fused.observation_index,json.dumps(fused.sources,separators=(",",":"))))
            if event is not None and provenance==V2_BOOTSTRAP_POLICY:
                encoded_bootstrap=serialize_bootstrap(bootstrap_context)
                db.execute("INSERT INTO reading_bootstrap_evidence VALUES(?,?,?,?)",(event.observation_id,event.meter_id,
                    encoded_bootstrap,hashlib.sha256(encoded_bootstrap.encode()).hexdigest()))
            db.execute("""UPDATE reading_state SET raw_ml=?,total_ml=?,observed_at_ms=?,watermark_sequence=?,
                          watermark_at_ms=?,active_attempt_id=NULL,active_acquisition=NULL,consecutive_failures=?
                          WHERE meter_id=?""",
                       (event.raw_ml if event else row["raw_ml"],event.total_ml if event else row["total_ml"],
                        event.observed_at_ms if event else row["observed_at_ms"],watermark.sequence,
                        watermark.observed_at_ms,failures,context.meter_id))
            if pair and self.retention.diagnostic_count and pair[2]<=self.retention.diagnostic_total_bytes:
                # Only a rejected, window-only diagnostic may retain a hint.
                # The actual capture may be visible even when the clock or
                # unqualified consensus alignment gate rejects measurement.
                # Replay, failed/accepted/provisional and consensus candidates
                # cannot present this independent optical summary.
                if (status!="rejected" or reason not in (Reason.CLOCK_UNVERIFIED.value,Reason.ALIGNMENT.value)
                        or candidate_raw is not None or quality is not None):
                    hint_ml=None
                db.execute("""INSERT INTO reading_diagnostics(observation_id,original,overlay,size_bytes,optical_hint_ml)
                              VALUES(?,?,?,?,?)""",(fence.observation_id,*pair,hint_ml))
            self._prune(db,context.meter_id)
            # The scheduler/qualification lease may be revoked in memory
            # while this transaction is active. Serialize the final check
            # with the actual SQLite commit, not only the preceding writes.
            # Plain trusted test callables remain compatible.
            guard=getattr(lease_check,"guard",None)
            with guard() if callable(guard) else nullcontext():
                if not lease_check():
                    db.rollback()
                    return False
                db.commit()
                return True

    def append_digit_evidence(self,fence,diagnostic,accepted_digests,*,completed_at_ms,deadline,allowed=lambda:True):
        """Best-effort append to the exact already committed diagnostic pair.

        No acquisition or publication lease, no consensus or reading mutation.
        A busy writer, expired deadline, pruned/changed identity, bad proof,
        invalid image, duplicate or exhausted existing budget simply omits
        the optional child. Validation/decoding precede the nonwaiting writer.
        """
        def current():
            return time.monotonic()<deadline and allowed()
        if (self._operational_identity!=V2_OPERATIONAL_POLICY or not isinstance(fence,AttemptFence)
                or not isinstance(diagnostic,DiagnosticPair) or not _integer(completed_at_ms)
                or not self.retention.diagnostic_count or not current()):
            return False
        try:
            rows=prepare_retained_frames(diagnostic.digit_evidence,fence,diagnostic.original,accepted_digests)
            if not rows or not current():return False
            meter_id=fence.snapshot.meter_id;observation_id=fence.observation_id
            with self.store.optional_write(deadline,current) as db:
                if db is None:return False
                context=_context(db,meter_id,fence.generation,fence.layout.capacity_ml,require_enabled=False)
                if (not context.operational_layout or context.layout!=fence.layout
                        or context.acquisition_revision!=fence.snapshot.acquisition_revision
                        or context.source_revision!=fence.source_revision or context.reference_digest!=fence.reference_digest
                        or context.manual_event_id!=fence.manual_event_id or context.geometry_revision!=fence.geometry_revision):
                    return False
                attempt=db.execute("""SELECT a.status,a.candidate_raw_ml,a.completed_at_ms FROM reading_attempts a
                    JOIN reading_diagnostics d USING(observation_id)
                    WHERE a.meter_id=? AND a.observation_id=? AND d.original=? AND d.overlay=?""",
                    (meter_id,observation_id,diagnostic.original.data,diagnostic.overlay.data)).fetchone()
                if attempt is None or attempt["completed_at_ms"]!=completed_at_ms or not current():return False
                if db.execute("SELECT 1 FROM reading_digit_evidence WHERE observation_id=? LIMIT 1",(observation_id,)).fetchone():
                    return False
                event=_event(db.execute("SELECT * FROM accepted_history WHERE meter_id=? AND observation_id=?",
                                        (meter_id,observation_id)).fetchone())
                if attempt["status"]=="accepted":
                    if (event is None or event.provenance not in (V2_OPERATIONAL_POLICY.serialized,V2_CONTEXT_POLICY.serialized,V2_LAST_CENTER_POLICY.serialized,V2_ROLLER_POLICY.serialized,V2_BOOTSTRAP_POLICY.serialized)
                            or event.calibration_revision!=fence.snapshot.calibration_revision
                            or event.acquisition_revision!=fence.snapshot.acquisition_revision
                            or (not fence.first_sequence<=event.capture_sequence<=fence.last_sequence if event.provenance in (V2_LAST_CENTER_POLICY.serialized,V2_ROLLER_POLICY.serialized,V2_BOOTSTRAP_POLICY.serialized)
                                else event.capture_sequence!=fence.last_sequence) or (attempt["candidate_raw_ml"] is not None if event.provenance in (V2_ROLLER_POLICY.serialized,V2_BOOTSTRAP_POLICY.serialized) else event.raw_ml!=attempt["candidate_raw_ml"])
                            or event.accepted_digests!=accepted_digests):
                        return False
                    if event.provenance==V2_CONTEXT_POLICY.serialized:
                        # Re-read and independently validate the DURABLE
                        # accepted proof. In-memory proposal is not evidence.
                        if not context_event_valid(db,event,context):return False
                        stored=db.execute("SELECT proof FROM reading_context_evidence WHERE meter_id=? AND observation_id=?",
                                          (meter_id,observation_id)).fetchone()
                        evidence=deserialize_context(stored["proof"]) if stored is not None else None
                        if evidence is None:return False
                        rows=contextualize_retained_frames(rows,evidence)
                        if not rows:return False
                    elif event.provenance==V2_LAST_CENTER_POLICY.serialized:
                        if not last_center_event_valid(db,event,context):return False
                        stored=db.execute("SELECT proof FROM reading_last_center_evidence WHERE meter_id=? AND observation_id=?",
                            (meter_id,observation_id)).fetchone()
                        evidence=deserialize_last_center(stored["proof"]) if stored is not None else None
                        if evidence is None or tuple(f.sequence for f in evidence.frames)!=tuple(range(fence.first_sequence,fence.last_sequence+1)):
                            return False
                        rows=label_last_center_frames(rows,evidence)
                        if not rows:return False
                    elif event.provenance==V2_ROLLER_POLICY.serialized:
                        if not roller_event_valid(db,event,context):return False
                        stored=db.execute("SELECT proof FROM reading_roller_evidence WHERE meter_id=? AND observation_id=?",
                            (meter_id,observation_id)).fetchone()
                        evidence=deserialize_roller(stored["proof"]) if stored is not None else None
                        if evidence is None or tuple(f.sequence for f in evidence.frames)!=tuple(range(fence.first_sequence,fence.last_sequence+1)):
                            return False
                        rows=label_roller_frames(rows,evidence)
                        if not rows:return False
                    elif event.provenance==V2_BOOTSTRAP_POLICY.serialized:
                        stored=db.execute("SELECT proof,proof_sha256 FROM reading_bootstrap_evidence WHERE meter_id=? AND observation_id=?",
                            (meter_id,observation_id)).fetchone()
                        if stored is None or hashlib.sha256(stored["proof"].encode()).hexdigest()!=stored["proof_sha256"]:return False
                        evidence=deserialize_bootstrap(stored["proof"])
                        if (evidence is None or evidence.identity!=_physics_identity(context) or evidence.bounds!=context.roller_geometry
                                or (evidence.baseline_ml,evidence.baseline_ms)!=(context.manual_raw_ml,context.manual_at_ms)
                                or evidence.limits!=operational_limits(context.layout,context.frame_count,context.max_ml_per_hour)
                                or tuple(f.digest for f in evidence.frames)!=event.accepted_digests
                                or tuple(f.sequence for f in evidence.frames)!=tuple(range(fence.first_sequence,fence.last_sequence+1))):return False
                        proof=bootstrap_proof(evidence);selected=evidence.frames[proof.observation_index]
                        if (proof.raw_ml,proof.raw_ml,selected.sequence,selected.time_ms)!=(event.raw_ml,event.total_ml,event.capture_sequence,event.observed_at_ms):return False
                        rows=label_bootstrap_frames(rows,evidence)
                        if not rows:return False
                elif event is not None or accepted_digests:
                    return False
                # Optional append never evicts another existing diagnostic to
                # make room. Mandatory retention still counts every child.
                total=db.execute("""SELECT (SELECT COALESCE(SUM(size_bytes),0) FROM reading_diagnostics)
                                          +(SELECT COALESCE(SUM(size_bytes),0) FROM reading_digit_evidence)
                                          +(SELECT COALESCE(SUM(size_bytes),0) FROM reading_r3_sheets)
                                          +(SELECT COALESCE(SUM(size_bytes),0) FROM reading_r3_pipeline)""").fetchone()[0]
                if total+sum(item[-1] for item in rows)>self.retention.diagnostic_total_bytes or not current():return False
                db.executemany("""INSERT INTO reading_digit_evidence(observation_id,frame_index,metadata,sheet,size_bytes)
                                VALUES(?,?,?,?,?)""",rows)
                if not current():
                    db.rollback();return False
                db.commit()
                return True
        except Exception:
            # Optional evidence never rolls back the separately committed
            # attempt/reading/proof, and no private details are logged.
            return False

    def append_v3_shadow(self,fence,diagnostic,frames,*,completed_at_ms,deadline,allowed,threshold_ppm=900000,r3_spec=None,profile="uniform"):
        """No mutation to V2 or its retention. Own bounded metadata only."""
        from .v3_shadow import SCHEMA, MODEL_SHA, MAX_METADATA_BYTES, MAX_TOTAL_BYTES, SHADOW_WRITE_BUDGET_SECONDS, validate_frames, wheel_thresholds, UNIFORM_PROFILE
        # Never retain the comparatively long native-worker startup budget
        # for the optional SQLite gate or transaction.
        deadline=min(deadline,time.monotonic()+SHADOW_WRITE_BUDGET_SECONDS)
        def current():return time.monotonic()<deadline and allowed()
        try:
            if (not current() or not self.retention.diagnostic_count or
                    (self._operational_identity!=V2_OPERATIONAL_POLICY and
                     (not is_r3_primary_identity(self._operational_identity) or r3_spec!=self._r3_spec))):
                return False
            identity={'schema':SCHEMA,'model_sha256':MODEL_SHA};quality_threshold=None
            if r3_spec is not None:
                from .v3_shadow_r3 import R3Spec,QUALITY_THRESHOLD_PPM
                if type(r3_spec) is not R3Spec or r3_spec.reference_digest!=fence.reference_digest:return False
                identity=r3_spec.metadata();quality_threshold=QUALITY_THRESHOLD_PPM
            thresholds=wheel_thresholds(threshold_ppm,profile,r3=r3_spec is not None)
            if profile!=UNIFORM_PROFILE:
                identity={**identity,'threshold_profile':profile,'wheel_thresholds_ppm':list(thresholds)}
            if not validate_frames(frames,fence,threshold_ppm,quality_threshold_ppm=quality_threshold,profile=profile) or frames[-1]['capture_digest']!=diagnostic.original.digest:return False
            meter_id=fence.snapshot.meter_id;observation_id=fence.observation_id
            metadata=json.dumps(dict(**identity,meter_id=meter_id,
                observation_id=observation_id,calibration_revision=fence.snapshot.calibration_revision,
                acquisition_revision=fence.snapshot.acquisition_revision,reference_digest=fence.reference_digest,
                geometry_revision=fence.geometry_revision,frames=frames,threshold_ppm=threshold_ppm),separators=(',',':'),allow_nan=False)
            if len(metadata.encode('utf-8'))>MAX_METADATA_BYTES:return False
            with self.store.optional_write(deadline,current) as db:
                if db is None:return False
                context=_context(db,meter_id,fence.generation,fence.layout.capacity_ml,require_enabled=False)
                if (not context.operational_layout or context.layout!=fence.layout
                        or context.acquisition_revision!=fence.snapshot.acquisition_revision
                        or context.source_revision!=fence.source_revision or context.reference_digest!=fence.reference_digest
                        or context.manual_event_id!=fence.manual_event_id or context.geometry_revision!=fence.geometry_revision):return False
                if r3_spec is not None:
                    meter=db.execute("SELECT * FROM meters WHERE id=?",(meter_id,)).fetchone()
                    config=configuration_record(db,meter,load_state(db,meter_id),reference_meta(db,meter_id))
                    if not r3_spec.matches(config,fence.reference_digest):return False
                row=db.execute("""SELECT a.completed_at_ms FROM reading_attempts a JOIN reading_diagnostics d USING(observation_id)
                    WHERE a.meter_id=? AND a.observation_id=? AND d.original=? AND d.overlay=?""",
                    (meter_id,observation_id,diagnostic.original.data,diagnostic.overlay.data)).fetchone()
                if row is None or row['completed_at_ms']!=completed_at_ms or not current():return False
                total=db.execute('SELECT COALESCE(SUM(length(CAST(metadata AS BLOB))),0) FROM reading_v3_shadow').fetchone()[0]
                if total+len(metadata.encode('utf-8'))>MAX_TOTAL_BYTES or not current():return False
                db.execute('INSERT INTO reading_v3_shadow(observation_id,metadata) VALUES(?,?)',(observation_id,metadata))
                # Same transaction: pin only if an exact opt-in learning
                # burst already exists. The collector handles reversed order.
                try:
                    from .learning_burst import pin_burst_shadow
                    pin_burst_shadow(db,meter_id,observation_id,metadata)
                except Exception:pass
                if not current():db.rollback();return False
                db.commit();return True
        except Exception:
            return False

    def cross_session_pilot_prior(self,fence,*,deadline,allowed):
        """Bounded local-only read after the native commit; no persisted seed."""
        try:
            if not allowed() or time.monotonic()>=deadline or self._operational_identity!=V2_OPERATIONAL_POLICY:return None
            with self.store.connect(timeout=0) as db:
                db.set_progress_handler(lambda:0 if allowed() and time.monotonic()<deadline else 1,1000)
                db.execute("BEGIN")
                context=_context(db,fence.snapshot.meter_id,fence.generation,fence.layout.capacity_ml,require_enabled=True)
                state=_state(db,context.meter_id)
                if (state is None or state["active_attempt_id"] is not None or state["reserved_sequence"]!=fence.last_sequence
                        or context.layout!=fence.layout or context.source_revision!=fence.source_revision
                        or context.reference_digest!=fence.reference_digest or context.geometry_revision!=fence.geometry_revision
                        or context.manual_event_id!=fence.manual_event_id
                        or context.acquisition_revision!=fence.snapshot.acquisition_revision):
                    return None
                prior=_cross_session_pilot_prior(db,context,state,fence)
                if allowed() and time.monotonic()<deadline:return prior
        except Exception:pass
        return None

    def append_fallback_pilot(self,fence,burst,previous,reason,*,decision,completed_at_ms,deadline,allowed,lease):
        """Bounded, separate optional transaction after the native and shadow commits.

        Only the live process may supply the preceding candidate. The database
        verifies there was no intervening reservation, attempt, anchor or config
        change; it never restores a provisional from history.
        """
        from .fallback_pilot import Burst, pair, document, MAX_METADATA_BYTES, MAX_TOTAL_BYTES
        def current():return time.monotonic()<deadline and allowed()
        try:
            if (not current() or self._operational_identity!=V2_OPERATIONAL_POLICY
                    or decision.status!=Status.REJECTED or decision.reason!=Reason.REGION_UNRESOLVED):
                return None
            meter=fence.snapshot.meter_id;observation=fence.observation_id
            with self.store.optional_write(deadline,current) as db:
                if db is None:return None
                context=_context(db,meter,fence.generation,fence.layout.capacity_ml,require_enabled=True)
                state=_state(db,meter)
                if (state is None or state["active_attempt_id"] is not None
                        or state["reserved_sequence"]!=fence.last_sequence
                        or context.layout!=fence.layout or not context.operational_layout
                        or context.acquisition_revision!=fence.snapshot.acquisition_revision
                        or context.source_revision!=fence.source_revision or context.reference_digest!=fence.reference_digest
                        or context.manual_event_id!=fence.manual_event_id or context.geometry_revision!=fence.geometry_revision
                        or _snapshot(context,state).confirmed!=fence.snapshot.confirmed
                        or _snapshot(context,state).watermark!=decision.watermark):
                    return None
                rows=db.execute("""SELECT a.observation_id,a.completed_at_ms,a.status,a.reason,
                    EXISTS(SELECT 1 FROM reading_v3_shadow s WHERE s.observation_id=a.observation_id) AS shadow,
                    EXISTS(SELECT 1 FROM reading_fallback_pilot p WHERE p.observation_id=a.observation_id) AS pilot
                    FROM reading_attempts a WHERE meter_id=? ORDER BY a.rowid DESC LIMIT 2""",(meter,)).fetchall()
                if (not rows or rows[0]["observation_id"]!=observation or rows[0]["completed_at_ms"]!=completed_at_ms
                        or rows[0]["status"]!="rejected" or rows[0]["reason"]!=Reason.REGION_UNRESOLVED.value
                        or not rows[0]["shadow"] or rows[0]["pilot"]):return None
                if burst is not None:
                    if (type(burst) is not Burst or burst.observation_id!=observation or burst.meter_id!=meter
                            or burst.watermark!=(decision.watermark.sequence,decision.watermark.observed_at_ms)
                            or burst.prior_watermark!=(fence.snapshot.watermark.sequence,fence.snapshot.watermark.observed_at_ms)
                            or lease is None or not lease()):return None
                    p=burst.provenance
                    if p.get('anchor_clock_qualified') is True:
                        latest,anchor=_physics_priors(db,context,state,fence.clock_session)
                        if latest is None or latest!=anchor or latest!=fence.context_anchor or p.get('anchor_clock_session')!=fence.clock_session:return None
                    elif p.get('anchor_clock_qualified') is False:
                        cross=_cross_session_pilot_prior(db,context,state,fence)
                        if cross is None:return None
                        anchor,prior_session=cross
                        if p.get('anchor_clock_session')!=prior_session or anchor.monotonic_ms is not None:return None
                    else:return None
                    # Tie the live proof to the already committed exact shadow payload,
                    # not a reconstructed or later-exported comparison.
                    from dataclasses import asdict
                    shadow=json.loads(db.execute('SELECT metadata FROM reading_v3_shadow WHERE observation_id=?',(observation,)).fetchone()[0])
                    if (p['anchor']!=asdict(anchor) or p['generation']!=context.generation
                            or p['source_revision']!=context.source_revision or p['reference_digest']!=context.reference_digest
                            or p['geometry_revision']!=context.geometry_revision or p['manual_event_id']!=context.manual_event_id
                            or p['calibration_revision']!=context.layout.calibration_revision
                            or p['acquisition_revision']!=context.acquisition_revision or p['clock_session']!=fence.clock_session
                            or p['limits']['max_ml_per_hour']!=context.max_ml_per_hour or p['limits']['frame_count']!=context.frame_count
                            or p['profile']!=shadow.get('threshold_profile') or p['threshold_ppm']!=shadow.get('threshold_ppm')
                            or any(shadow.get(k)!=v for k,v in p['r3'].items()) or len(shadow['frames'])!=2
                            or len(burst.captures)!=2):return None
                    for saved,live in zip(shadow['frames'],burst.captures):
                        if (str(saved['sequence'])!=live['sequence'] or saved['capture_digest']!=live['digest']
                                or [w['raw_class'] for w in saved['wheels']]!=live['classes']
                                or [w['score_ppm'] for w in saved['wheels']]!=live['r3_scores_ppm']
                                or [w['quality_known_ppm'] for w in saved['wheels']]!=live['r3_quality_ppm']):return None
                    if (type(previous) is not Burst or len(rows)!=2
                            or rows[1]["observation_id"]!=previous.observation_id or not rows[1]["pilot"]):
                        previous=None
                    if previous is not None:
                        stored=json.loads(db.execute('SELECT metadata FROM reading_fallback_pilot WHERE observation_id=?',(previous.observation_id,)).fetchone()[0])
                        # Stored metadata cannot reconstitute a seed. Verify the
                        # original live seed still matches its provisional row.
                        if (stored.get('status')!='provisional'
                                or stored!=json.loads(json.dumps(document('provisional',stored.get('reason'),previous)))):
                            previous=None
                    status,reason,next_seed=pair(burst,previous)
                else:
                    status,next_seed="rejected",None
                metadata=json.dumps(document(status,reason,burst,previous),sort_keys=True,separators=(",",":"),allow_nan=False)
                if len(metadata.encode("utf-8"))>MAX_METADATA_BYTES or not current():return None
                total=db.execute("SELECT COALESCE(SUM(length(CAST(metadata AS BLOB))),0) FROM reading_fallback_pilot").fetchone()[0]
                if total+len(metadata.encode("utf-8"))>MAX_TOTAL_BYTES or not current():return None
                db.execute("INSERT INTO reading_fallback_pilot VALUES(?,?)",(observation,metadata))
                # Revoked host/adapter lease never leaves qualified evidence.
                if burst is not None:
                    with lease.guard():
                        if not current() or not lease():db.rollback();return None
                        db.commit()
                else:
                    if not current():db.rollback();return None
                    db.commit()
                return next_seed
        except Exception:
            return None

    def append_r3_sheets(self,fence,diagnostic,sheets,*,completed_at_ms,deadline,allowed=lambda:True):
        """Attach optional visual crops to exact, already retained R3 frames.

        No scores, operational proof, reading or learning metadata are modified.
        A busy writer, changed calibration, pruned record or exhausted existing
        diagnostic byte budget leaves the previously committed evidence intact.
        """
        def current():return time.monotonic()<deadline and allowed()
        try:
            if (not is_r3_primary_identity(self._operational_identity) or not current()
                    or type(sheets) is not tuple or not 1<=len(sheets)<=2
                    or not self.retention.diagnostic_count or not isinstance(fence,AttemptFence)
                    or not isinstance(diagnostic,DiagnosticPair)):return False
            indices=set();values=[]
            for index,digest,sheet in sheets:
                if (not _integer(index,0,1) or index in indices or type(digest) is not str
                        or not re.fullmatch(r"[a-f0-9]{64}",digest) or type(sheet) is not VerifiedJpeg
                        or verified_sheet(sheet.data)!=sheet):return False
                indices.add(index);values.append((index,digest,sheet.data,len(sheet.data)+64))
            meter_id=fence.snapshot.meter_id;observation_id=fence.observation_id
            with self.store.optional_write(deadline,current) as db:
                if db is None:return False
                context=_context(db,meter_id,fence.generation,fence.layout.capacity_ml,require_enabled=False)
                if (not context.operational_layout or context.layout!=fence.layout
                        or context.acquisition_revision!=fence.snapshot.acquisition_revision
                        or context.source_revision!=fence.source_revision or context.reference_digest!=fence.reference_digest
                        or context.manual_event_id!=fence.manual_event_id or context.geometry_revision!=fence.geometry_revision):return False
                row=db.execute("""SELECT s.metadata,a.completed_at_ms FROM reading_attempts a
                    JOIN reading_diagnostics d USING(observation_id) JOIN reading_v3_shadow s USING(observation_id)
                    WHERE a.meter_id=? AND a.observation_id=? AND d.original=? AND d.overlay=?""",
                    (meter_id,observation_id,diagnostic.original.data,diagnostic.overlay.data)).fetchone()
                if row is None or row['completed_at_ms']!=completed_at_ms or not current():return False
                metadata=json.loads(row['metadata']);frames=metadata['frames']
                if (metadata['schema']!='wmr-v3-target-r3-shadow-v1' or len(frames)!=2
                        or metadata['meter_id']!=meter_id or metadata['observation_id']!=observation_id
                        or any(metadata.get(k)!=v for k,v in self._r3_spec.metadata().items())
                        or metadata['reference_digest']!=fence.reference_digest
                        or metadata['calibration_revision']!=fence.snapshot.calibration_revision
                        or metadata['acquisition_revision']!=fence.snapshot.acquisition_revision
                        or metadata['geometry_revision']!=fence.geometry_revision):return False
                for index,digest,_,_ in values:
                    frame=frames[index]
                    if (frame['reason'] not in ('complete','incomplete') or len(frame['wheels'])!=8
                            or frame['sequence']!=fence.first_sequence+index or frame['capture_digest']!=digest):return False
                if db.execute('SELECT 1 FROM reading_r3_sheets WHERE observation_id=?',(observation_id,)).fetchone():return False
                total=db.execute("""SELECT (SELECT COALESCE(SUM(size_bytes),0) FROM reading_diagnostics)
                    +(SELECT COALESCE(SUM(size_bytes),0) FROM reading_digit_evidence)
                    +(SELECT COALESCE(SUM(size_bytes),0) FROM reading_r3_sheets)
                                          +(SELECT COALESCE(SUM(size_bytes),0) FROM reading_r3_pipeline)""").fetchone()[0]
                if total+sum(value[-1] for value in values)>self.retention.diagnostic_total_bytes or not current():return False
                db.executemany('INSERT INTO reading_r3_sheets VALUES(?,?,?,?,?)',[(observation_id,*value) for value in values])
                if not current():db.rollback();return False
                db.commit();return True
        except Exception:return False

    @staticmethod
    def _r3_sheet_indexes(db,observation_id,metadata):
        if metadata.get('schema')!='wmr-v3-target-r3-shadow-v1':return []
        frames=metadata.get('frames')
        if type(frames) is not list:return []
        rows=db.execute("""SELECT frame_index,capture_digest FROM reading_r3_sheets
            WHERE observation_id=? ORDER BY frame_index""",(observation_id,)).fetchall()
        return [r['frame_index'] for r in rows if 0<=r['frame_index']<len(frames)
                and frames[r['frame_index']].get('capture_digest')==r['capture_digest']
                and frames[r['frame_index']].get('reason') in ('complete','incomplete')]

    def r3_sheet(self,meter_id,observation_id,frame_index):
        if not _integer(frame_index,0,MAX_FRAMES-1):return None
        with self.store.connect() as db:
            db.execute('BEGIN')
            row=db.execute("""SELECT s.metadata FROM reading_v3_shadow s JOIN reading_attempts a USING(observation_id)
                WHERE a.meter_id=? AND s.observation_id=?""",(meter_id,observation_id)).fetchone()
            if row is None:return None
            try:
                metadata=json.loads(row['metadata'])
                if (metadata.get('meter_id')!=meter_id or metadata.get('observation_id')!=observation_id
                        or frame_index not in self._r3_sheet_indexes(db,observation_id,metadata)):return None
            except (TypeError,ValueError,AttributeError):return None
            image=db.execute("""SELECT sheet FROM reading_r3_sheets WHERE observation_id=? AND frame_index=?
                AND length(sheet) BETWEEN 1 AND ?""",(observation_id,frame_index,MAX_SHEET_BYTES)).fetchone()
            return verified_sheet(image['sheet']) if image else None

    @staticmethod
    def _pipeline_matches_frame(metadata,shadow):
        from .r3_pipeline import valid_metadata
        if (shadow.get('schema')!='wmr-v3-target-r3-shadow-v1' or not valid_metadata(metadata)
                or metadata['frame_index']>=len(shadow['frames'])):return False
        frame=shadow['frames'][metadata['frame_index']]
        if (metadata['sequence']!=frame['sequence'] or metadata['capture_digest']!=frame['capture_digest']):return False
        stages={stage['stage'] for stage in metadata['stages']}
        return (stages<= {'original','oriented'} if frame['reason']=='alignment_failed'
                else frame['reason'] in ('complete','incomplete') and len(frame['wheels'])==8)

    def append_r3_pipeline(self,fence,diagnostic,montages,*,completed_at_ms,deadline,allowed=lambda:True):
        """Best-effort append isolated diagnostic data; no change to readings or raw scores."""
        from .r3_pipeline import valid_metadata,verified_montage,MAX_METADATA_BYTES
        def current():return time.monotonic()<deadline and allowed()
        try:
            if (not is_r3_primary_identity(self._operational_identity) or not current()
                    or type(montages) is not tuple or not 1<=len(montages)<=2
                    or not self.retention.diagnostic_count or not isinstance(fence,AttemptFence)
                    or not isinstance(diagnostic,DiagnosticPair)):return False
            indices=set();values=[]
            for metadata,image in montages:
                if (not valid_metadata(metadata) or type(image) is not VerifiedJpeg
                        or verified_montage(image.data,metadata)!=image):return False
                index=metadata['frame_index']
                if index in indices:return False
                indices.add(index)
                encoded=json.dumps(metadata,separators=(',',':'),ensure_ascii=True,allow_nan=False)
                if len(encoded.encode())>MAX_METADATA_BYTES:return False
                values.append((index,metadata,encoded,image.data,len(encoded.encode())+len(image.data)))
            meter_id=fence.snapshot.meter_id;observation_id=fence.observation_id
            with self.store.optional_write(deadline,current) as db:
                if db is None:return False
                context=_context(db,meter_id,fence.generation,fence.layout.capacity_ml,require_enabled=False)
                if (not context.operational_layout or context.layout!=fence.layout
                        or context.acquisition_revision!=fence.snapshot.acquisition_revision
                        or context.source_revision!=fence.source_revision or context.reference_digest!=fence.reference_digest
                        or context.manual_event_id!=fence.manual_event_id or context.geometry_revision!=fence.geometry_revision):return False
                row=db.execute("""SELECT s.metadata,a.completed_at_ms FROM reading_attempts a
                    JOIN reading_diagnostics d USING(observation_id) JOIN reading_v3_shadow s USING(observation_id)
                    WHERE a.meter_id=? AND a.observation_id=? AND d.original=? AND d.overlay=?""",
                    (meter_id,observation_id,diagnostic.original.data,diagnostic.overlay.data)).fetchone()
                if row is None or row['completed_at_ms']!=completed_at_ms or not current():return False
                shadow=json.loads(row['metadata'])
                if (shadow['meter_id']!=meter_id or shadow['observation_id']!=observation_id
                        or shadow['reference_digest']!=fence.reference_digest or shadow['geometry_revision']!=fence.geometry_revision
                        or shadow['calibration_revision']!=fence.snapshot.calibration_revision
                        or shadow['acquisition_revision']!=fence.snapshot.acquisition_revision
                        or any(shadow.get(k)!=v for k,v in self._r3_spec.metadata().items())):return False
                if any(not self._pipeline_matches_frame(value[1],shadow) for value in values):return False
                if db.execute('SELECT 1 FROM reading_r3_pipeline WHERE observation_id=?',(observation_id,)).fetchone():return False
                total=db.execute("""SELECT (SELECT COALESCE(SUM(size_bytes),0) FROM reading_diagnostics)
                    +(SELECT COALESCE(SUM(size_bytes),0) FROM reading_digit_evidence)
                    +(SELECT COALESCE(SUM(size_bytes),0) FROM reading_r3_sheets)
                    +(SELECT COALESCE(SUM(size_bytes),0) FROM reading_r3_pipeline)""").fetchone()[0]
                if total+sum(v[-1] for v in values)>self.retention.diagnostic_total_bytes or not current():return False
                db.executemany('INSERT INTO reading_r3_pipeline VALUES(?,?,?,?,?)',[(observation_id,i,e,d,size) for i,_,e,d,size in values])
                if not current():db.rollback();return False
                db.commit();return True
        except Exception:return False

    def r3_pipeline_image(self,meter_id,observation_id,frame_index):
        from .r3_pipeline import verified_montage,MAX_BYTES
        if not _integer(frame_index,0,1):return None
        with self.store.connect() as db:
            db.execute('BEGIN')
            row=db.execute("""SELECT s.metadata AS shadow,p.metadata,p.image FROM reading_r3_pipeline p
                JOIN reading_v3_shadow s USING(observation_id) JOIN reading_attempts a USING(observation_id)
                WHERE a.meter_id=? AND p.observation_id=? AND p.frame_index=? AND length(p.image) BETWEEN 1 AND ?""",
                (meter_id,observation_id,frame_index,MAX_BYTES)).fetchone()
            if row is None:return None
            try:
                shadow=json.loads(row['shadow']);m=json.loads(row['metadata'])
                if (shadow['meter_id']!=meter_id or shadow['observation_id']!=observation_id or m['frame_index']!=frame_index
                        or not self._pipeline_matches_frame(m,shadow)):return None
                return verified_montage(row['image'],m)
            except (TypeError,ValueError,KeyError,AttributeError):return None

    def v3_shadow(self,meter_id,observation_id):
        with self.store.connect() as db:
            row=db.execute("""SELECT s.metadata FROM reading_v3_shadow s JOIN reading_attempts a USING(observation_id)
                WHERE a.meter_id=? AND s.observation_id=?""",(meter_id,observation_id)).fetchone()
            if row is None:return None
            result=json.loads(row['metadata'])
            try:
                indexes=self._r3_sheet_indexes(db,observation_id,result)
                if indexes:result['visual_artifacts']={'schema':'wmr-v3-visual-artifacts-v1','frames':[
                    {'frame_index':index,'sequence':result['frames'][index]['sequence'],
                     'capture_digest':result['frames'][index]['capture_digest'],'stage':'aligned_region_contact_sheet',
                     'width':640,'height':96,'media_type':'image/jpeg'} for index in indexes]}
            except (TypeError,ValueError,AttributeError):pass
            if result.get('schema')=='wmr-v3-target-r3-shadow-v1':
                pipeline=[]
                for artifact in db.execute('SELECT frame_index,metadata FROM reading_r3_pipeline WHERE observation_id=? ORDER BY frame_index',(observation_id,)):
                    try:
                        metadata=json.loads(artifact['metadata'])
                        if metadata['frame_index']==artifact['frame_index'] and self._pipeline_matches_frame(metadata,result):pipeline.append(metadata)
                    except (TypeError,ValueError,KeyError,AttributeError):pass
                if pipeline:result['pipeline_artifacts']=pipeline
            pilot=db.execute('SELECT metadata FROM reading_fallback_pilot WHERE observation_id=?',(observation_id,)).fetchone()
            if pilot is not None:
                # Malformed optional metadata must not conceal the ordinary
                # independent shadow payload or fail its existing endpoint.
                try:
                    from .fallback_pilot import POLICY as PILOT_POLICY
                    value=json.loads(pilot['metadata'])
                    if (type(value) is dict and value.get('policy')==PILOT_POLICY and value.get('local_only') is True
                            and value.get('status') in ('provisional','qualified','optical_only','rejected')):
                        result['fallback_pilot']=value
                except (TypeError,ValueError):pass
            return result

    def apply_retention(self):
        """Apply configured bounds to existing retained rows at startup."""
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            meters=db.execute("SELECT meter_id FROM accepted_history UNION SELECT meter_id FROM reading_attempts").fetchall()
            for row in meters:
                self._prune_meter(db,row["meter_id"])
            self._prune_global(db)

    def _prune(self,db,meter_id):
        self._prune_meter(db,meter_id)
        self._prune_global(db)

    def _prune_meter(self,db,meter_id):
        limits=self.retention
        db.execute("""DELETE FROM accepted_history WHERE meter_id=? AND observation_id NOT IN
                    (SELECT observation_id FROM accepted_history WHERE meter_id=? ORDER BY capture_sequence DESC LIMIT ?)""",
                   (meter_id,meter_id,limits.history_count))
        db.execute("""DELETE FROM reading_attempts WHERE meter_id=? AND observation_id NOT IN
                    (SELECT observation_id FROM reading_attempts WHERE meter_id=? ORDER BY rowid DESC LIMIT ?)""",
                   (meter_id,meter_id,limits.attempt_count))
        db.execute("""DELETE FROM reading_context_evidence WHERE meter_id=?
            AND observation_id NOT IN (SELECT observation_id FROM accepted_history WHERE meter_id=?)
            AND observation_id NOT IN (SELECT observation_id FROM reading_attempts WHERE meter_id=?)""",(meter_id,meter_id,meter_id))
        db.execute("""DELETE FROM reading_last_center_evidence WHERE meter_id=?
            AND observation_id NOT IN (SELECT observation_id FROM accepted_history WHERE meter_id=?)
            AND observation_id NOT IN (SELECT observation_id FROM reading_attempts WHERE meter_id=?)""",(meter_id,meter_id,meter_id))
        db.execute("""DELETE FROM reading_roller_evidence WHERE meter_id=?
            AND observation_id NOT IN (SELECT observation_id FROM accepted_history WHERE meter_id=?)
            AND observation_id NOT IN (SELECT observation_id FROM reading_attempts WHERE meter_id=?)""",(meter_id,meter_id,meter_id))
        db.execute("""DELETE FROM reading_r3_primary WHERE meter_id=?
            AND observation_id NOT IN (SELECT observation_id FROM accepted_history WHERE meter_id=?)
            AND observation_id NOT IN (SELECT observation_id FROM reading_attempts WHERE meter_id=?)""",(meter_id,meter_id,meter_id))
        db.execute("""DELETE FROM reading_diagnostics WHERE observation_id IN
                    (SELECT d.observation_id FROM reading_diagnostics d JOIN reading_attempts a USING(observation_id)
                     WHERE a.meter_id=? ORDER BY a.rowid DESC LIMIT -1 OFFSET ?)""",
                   (meter_id,limits.diagnostic_count))

    def _prune_global(self,db):
        limits=self.retention
        total=db.execute("""SELECT (SELECT COALESCE(SUM(size_bytes),0) FROM reading_diagnostics)
                                  +(SELECT COALESCE(SUM(size_bytes),0) FROM reading_digit_evidence)
                                  +(SELECT COALESCE(SUM(size_bytes),0) FROM reading_r3_sheets)
                                          +(SELECT COALESCE(SUM(size_bytes),0) FROM reading_r3_pipeline)""").fetchone()[0]
        if total>limits.diagnostic_total_bytes:
            rows=db.execute("""SELECT d.observation_id,d.size_bytes+
                              COALESCE((SELECT SUM(e.size_bytes) FROM reading_digit_evidence e
                                        WHERE e.observation_id=d.observation_id),0)+
                              COALESCE((SELECT SUM(s.size_bytes) FROM reading_r3_sheets s
                                        WHERE s.observation_id=d.observation_id),0)+
                              COALESCE((SELECT SUM(p.size_bytes) FROM reading_r3_pipeline p
                                        WHERE p.observation_id=d.observation_id),0) AS size_bytes
                              FROM reading_diagnostics d JOIN reading_attempts a USING(observation_id)
                              ORDER BY a.rowid""").fetchall()
            for row in rows:
                if total<=limits.diagnostic_total_bytes:
                    break
                db.execute("DELETE FROM reading_diagnostics WHERE observation_id=?",(row["observation_id"],))
                total-=row["size_bytes"]

    @staticmethod
    def _event_dto(event):
        if event is None:
            return None
        result={"observation_id":event.observation_id,"raw_m3":format_m3(event.raw_ml),
                "observed_at_ms":event.observed_at_ms,
                "calibration_revision":event.calibration_revision,"acquisition_revision":event.acquisition_revision}
        r3_identity=parse_r3_identity(event.provenance)
        if r3_identity is not None and _valid_digests(event.accepted_digests):
            result["operational_policy_id"]=r3_identity.policy_id
        if event.provenance==V2_OPERATIONAL_POLICY.serialized and _valid_digests(event.accepted_digests):
            result["operational_policy_id"]=V2_OPERATIONAL_POLICY.policy_id
        elif event.provenance==V2_CONTEXT_POLICY.serialized and _valid_digests(event.accepted_digests):
            result["operational_policy_id"]=V2_CONTEXT_POLICY.policy_id
            result["context_assisted"]=True
        elif event.provenance==V2_LAST_CENTER_POLICY.serialized and _valid_digests(event.accepted_digests,2):
            result["operational_policy_id"]=V2_LAST_CENTER_POLICY.policy_id
            result["partial_corroboration"]=True
        elif event.provenance==V2_ROLLER_POLICY.serialized and _valid_digests(event.accepted_digests,2):
            result["operational_policy_id"]=V2_ROLLER_POLICY.policy_id
            result["roller_corroboration"]=True
        elif event.provenance==V2_BOOTSTRAP_POLICY.serialized and _valid_digests(event.accepted_digests,2):
            result["operational_policy_id"]=V2_BOOTSTRAP_POLICY.policy_id
            result["manual_bootstrap"]=True
        return result

    @staticmethod
    def _attempt_rows(db,meter_id,limit,*,diagnostic_only=False):
        return db.execute("""SELECT a.*,d.optical_hint_ml,(SELECT c.raw_score_ppm FROM reading_context_evidence c WHERE c.observation_id=a.observation_id AND c.meter_id=a.meter_id) AS context_score_ppm,l.raw_score_ppm AS partial_raw_score_ppm,l.complete_last_score_ppm,l.complete_capture_index,r.raw_score_ppm AS roller_raw_score_ppm,r.last_score_ppm AS roller_last_score_ppm,r.observation_index AS roller_observation_index,r.sources AS roller_sources,b.proof AS bootstrap_proof,b.proof_sha256 AS bootstrap_sha256,(d.observation_id IS NOT NULL) AS has_diagnostic,
                    EXISTS(SELECT 1 FROM reading_digit_evidence e WHERE e.observation_id=a.observation_id) AS has_digit_evidence,
                    EXISTS(SELECT 1 FROM reading_v3_shadow s WHERE s.observation_id=a.observation_id) AS has_v3_shadow,
                    (EXISTS(SELECT 1 FROM reading_v3_shadow s WHERE s.observation_id=a.observation_id
                        AND CASE WHEN json_valid(s.metadata) THEN json_extract(s.metadata,'$.frames[#-1].reason') END='alignment_failed')
                      OR EXISTS(SELECT 1 FROM reading_digit_evidence e WHERE e.observation_id=a.observation_id
                        AND e.frame_index=(SELECT MAX(e2.frame_index) FROM reading_digit_evidence e2 WHERE e2.observation_id=a.observation_id)
                        AND CASE WHEN json_valid(e.metadata) THEN json_extract(e.metadata,'$.frame.aligned') END=0)) AS recognition_image_unavailable,
                    EXISTS(SELECT 1 FROM reading_fallback_pilot p WHERE p.observation_id=a.observation_id) AS has_fallback_pilot
                    FROM reading_attempts a LEFT JOIN reading_diagnostics d USING(observation_id)
                    LEFT JOIN reading_last_center_evidence l ON l.observation_id=a.observation_id AND l.meter_id=a.meter_id
                    LEFT JOIN reading_roller_evidence r ON r.observation_id=a.observation_id AND r.meter_id=a.meter_id
                    LEFT JOIN reading_bootstrap_evidence b ON b.observation_id=a.observation_id AND b.meter_id=a.meter_id
                    WHERE a.meter_id=? AND (?=0 OR d.observation_id IS NOT NULL) ORDER BY a.rowid DESC LIMIT ?""",(meter_id,diagnostic_only,limit)).fetchall()

    @staticmethod
    def _attempt_dto(row):
        result={"observation_id":row["observation_id"],"completed_at_ms":row["completed_at_ms"],
                "status":row["status"],"reason":row["reason"],
                "candidate_raw_m3":format_m3(row["candidate_raw_ml"]),"quality_ppm":row["quality_ppm"],
                "duration_ms":row["duration_ms"],"model_score_ppm":row["model_score_ppm"],
                "optical_hint_m3":format_m3(row["optical_hint_ml"]),
                "consecutive_failures":row["consecutive_failures"],"has_diagnostic":bool(row["has_diagnostic"]),
                "has_digit_evidence":bool(row["has_diagnostic"] and row["has_digit_evidence"])}
        if "has_v3_shadow" in row.keys() and row["has_v3_shadow"]:result["has_v3_shadow"]=True
        if row['has_diagnostic'] and row['recognition_image_unavailable']:result['recognition_image_unavailable']=True
        if "has_fallback_pilot" in row.keys() and row["has_fallback_pilot"]:result["has_fallback_pilot"]=True
        measured=normalize_stages({stage:row[name] for stage,name in _STAGE_COLUMNS.items() if row[name] is not None},row["duration_ms"])
        if measured:
            result["stage_timings_ms"]={**measured,"unmeasured":row["duration_ms"]-sum(measured.values())}
        if row["context_score_ppm"] is not None:
            result["context_assisted"]=True
            result["context_raw_score_ppm"]=row["context_score_ppm"]
        if row["partial_raw_score_ppm"] is not None:
            result["partial_corroboration"]=True
            result["partial_raw_score_ppm"]=row["partial_raw_score_ppm"]
            result["complete_last_score_ppm"]=row["complete_last_score_ppm"]
            result["complete_capture_index"]=row["complete_capture_index"]
        if row["roller_raw_score_ppm"] is not None:
            result["roller_corroboration"]=True
            for name in ("roller_raw_score_ppm","roller_last_score_ppm","roller_observation_index"):
                result[name]=row[name]
            try:
                sources=json.loads(row["roller_sources"])
                if type(sources) is list and len(sources)==8 and all(type(v) is int and v in (1,2,3) for v in sources):
                    result["roller_sources"]=sources
            except (TypeError,ValueError):pass
        encoded=row["bootstrap_proof"]
        if row["status"]=="accepted" and row["reason"]==Reason.MANUAL_BOOTSTRAP.value and type(encoded) is str and hashlib.sha256(encoded.encode()).hexdigest()==row["bootstrap_sha256"]:
            context=deserialize_bootstrap(encoded)
            if context is not None:
                proof=bootstrap_proof(context)
                result.update(manual_bootstrap=True,bootstrap_weak_score_ppm=proof.weak_score_ppm,
                    bootstrap_strong_score_ppm=proof.strong_score_ppm,bootstrap_capture_index=proof.observation_index)
        return result

    def request_anchor(self,meter_id,expected_revision):
        """One indexed metadata lookup before advancing an idle scheduler slot.

        No images, network, writes or waiting for database locks. The application
        calls this synchronously in one event-loop turn only while the target
        scheduler slot has no running attempt. Any busy/stale read fails closed.
        """
        try:
            with self.store.connect(timeout=0) as db:
                row=db.execute("""SELECT json_extract(c.document,'$.revision') AS revision,
                    json_type(c.document,'$.operation.enabled') AS enabled,
                    (SELECT a.observation_id FROM reading_attempts a INDEXED BY attempts_by_meter
                     WHERE a.meter_id=c.meter_id ORDER BY a.rowid DESC LIMIT 1) AS anchor
                    FROM meter_configuration c WHERE c.meter_id=?""",(meter_id,)).fetchone()
        except sqlite3.OperationalError:
            raise ReadingConflict("Reading state busy or unavailable; retry request") from None
        if row is None or row["revision"]!=expected_revision or row["enabled"]!="true":
            raise ReadingConflict("Configuration changed; reload before requesting a reading")
        anchor=row["anchor"]
        if anchor is not None and (not isinstance(anchor,str) or not re.fullmatch(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}",anchor)):
            raise ReadingConflict("Reading state unavailable; retry request")
        return anchor

    def overview(self,meter_id):
        snapshot=self.overview_context(meter_id)
        return None if snapshot is None else snapshot[0]

    def overview_context(self,meter_id):
        """Reading DTO plus private persisted revision/enable snapshot for display.

        Keep the configuration fence and reading metadata in the same sqlite
        read transaction. The runtime validates the generation before projecting
        an actual next due slot; storage cannot infer scheduler activity.
        """
        with self.store.connect() as db:
            db.execute("BEGIN")
            meter=db.execute("SELECT * FROM meters WHERE id=?",(meter_id,)).fetchone()
            if meter is None:
                return None
            state=load_state(db,meter_id)
            reference=reference_meta(db,meter_id)
            config=configuration_record(db,meter,state,reference)
            manual=db.execute("SELECT id FROM manual_baseline_events WHERE meter_id=? ORDER BY id DESC LIMIT 1",
                              (meter_id,)).fetchone()
            recent=self._attempt_rows(db,meter_id,1)
            diagnostic=self._attempt_rows(db,meter_id,1,diagnostic_only=True)
            result={"meter_id":meter_id,"last_accepted":self._event_dto(_last(db,meter_id)),
                    "latest_attempt":self._attempt_dto(recent[0]) if recent else None,
                    "latest_diagnostic":self._attempt_dto(diagnostic[0]) if diagnostic else None,
                    "manual_baseline_m3":config["operation"]["baseline_m3"],
                    "manual_baseline_confirmed":config["operation"]["baseline_confirmed"],
                    "manual_event_id":manual["id"] if manual else None,
                    "resume_required":requires_resume(db,meter_id,state,reference,meter["source_id"])}
            return result,config["revision"],config["operation"]["enabled"] is True

    def history_snapshot(self,meter_id,limit=100):
        if not _integer(limit,1,100):
            raise ValueError("Invalid history limit")
        with self.store.connect() as db:
            db.execute("BEGIN")
            if db.execute("SELECT 1 FROM meters WHERE id=?",(meter_id,)).fetchone() is None:
                return None
            readings=[self._event_dto(_event(row)) for row in db.execute(
                "SELECT * FROM accepted_history WHERE meter_id=? ORDER BY capture_sequence DESC LIMIT ?",
                (meter_id,min(limit,self.retention.history_count)))]
            attempts=[self._attempt_dto(row) for row in self._attempt_rows(db,meter_id,min(limit,self.retention.attempt_count))]
            return {"meter_id":meter_id,"readings":readings,"attempts":attempts}

    def reading_series(self,meter_id):
        """Bounded actual accepted physical displays, in observation-time order.

        Match existing retention's newest capture-sequence selection. Sorting
        the bounded result by time and storage row ID handles equal timestamps
        without making a query over attempts, images or manual baseline data.
        """
        with self.store.connect() as db:
            db.execute("BEGIN")
            if db.execute("SELECT 1 FROM meters WHERE id=?",(meter_id,)).fetchone() is None:
                return None
            rows=db.execute("""SELECT observed_at_ms,raw_ml FROM
                (SELECT observed_at_ms,raw_ml,rowid AS event_rowid
                 FROM accepted_history WHERE meter_id=? ORDER BY capture_sequence DESC LIMIT ?)
                ORDER BY observed_at_ms,event_rowid""",
                (meter_id,min(self.retention.history_count,10_000))).fetchall()
            # A manual replacement is a physical discontinuity, even when
            # the new display is higher. Do not generate any baseline point.
            resumes=iter(db.execute("SELECT observed_at_ms FROM reading_resumes WHERE meter_id=? ORDER BY observed_at_ms",(meter_id,)))
            resume=next(resumes,None)
            points=[]
            previous_raw=None
            for row in rows:
                stamp,raw=row["observed_at_ms"],row["raw_ml"]
                reset=False
                while resume is not None and resume["observed_at_ms"]<=stamp:
                    reset=bool(points)
                    resume=next(resumes,None)
                if previous_raw is not None and raw<previous_raw:reset=True
                # The UI's reading DTO supports UTC through year 9999, a
                # narrower display domain than SQLite or JavaScript Date.
                # Never silently skip or convert an unsupported point.
                if not _integer(stamp,0,253_402_300_799_999) or not _integer(raw):
                    raise ReadingConflict("Accepted reading series is unavailable")
                points.append({"observed_at_ms":stamp,"raw_m3":format_m3(raw),"break_before":reset})
                previous_raw=raw
            return {"meter_id":meter_id,"points":points}

    @staticmethod
    def _digit_evidence(db,meter_id,observation_id):
        rows=db.execute("""SELECT e.frame_index,e.metadata,(e.sheet IS NOT NULL) AS has_sheet
                       FROM reading_attempts a JOIN reading_diagnostics d USING(observation_id)
                       JOIN reading_digit_evidence e USING(observation_id)
                       WHERE a.meter_id=? AND a.observation_id=?
                       ORDER BY e.frame_index LIMIT ?""",(meter_id,observation_id,MAX_FRAMES+1)).fetchall()
        return evidence_envelope(rows,meter_id,observation_id)

    def digit_evidence(self,meter_id,observation_id):
        with self.store.connect() as db:
            db.execute("BEGIN")
            return self._digit_evidence(db,meter_id,observation_id)

    def digit_evidence_sheet(self,meter_id,observation_id,frame_index):
        if not _integer(frame_index,0,MAX_FRAMES-1):return None
        with self.store.connect() as db:
            db.execute("BEGIN")
            evidence=self._digit_evidence(db,meter_id,observation_id)
            if evidence is None or frame_index>=len(evidence["frames"]) or not evidence["frames"][frame_index]["has_sheet"]:
                return None
            row=db.execute("""SELECT e.sheet FROM reading_digit_evidence e
                         JOIN reading_diagnostics d USING(observation_id)
                         JOIN reading_attempts a USING(observation_id)
                         WHERE a.meter_id=? AND a.observation_id=? AND e.frame_index=?
                         AND length(e.sheet) BETWEEN 1 AND ?""",
                         (meter_id,observation_id,frame_index,MAX_SHEET_BYTES)).fetchone()
            return verified_sheet(row["sheet"]) if row else None

    def diagnostic_image(self,meter_id,observation_id,kind):
        # Only one bounded blob is materialized; caller holds image lease.
        column={"original":"d.original","overlay":"d.overlay"}.get(kind)
        if column is None:
            return None
        with self.store.connect() as db:
            row=db.execute(f"""SELECT {column} AS image FROM reading_diagnostics d JOIN reading_attempts a
                        USING(observation_id) WHERE a.meter_id=? AND d.observation_id=?""",(meter_id,observation_id)).fetchone()
        return None if row is None else verify_jpeg(row["image"])

    def last_accepted(self,meter_id)->AcceptedEvent|None:
        """Durable accepted event, never a manual baseline or rejected attempt."""
        with self.store.connect() as db:
            return _last(db,meter_id)

    def history(self,meter_id)->list[AcceptedEvent]:
        with self.store.connect() as db:
            return [_event(row) for row in db.execute("""SELECT * FROM accepted_history WHERE meter_id=?
                       ORDER BY capture_sequence DESC LIMIT ?""",(meter_id,self.retention.history_count))]

    def attempts(self,meter_id)->list[AttemptRecord]:
        with self.store.connect() as db:
            return [AttemptRecord(**{field:(bool(row[field]) if field in {"has_diagnostic","has_digit_evidence"} else row[field])
                                for field in AttemptRecord.__dataclass_fields__})
                    for row in self._attempt_rows(db,meter_id,self.retention.attempt_count)]

    def diagnostic(self,meter_id,observation_id)->DiagnosticPair|None:
        with self.store.connect() as db:
            row=db.execute("""SELECT d.original,d.overlay FROM reading_diagnostics d JOIN reading_attempts a
                       USING(observation_id) WHERE a.meter_id=? AND d.observation_id=?""",(meter_id,observation_id)).fetchone()
        return None if row is None else DiagnosticPair(verify_jpeg(row["original"]),verify_jpeg(row["overlay"]))
