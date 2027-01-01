"""Opt-in local learning examples, independent of measurement and retention."""
from __future__ import annotations

import json
import io
import math
from collections import Counter
import re
import time
from uuid import uuid4

from PIL import Image

from .calibration import (NORMALIZED, confirmed_display_bounds_ml, format_m3, orientation_frame,
                          validate_geometry, validate_orientation)
from .images import MAX_IMAGE_BYTES, VerifiedJpeg, verify_jpeg
from .consensus import Reason
from .operational_identity import V2_OPERATIONAL_POLICY, V2_CONTEXT_POLICY, V2_LAST_CENTER_POLICY, V2_ROLLER_POLICY, V2_BOOTSTRAP_POLICY, parse_r3_identity
from .volume import MAX_VOLUME_ML, parse_m3
from .training_schedule import (DEFAULT_CRON, DEFAULT_TIMEZONE, training_slot, next_training_time,
                                validate_cron, validate_timezone)

MAX_METER_COUNT = 200
MAX_TOTAL_BYTES = 64 * 1024 * 1024
MAX_GEOMETRY_BYTES = 8192
MAX_NORMAL_COUNT = 40
MAX_REVISION = (1 << 53) - 1
MAX_TIMESTAMP = 8_640_000_000_000_000
MAX_PREVIEW_SIZE = (1200,720)
MAX_PREVIEW_BYTES = 1024*1024
MAX_DISPLAY_CHARS = 20
# One bounded RGB comparison tile per calibrated roller. The fixed v1 recipe
# preserves absolute brightness and chroma; no OCR or normalization is used.
VISUAL_TILE = (16,32)
VISUAL_SIGNATURE_BYTES = 8 * 16 * 32 * 3
MAX_VISUAL_SIGNATURES = 512  # at most 6 MiB of private metadata globally
MAX_VISUAL_SOURCE_BYTES = 16 * 1024 * 1024  # one existing aligned frame, no copy

HASH = re.compile(r"[a-f0-9]{64}\Z")
UUID = re.compile(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}\Z")
# Only stable application reasons, not arbitrary adapter exception strings.
LEARNING_REASONS = frozenset(r.value for r in Reason) | frozenset((
    "prepare_error","prepare_timeout","snapshot_stale","capture_error","capture_timeout",
    "invalid_frame","frame_budget","evaluation_error","evaluation_timeout","invalid_evaluation",
    "adapter_cancelled","scheduler_error","record_unconfirmed","invalid_evidence","invalid_provisional",
    "configuration_review_required","invalid_source","camera_redirect","camera_auth","camera_http",
    "camera_timeout","camera_connection","camera_busy","image_type","image_invalid","image_size",
    "image_dimensions",
))
POLICIES = (V2_OPERATIONAL_POLICY,V2_CONTEXT_POLICY,V2_LAST_CENTER_POLICY,V2_ROLLER_POLICY,V2_BOOTSTRAP_POLICY)


class LearningConflict(ValueError):
    """Stale revision or no longer eligible mutation."""


def integer(value, minimum=0, maximum=MAX_VOLUME_ML):
    return type(value) is int and minimum <= value <= maximum


def revision(value):
    return integer(value,0,MAX_REVISION)


def canonical(document):
    return json.dumps(document,sort_keys=True,separators=(",",":"),ensure_ascii=True,allow_nan=False)


def geometry_snapshot(config):
    # Allowlist the calibrated display only; never persist private source,
    # credentials, operation/baseline, meter name or whole app configuration.
    ref=config["reference"]
    frame=orientation_frame({"width":ref["width"],"height":ref["height"]},config["orientation"])
    orientation=validate_orientation(config["orientation"])
    geometry=validate_geometry(config["digits"],config["dials"],frame,complete=True)
    resolution,_=confirmed_display_bounds_ml(geometry,frame)
    if (config["calibration_status"]!="confirmed" or config["confirmed_geometry_revision"]!=config["geometry_revision"]
            or config["resolution_ml"]!=str(resolution)):
        raise ValueError("Current confirmed calibration required")
    result={"reference":{"digest":ref["digest"],"width":ref["width"],"height":ref["height"]},
            "orientation":orientation,**geometry,"resolution_m3":format_m3(resolution),
            "weights_ml":[{"id":r["id"],"weight_ml":str(10**(r["exponent"]+6))}
                          for r in geometry["digits"]+geometry["dials"]]}
    encoded=canonical(result)
    if parse_geometry(encoded) is None:
        raise ValueError("Invalid learning geometry")
    return encoded


def parse_geometry(encoded):
    """Strict canonical metadata for the stored snapshot and private export."""
    try:
        if type(encoded) is not str or len(encoded)>MAX_GEOMETRY_BYTES or not encoded.isascii():return None
        doc=json.loads(encoded)
        if (type(doc) is not dict or set(doc)!={"reference","orientation","digits","dials","resolution_m3","weights_ml"}
                or canonical(doc)!=encoded):return None
        ref=doc["reference"]
        if (type(ref) is not dict or set(ref)!={"digest","width","height"} or type(ref["digest"]) is not str
                or not HASH.fullmatch(ref["digest"])):return None
        frame=orientation_frame({"width":ref["width"],"height":ref["height"]},doc["orientation"])
        geometry=validate_geometry(doc["digits"],doc["dials"],frame,complete=True)
        resolution,_=confirmed_display_bounds_ml(geometry,frame)
        weights=[{"id":r["id"],"weight_ml":str(10**(r["exponent"]+6))} for r in geometry["digits"]+geometry["dials"]]
        if (doc["orientation"]!=validate_orientation(doc["orientation"]) or doc["digits"]!=geometry["digits"]
                or doc["dials"]!=geometry["dials"] or doc["weights_ml"]!=weights
                or doc["resolution_m3"]!=format_m3(resolution)):return None
        return doc
    except (ValueError,TypeError,KeyError,AttributeError,OverflowError,RecursionError):
        return None


def label_value(document,value):
    raw=parse_m3(value)
    frame=orientation_frame({"width":document["reference"]["width"],"height":document["reference"]["height"]},
                            document["orientation"])
    resolution,maximum=confirmed_display_bounds_ml(document,frame)
    if raw is None or raw>maximum or raw%resolution:
        raise ValueError("Label must match the captured raw display range and resolution")
    return raw


def _roller_places(document):
    """Eight captured rollers in the exact supported physical place order."""
    if document is None or document["dials"] or len(document["digits"])!=8:return None
    digits=document["digits"]
    if not all(a["exponent"]-b["exponent"]==1 and
               a["rect"]["x"]+a["rect"]["width"]<=b["rect"]["x"]
               for a,b in zip(digits,digits[1:])):return None
    return tuple((d["id"],d["exponent"]) for d in digits)


def _display_mask(places,classes):
    if places is None or len(classes)!=len(places) or not any(c is not None for c in classes):return None
    positions={exp:str(c) if c is not None else "?" for (_,exp),c in zip(places,classes)}
    # Zeros strictly outside the calibrated place range are its positional
    # scale (not inferred missing digits). Inside the range keep every place.
    high=max(0,places[0][1]);low=min(0,places[-1][1])
    whole="".join(positions.get(e,"0") for e in range(high,-1,-1))
    fraction="".join(positions.get(e,"0") for e in range(-1,low-1,-1))
    value=whole+("."+fraction if fraction else "")
    return value if len(value)<=MAX_DISPLAY_CHARS else None


def _score_ppm(value):
    return math.floor(value*1_000_000) if type(value) in (float,int) and math.isfinite(value) and 0<=value<=1 else None


def _captured_mask(document,fence,pending,original,sequence,*,allow_nonlast=False):
    """Only matched same-frame V2 optical observations, never fused evidence.

    Legacy collection uses only the last frame; complete groups permit every
    actual position independently. No aligned pixels enter the mask logic.
    """
    from .digit_evidence import PendingDigitEvidence
    from .window_model import WindowDiagnosticObservation
    places=_roller_places(document)
    if (places is None or type(pending) is not PendingDigitEvidence or pending.aligned is not True
            or pending.alignment_reason!="aligned" or pending.capture_digest!=original.digest
            or pending.sequence!=sequence or (not allow_nonlast and sequence!=fence.last_sequence)
            or tuple((r.id,r.weight_ml,r.kind) for r in fence.layout.regions)!=
            tuple((rid,10**(exponent+6),"roller") for rid,exponent in places)
            or type(pending.observed) is not tuple or len(pending.observed)!=8):return None
    # Unique expected region IDs and exact exponents; no invented assignment.
    items={}
    for item in pending.observed:
        if type(item) is not WindowDiagnosticObservation or type(item.region_id) is not str or item.region_id in items:return None
        items[item.region_id]=item
    if set(items)!={r for r,_ in places}:return None
    ordered=[items[rid] for rid,_ in places]
    if any(type(o.exponent) is not int or o.exponent!=exponent for o,(_,exponent) in zip(ordered,places)):return None
    count=ordered[0].center_count
    if not integer(count,0,96) or any(type(o.center_count) is not int or o.center_count!=count for o in ordered):return None
    indexes=Counter(o.center_index for o in ordered if integer(o.center_index,0,95))
    if len(indexes)>count:return None
    classes=[]
    for o in ordered:
        score=_score_ppm(o.raw_confidence);presence=_score_ppm(o.center_presence)
        # Invalid offset, unknown/tied, duplicate center, low majority or
        # ambiguous/unmatched never supply a character, even under #49.
        valid=(integer(o.raw_candidate,0,9) and o.raw_reason=="visible_digit" and
               score is not None and score>500_000 and o.raw_top_score==o.raw_confidence and
               presence is not None and presence>=750_000 and
               integer(o.center_index,0,95) and indexes[o.center_index]==1 and
               o.invalid_peak is None and type(o.center_offset) in (int,float) and
               math.isfinite(o.center_offset) and -.5<=o.center_offset<=.5 and
               o.evidence.reason not in ("window_center_offset_invalid","window_center_unmatched",
                   "window_center_ambiguous","window_geometry_invalid","phase_engine_unavailable"))
        classes.append(o.raw_candidate if valid else None)
    return _display_mask(places,classes)


def _legacy_mask(row):
    """Derive only from validated retained same-observation last-frame metadata."""
    from .digit_evidence import parse_frame
    geometry=parse_geometry(row["geometry"]);places=_roller_places(geometry)
    evidence=parse_frame(row["metadata"])
    if (places is None or evidence is None or evidence["meter_id"]!=row["meter_id"]
            or evidence["observation_id"]!=row["observation_id"]
            or evidence["calibration_revision"]!=row["calibration_revision"]
            or evidence["acquisition_revision"]!=row["acquisition_revision"]):return None
    frame=evidence["frame"]
    if (frame["capture_digest"]!=row["sha256"] or frame["capture_sequence"]!=str(row["capture_sequence"])
            or frame["frame_index"]!=row["frame_index"] or frame["aligned"] is not True
            or frame["alignment_reason"]!="aligned" or tuple((d["region_id"],d["exponent"]) for d in frame["digits"])!=places):return None
    count=frame["center_count"]
    indexes=Counter(d["center_index"] for d in frame["digits"] if d["center_index"] is not None)
    if not integer(count,0,96) or len(indexes)>count:return None
    classes=[]
    for d in frame["digits"]:
        valid=(d["reason"] in ("raw_digit","low_raw_score","context_supported","roller_single_source")
               and integer(d["candidate"],0,9) and integer(d["raw_score_ppm"],500_001,1_000_000)
               and integer(d["center_presence_ppm"],750_000,1_000_000)
               and integer(d["center_index"],0,95) and indexes[d["center_index"]]==1)
        classes.append(d["candidate"] if valid else None)
    return _display_mask(places,classes)


def migrate_learning_display(db):
    """v13 -> v14. Preserve existing labels; exact available pending evidence only."""
    if "suggested_display" not in {r[1] for r in db.execute("PRAGMA table_info(learning_examples)")}:
        db.execute("""ALTER TABLE learning_examples ADD COLUMN suggested_display TEXT
                      CHECK(suggested_display IS NULL OR length(suggested_display) BETWEEN 1 AND 20)""")
    # Existing diagnostics retain at most 50 pairs per meter plus a separate
    # global byte cap, with up to 10 frames each. Only the exact last frame of
    # each retained pair is eligible; no images read, no current calibration
    # or model, no inference at upgrade. Skip legacy derivation entirely if
    # the bounded metadata query finds more than 500 candidate pairs.
    # Start with the small retained diagnostic table, then indexed exact
    # parent/example lookups; never scan all historical learning examples.
    frames=db.execute("""SELECT observation_id,frame_index,metadata FROM reading_digit_evidence d
        WHERE d.frame_index=(SELECT max(x.frame_index) FROM reading_digit_evidence x
                             WHERE x.observation_id=d.observation_id)
          AND length(d.metadata) BETWEEN 1 AND 8192 LIMIT 501""").fetchall()
    if len(frames)>500:return
    for frame in frames:
        example=db.execute("""SELECT e.id,e.meter_id,e.observation_id,e.geometry,e.sha256,
             e.capture_sequence,e.calibration_revision,e.acquisition_revision
            FROM reading_attempts a JOIN learning_examples e
                ON e.meter_id=a.meter_id AND e.observation_id=a.observation_id
            WHERE a.observation_id=? AND e.status='pending' AND e.suggested_display IS NULL
              AND e.attempt_completed_at_ms=a.completed_at_ms AND e.attempt_status=a.status
              AND length(e.geometry) BETWEEN 1 AND 8192""",(frame["observation_id"],)).fetchone()
        if example is None:continue
        row={**dict(example),"frame_index":frame["frame_index"],"metadata":frame["metadata"]}
        try:mask=_legacy_mask(row)
        except Exception:mask=None
        if mask is not None:
            db.execute("UPDATE learning_examples SET suggested_display=? WHERE id=?",(mask,row["id"]))


def learning_visual_signature(document, config, fence, pending, original, sequence,*,allow_nonlast=False):
    """Derived only from the actual same, verified aligned capture.

    No alignment rerun, image fetch or label inference. An unsupported,
    unavailable, or oversized frame does not participate in near deduplication.
    """
    from .digit_evidence import PendingDigitEvidence
    from .region_crop import confirmed_geometry, crop_region
    places=_roller_places(document)
    if (places is None or type(pending) is not PendingDigitEvidence or pending.aligned is not True
            or pending.alignment_reason!="aligned" or pending.capture_digest!=original.digest
            or pending.sequence!=sequence or (not allow_nonlast and sequence!=fence.last_sequence)
            or tuple((r.id,r.weight_ml,r.kind) for r in fence.layout.regions)!=
                tuple((rid,10**(exponent+6),"roller") for rid,exponent in places)):
        return None
    image=pending.aligned_image
    if (not isinstance(image,Image.Image) or image.mode!="RGB" or
            image.width*image.height*4>MAX_VISUAL_SOURCE_BYTES):return None
    try:
        frame,geometry=confirmed_geometry(config)
        chunks=[]
        for region in geometry["digits"]:
            crop,_,_=crop_region(image,frame,region["rect"])
            # Very tiny regions cannot preserve detailed roller changes.
            if crop.width<16 or crop.height<32:return None
            chunks.append(crop.resize(VISUAL_TILE,Image.Resampling.LANCZOS).tobytes())
        signature=b"".join(chunks)
        return signature if len(signature)==VISUAL_SIGNATURE_BYTES else None
    except Exception:
        return None


def visually_near_duplicate(a,b):
    """Conservative per-roller *and* local-block similarity, absolute RGB.

    A small mean over the entire strip could hide a changed last digit.
    Localized motion, new reflections, exposure or colour changes must not
    get lost in the seven unchanged rollers. Missing/malformed evidence
    is incomparable, never a match. Thresholds are deliberately tight.
    """
    if (type(a) is not bytes or type(b) is not bytes or
            len(a)!=VISUAL_SIGNATURE_BYTES or len(b)!=VISUAL_SIGNATURE_BYTES):return False
    if a==b:return True
    import numpy as np
    shape=(8,32,16,3)
    diff=np.abs(np.frombuffer(a,dtype=np.uint8).astype(np.int16)-np.frombuffer(b,dtype=np.uint8).astype(np.int16)).reshape(shape)
    # Per wheel/channel and each 4x4 pixel block. The strongest channel
    # matters for red digits, and a single bright specular region is kept.
    if int(diff.max())>35 or np.any(diff.mean(axis=(1,2))>3.25):return False
    blocks=diff.reshape(8,8,4,4,4,3).mean(axis=(2,4))
    return bool(np.all(blocks<=8))


def migrate_learning_visual_signature(db):
    """Optional additive metadata; never backfill, regroup or delete old rows."""
    if "visual_signature_v1" not in {r[1] for r in db.execute("PRAGMA table_info(learning_examples)")}:
        db.execute(f"""ALTER TABLE learning_examples ADD COLUMN visual_signature_v1 BLOB
            CHECK(visual_signature_v1 IS NULL OR (typeof(visual_signature_v1)='blob' AND length(visual_signature_v1)={VISUAL_SIGNATURE_BYTES}))""")
    db.execute("""CREATE INDEX IF NOT EXISTS learning_visual_v1 ON learning_examples(
        meter_id,calibration_revision,acquisition_revision,attempt_status,attempt_reason)
        WHERE visual_signature_v1 IS NOT NULL""")


def render_learning_preview(original,document):
    """Geometry-only crop in captured EXIF upright + calibrated rotation.

    Reference-sized capture only. This is not a registered observation, and
    its differently encoded JPEG is never substituted for the original.
    """
    from .vision import oriented_image
    try:
        if (type(original) is not VerifiedJpeg or document is None or
            (original.width,original.height)!=(document["reference"]["width"],document["reference"]["height"])):return None
        upright=oriented_image(original,document["orientation"])
        width,height=upright.size
        rectangles=[r["rect"] for r in document["digits"]+document["dials"]]
        left=min(r["x"] for r in rectangles)*width//NORMALIZED
        top=min(r["y"] for r in rectangles)*height//NORMALIZED
        right=(max(r["x"]+r["width"] for r in rectangles)*width+NORMALIZED-1)//NORMALIZED
        bottom=(max(r["y"]+r["height"] for r in rectangles)*height+NORMALIZED-1)//NORMALIZED
        padding=max(6,min(64,round(min(right-left,bottom-top)*.12)))
        crop=upright.crop((max(0,left-padding),max(0,top-padding),
                           min(width,right+padding),min(height,bottom+padding)))
        crop.thumbnail(MAX_PREVIEW_SIZE,Image.Resampling.LANCZOS)
        for quality in (85,70):
            out=io.BytesIO();crop.save(out,"JPEG",quality=quality)
            data=out.getvalue()
            if len(data)<=MAX_PREVIEW_BYTES:return verify_jpeg(data)
    except Exception:
        return None
    return None


def create_learning_tables(db):
    db.execute("""CREATE TABLE IF NOT EXISTS learning_settings(
        meter_id TEXT PRIMARY KEY REFERENCES meters(id) ON DELETE CASCADE,
        enabled INTEGER NOT NULL CHECK(enabled IN (0,1)),
        revision INTEGER NOT NULL CHECK(revision>=0))""")
    db.execute("""CREATE TABLE IF NOT EXISTS learning_examples(
        id TEXT PRIMARY KEY, meter_id TEXT NOT NULL REFERENCES meters(id) ON DELETE CASCADE,
        revision INTEGER NOT NULL DEFAULT 0 CHECK(revision>=0),
        status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','confirmed','uncertain')),
        label_ml INTEGER CHECK(label_ml>=0),
        suggested_ml INTEGER CHECK(suggested_ml>=0),
        suggested_display TEXT CHECK(suggested_display IS NULL OR length(suggested_display) BETWEEN 1 AND 20),
        resolution_ml INTEGER NOT NULL CHECK(resolution_ml>0),
        observation_id TEXT NOT NULL, attempt_status TEXT NOT NULL CHECK(attempt_status IN ('accepted','rejected','provisional','failed')),
        attempt_reason TEXT NOT NULL CHECK(length(attempt_reason) BETWEEN 1 AND 64),
        attempt_completed_at_ms INTEGER NOT NULL CHECK(attempt_completed_at_ms>=0),
        capture_sequence INTEGER NOT NULL CHECK(capture_sequence>0),
        capture_observed_at_ms INTEGER NOT NULL CHECK(capture_observed_at_ms>=0),
        capture_clock_verified INTEGER NOT NULL CHECK(capture_clock_verified IN (0,1)),
        sha256 TEXT NOT NULL CHECK(length(sha256)=64), width INTEGER NOT NULL CHECK(width BETWEEN 1 AND 4096),
        height INTEGER NOT NULL CHECK(height BETWEEN 1 AND 4096),
        image BLOB NOT NULL, image_bytes INTEGER NOT NULL CHECK(image_bytes=length(image) AND image_bytes BETWEEN 1 AND 5242880),
        calibration_revision TEXT NOT NULL CHECK(length(calibration_revision)=64),
        acquisition_revision TEXT NOT NULL CHECK(length(acquisition_revision)=64),
        geometry TEXT NOT NULL CHECK(length(geometry)<=8192),
        provenance TEXT CHECK(provenance IS NULL OR length(provenance)<=128),
        normal_total_ml INTEGER CHECK(normal_total_ml>=0),
        CHECK((status='confirmed')=(label_ml IS NOT NULL)),
        UNIQUE(meter_id,sha256), UNIQUE(meter_id,observation_id))""")
    db.execute("CREATE INDEX IF NOT EXISTS learning_meter ON learning_examples(meter_id,attempt_completed_at_ms DESC)")
    db.execute("CREATE INDEX IF NOT EXISTS learning_bytes ON learning_examples(image_bytes)")
    db.execute("CREATE INDEX IF NOT EXISTS learning_normal ON learning_examples(meter_id,normal_total_ml)")



def migrate_learning_bursts(db):
    """v18 -> v19: transactionally preserve old examples/labels and image bytes."""
    db.execute("""CREATE TABLE IF NOT EXISTS learning_bursts(
        meter_id TEXT NOT NULL REFERENCES meters(id) ON DELETE CASCADE,
        observation_id TEXT NOT NULL,
        metadata TEXT NOT NULL CHECK(typeof(metadata)='text' AND length(CAST(metadata AS BLOB)) BETWEEN 1 AND 16384),
        shadow_metadata TEXT CHECK(shadow_metadata IS NULL OR (typeof(shadow_metadata)='text' AND length(CAST(shadow_metadata AS BLOB)) BETWEEN 1 AND 16384)),
        PRIMARY KEY(meter_id,observation_id))""")
    if 'burst_index' not in {r[1] for r in db.execute('PRAGMA table_info(learning_examples)')}:
        db.execute("""CREATE TABLE learning_examples_v19(
            id TEXT PRIMARY KEY, meter_id TEXT NOT NULL REFERENCES meters(id) ON DELETE CASCADE,
            revision INTEGER NOT NULL DEFAULT 0 CHECK(revision>=0),
            status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','confirmed','uncertain')),
            label_ml INTEGER CHECK(label_ml>=0),
            suggested_ml INTEGER CHECK(suggested_ml>=0),
            suggested_display TEXT CHECK(suggested_display IS NULL OR length(suggested_display) BETWEEN 1 AND 20),
            resolution_ml INTEGER NOT NULL CHECK(resolution_ml>0),
            observation_id TEXT NOT NULL, attempt_status TEXT NOT NULL CHECK(attempt_status IN ('accepted','rejected','provisional','failed')),
            attempt_reason TEXT NOT NULL CHECK(length(attempt_reason) BETWEEN 1 AND 64),
            attempt_completed_at_ms INTEGER NOT NULL CHECK(attempt_completed_at_ms>=0),
            capture_sequence INTEGER NOT NULL CHECK(capture_sequence>0),
            capture_observed_at_ms INTEGER NOT NULL CHECK(capture_observed_at_ms>=0),
            capture_clock_verified INTEGER NOT NULL CHECK(capture_clock_verified IN (0,1)),
            sha256 TEXT NOT NULL CHECK(length(sha256)=64), width INTEGER NOT NULL CHECK(width BETWEEN 1 AND 4096),
            height INTEGER NOT NULL CHECK(height BETWEEN 1 AND 4096),
            image BLOB NOT NULL, image_bytes INTEGER NOT NULL CHECK(image_bytes=length(image) AND image_bytes BETWEEN 1 AND 5242880),
            calibration_revision TEXT NOT NULL CHECK(length(calibration_revision)=64),
            acquisition_revision TEXT NOT NULL CHECK(length(acquisition_revision)=64),
            geometry TEXT NOT NULL CHECK(length(geometry)<=8192),
            provenance TEXT CHECK(provenance IS NULL OR length(provenance)<=128),
            normal_total_ml INTEGER CHECK(normal_total_ml>=0),
            visual_signature_v1 BLOB CHECK(visual_signature_v1 IS NULL OR (typeof(visual_signature_v1)='blob' AND length(visual_signature_v1)=12288)),
            burst_index INTEGER, burst_expected_count INTEGER, burst_actual_count INTEGER,
            raw_metadata TEXT CHECK(raw_metadata IS NULL OR (typeof(raw_metadata)='text' AND length(CAST(raw_metadata AS BLOB)) BETWEEN 1 AND 8192)),
            CHECK((burst_index IS NULL AND burst_expected_count IS NULL AND burst_actual_count IS NULL AND raw_metadata IS NULL)
               OR (typeof(burst_index)='integer' AND typeof(burst_expected_count)='integer' AND typeof(burst_actual_count)='integer'
                 AND burst_expected_count BETWEEN 2 AND 10 AND burst_actual_count BETWEEN 1 AND burst_expected_count
                 AND burst_index BETWEEN 0 AND burst_actual_count-1)),
            CHECK((status='confirmed')=(label_ml IS NOT NULL)),
            UNIQUE(meter_id,observation_id,capture_sequence), UNIQUE(meter_id,observation_id,burst_index))""")
        columns="""id,meter_id,revision,status,label_ml,suggested_ml,suggested_display,resolution_ml,observation_id,
            attempt_status,attempt_reason,attempt_completed_at_ms,capture_sequence,capture_observed_at_ms,capture_clock_verified,
            sha256,width,height,image,image_bytes,calibration_revision,acquisition_revision,geometry,provenance,normal_total_ml,visual_signature_v1"""
        db.execute(f"INSERT INTO learning_examples_v19({columns}) SELECT {columns} FROM learning_examples")
        db.execute("DROP TABLE learning_examples")
        db.execute("ALTER TABLE learning_examples_v19 RENAME TO learning_examples")
    db.execute("CREATE INDEX IF NOT EXISTS learning_meter ON learning_examples(meter_id,attempt_completed_at_ms DESC)")
    db.execute("CREATE INDEX IF NOT EXISTS learning_bytes ON learning_examples(image_bytes)")
    db.execute("CREATE INDEX IF NOT EXISTS learning_normal ON learning_examples(meter_id,normal_total_ml)")
    db.execute("CREATE INDEX IF NOT EXISTS learning_sha ON learning_examples(meter_id,sha256)")
    db.execute("""CREATE INDEX IF NOT EXISTS learning_visual_v1 ON learning_examples(
        meter_id,calibration_revision,acquisition_revision,attempt_status,attempt_reason)
        WHERE visual_signature_v1 IS NOT NULL""")
    db.execute("""CREATE TRIGGER IF NOT EXISTS learning_burst_parent BEFORE INSERT ON learning_examples
        WHEN NEW.burst_index IS NOT NULL AND NOT EXISTS(SELECT 1 FROM learning_bursts b WHERE b.meter_id=NEW.meter_id AND b.observation_id=NEW.observation_id)
        BEGIN SELECT RAISE(ABORT,'Learning burst parent missing'); END""")
    db.execute("""CREATE TRIGGER IF NOT EXISTS learning_burst_cleanup AFTER DELETE ON learning_examples
        WHEN OLD.burst_index IS NOT NULL AND NOT EXISTS(SELECT 1 FROM learning_examples e
            WHERE e.meter_id=OLD.meter_id AND e.observation_id=OLD.observation_id AND e.burst_index IS NOT NULL)
        BEGIN DELETE FROM learning_bursts WHERE meter_id=OLD.meter_id AND observation_id=OLD.observation_id; END""")

_FIELDS="""id,status,revision,attempt_status,attempt_reason,attempt_completed_at_ms,
           sha256,width,height,suggested_ml,suggested_display,label_ml,resolution_ml,
           observation_id,capture_sequence,burst_index,burst_expected_count,burst_actual_count"""


def migrate_learning_schedule(db):
    """v21 -> v22; additive. Existing settings, labels and images remain intact."""
    columns = {r[1] for r in db.execute("PRAGMA table_info(learning_settings)")}
    for name, declaration in (
        ("schedule_cron", "TEXT NOT NULL DEFAULT '*/30 4-21 * * *' CHECK(length(schedule_cron) BETWEEN 1 AND 128)"),
        ("schedule_timezone", "TEXT NOT NULL DEFAULT 'local' CHECK(length(schedule_timezone) BETWEEN 1 AND 64)"),
        ("sampled_slot_ms", "INTEGER CHECK(sampled_slot_ms IS NULL OR (typeof(sampled_slot_ms)='integer' AND sampled_slot_ms>=0))"),
    ):
        if name not in columns:
            db.execute(f"ALTER TABLE learning_settings ADD COLUMN {name} {declaration}")


def example_dto(row):
    display=row["suggested_display"]
    if (type(display) is not str or len(display)>MAX_DISPLAY_CHARS or
            not re.fullmatch(r"[0-9?]{1,13}(?:\.[0-9?]{1,6})?",display) or
            not any(c in "0123456789" for c in display)):
        display=None
    fallback = ({"previous_raw_m3":format_m3(row["previous_raw_ml"]),
                 "previous_reading_at_ms":row["previous_reading_at_ms"]}
                if "previous_raw_ml" in row.keys() else {})
    burst=({"observation_id":row["observation_id"],"capture_sequence":str(row["capture_sequence"]),
            "burst_index":row["burst_index"],"burst_expected_count":row["burst_expected_count"],
            "burst_actual_count":row["burst_actual_count"]} if "burst_index" in row.keys() and row["burst_index"] is not None else {})
    return {"id":row["id"],"status":row["status"],"revision":row["revision"],
            "attempt_status":row["attempt_status"],"attempt_reason":row["attempt_reason"],
            "attempt_completed_at_ms":row["attempt_completed_at_ms"],"sha256":row["sha256"],
            "width":row["width"],"height":row["height"],"suggested_raw_m3":format_m3(row["suggested_ml"]),
            "suggested_display":display,
            "label_m3":format_m3(row["label_ml"]),"resolution_m3":format_m3(row["resolution_ml"]),**fallback,**burst}


class LearningStore:
    def __init__(self,store):
        self.store=store

    @staticmethod
    def _setting(db,meter):
        row=db.execute("SELECT enabled,revision,schedule_cron,schedule_timezone,sampled_slot_ms FROM learning_settings WHERE meter_id=?",(meter,)).fetchone()
        return ((bool(row["enabled"]),row["revision"],row["schedule_cron"],row["schedule_timezone"],row["sampled_slot_ms"])
                if row else (False,0,DEFAULT_CRON,DEFAULT_TIMEZONE,None))

    @staticmethod
    def _available_slot(cron,zone,watermark,started_ms,*,capture_times=()):
        slot=training_slot(cron,zone,started_ms,capture_times=capture_times)
        return slot if slot is not None and (watermark is None or slot>watermark) else None

    @staticmethod
    def _sampled(db,meter,slot):
        # Same transaction as the retained image(s). Deleting the images or a
        # process restart must not reopen an already-consumed schedule window.
        db.execute("UPDATE learning_settings SET sampled_slot_ms=? WHERE meter_id=?",(slot,meter))

    @staticmethod
    def _usage(db,meter):
        count,pending=db.execute("""SELECT count(*),coalesce(sum(status='pending'),0)
                                    FROM learning_examples WHERE meter_id=?""",(meter,)).fetchone()
        total=db.execute("SELECT coalesce(sum(image_bytes),0) FROM learning_examples").fetchone()[0]
        return pending,{"meter_count":count,"max_meter_count":MAX_METER_COUNT,"total_image_bytes":total,
                        "max_total_image_bytes":MAX_TOTAL_BYTES,"full":count>=MAX_METER_COUNT or total>=MAX_TOTAL_BYTES}

    def _snapshot(self,db,meter,examples):
        if db.execute("SELECT 1 FROM meters WHERE id=?",(meter,)).fetchone() is None:return None
        enabled,rev,cron,zone,watermark=self._setting(db,meter)
        pending,usage=self._usage(db,meter)
        result={"meter_id":meter,"enabled":enabled,"revision":rev,"pending_count":pending,"usage":usage,
                "schedule_cron":cron,"schedule_timezone":zone,
                "schedule_next_local":next_training_time(cron,zone,time.time_ns()//1_000_000,after_slot=watermark)}
        if examples:
            # The fallback is display-only, never an optical estimate or label.
            # Only an actual earlier accepted observation for this exact meter
            # and capture configuration may be suggested; never a future value,
            # manual baseline, cumulative rollover total, or other meter.
            rows=db.execute(f"""SELECT {",".join("l."+field.strip() for field in _FIELDS.split(","))},h.raw_ml AS previous_raw_ml,
                h.observed_at_ms AS previous_reading_at_ms FROM learning_examples l
                LEFT JOIN accepted_history h ON h.observation_id=(
                    SELECT p.observation_id FROM accepted_history p
                    WHERE p.meter_id=l.meter_id AND l.suggested_ml IS NULL AND l.status!='confirmed'
                    AND p.calibration_revision=l.calibration_revision
                    AND p.acquisition_revision=l.acquisition_revision
                    AND p.observation_id!=l.observation_id
                    AND p.capture_sequence<l.capture_sequence
                    AND p.observed_at_ms<=l.capture_observed_at_ms
                    AND p.raw_ml%l.resolution_ml=0
                    ORDER BY p.capture_sequence DESC LIMIT 1)
                WHERE l.meter_id=?
                ORDER BY l.attempt_completed_at_ms DESC,l.rowid DESC LIMIT ?""",(meter,MAX_METER_COUNT)).fetchall()
            result["examples"]=[example_dto(r) for r in rows]
        return result

    def snapshot(self,meter,examples=True):
        with self.store.connect() as db:
            db.execute("BEGIN")
            return self._snapshot(db,meter,examples)

    def opt_in(self,meter,started_ms=None):
        """Nonwaiting optional token sampled before the first capture; fail closed."""
        if started_ms is None:started_ms=time.time_ns()//1_000_000
        try:
            with self.store.connect(timeout=0) as db:
                enabled,rev,cron,zone,watermark=self._setting(db,meter)
                return rev if (enabled and revision(rev) and self._available_slot(cron,zone,watermark,started_ms) is not None) else None
        except Exception:
            return None

    def configure(self,meter,expected_revision,enabled,schedule_cron=None,schedule_timezone=None):
        if not revision(expected_revision) or type(enabled) is not bool:raise ValueError("Invalid learning setting")
        if (schedule_cron is None)!=(schedule_timezone is None):raise ValueError("Explicit training schedule and timezone required")
        if schedule_cron is not None:
            schedule_cron=validate_cron(schedule_cron);schedule_timezone=validate_timezone(schedule_timezone)
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM meters WHERE id=?",(meter,)).fetchone() is None:return None
            previous,rev,cron,zone,_=self._setting(db,meter)
            if rev!=expected_revision:raise LearningConflict("Learning setting changed; reload")
            new_cron=cron if schedule_cron is None else schedule_cron
            new_zone=zone if schedule_timezone is None else schedule_timezone
            if (enabled,new_cron,new_zone)!=(previous,cron,zone):
                if rev>=MAX_REVISION:raise LearningConflict("Learning setting revision exhausted")
                db.execute("""INSERT INTO learning_settings(meter_id,enabled,revision,schedule_cron,schedule_timezone) VALUES(?,?,?,?,?)
                    ON CONFLICT(meter_id) DO UPDATE SET enabled=excluded.enabled,revision=excluded.revision,
                        schedule_cron=excluded.schedule_cron,schedule_timezone=excluded.schedule_timezone""",
                    (meter,int(enabled),rev+1,new_cron,new_zone))
            return self._snapshot(db,meter,False)

    def _label_row(self,db,meter,eid):
        return db.execute(f"SELECT {_FIELDS},geometry FROM learning_examples WHERE meter_id=? AND id=?",
                          (meter,eid)).fetchone()

    def label(self,meter,eid,expected_revision,status,value):
        if not revision(expected_revision) or status not in ("confirmed","uncertain"):
            raise ValueError("Invalid learning label")
        if (status=="confirmed" and type(value) is not str) or (status=="uncertain" and value is not None):
            raise ValueError("Explicit confirmed raw label or unset uncertain label required")
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row=self._label_row(db,meter,eid)
            if row is None:return None
            if row["revision"]!=expected_revision or expected_revision>=MAX_REVISION:
                raise LearningConflict("Learning example changed; reload")
            geometry=parse_geometry(row["geometry"])
            if geometry is None:raise LearningConflict("Captured geometry unavailable")
            raw=label_value(geometry,value) if status=="confirmed" else None
            db.execute("UPDATE learning_examples SET revision=revision+1,status=?,label_ml=? WHERE meter_id=? AND id=?",
                       (status,raw,meter,eid))
            return example_dto(self._label_row(db,meter,eid))

    def delete(self,meter,eid,expected_revision):
        if not revision(expected_revision):raise ValueError("Invalid learning example revision")
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row=db.execute("SELECT revision FROM learning_examples WHERE meter_id=? AND id=?",(meter,eid)).fetchone()
            if row is None:return False
            if row["revision"]!=expected_revision:raise LearningConflict("Learning example changed; reload")
            db.execute("DELETE FROM learning_examples WHERE meter_id=? AND id=?",(meter,eid))
            return True

    @staticmethod
    def _deletion_revisions(examples):
        if (type(examples) is not list or not 1<=len(examples)<=MAX_METER_COUNT
                or any(type(e) is not dict or set(e)!={"id","expected_revision"} or type(e["id"]) is not str
                       or not UUID.fullmatch(e["id"]) or not revision(e["expected_revision"]) for e in examples)
                or len({e["id"] for e in examples})!=len(examples)):
            raise ValueError("Explicit unique example IDs and revisions required")
        return {e["id"]:e["expected_revision"] for e in examples}

    def delete_confirmed(self,meter,examples):
        self._deletion_revisions(examples)
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM meters WHERE id=?",(meter,)).fetchone() is None:return None
            for e in examples:
                row=db.execute("SELECT status,revision FROM learning_examples WHERE meter_id=? AND id=?",
                               (meter,e["id"])).fetchone()
                if row is None or row["status"]!="confirmed" or row["revision"]!=e["expected_revision"]:
                    raise LearningConflict("Confirmed examples changed; reload before deleting")
            db.executemany("DELETE FROM learning_examples WHERE meter_id=? AND id=?",
                           [(meter,e["id"]) for e in examples])
            return self._snapshot(db,meter,False)

    def delete_all(self,meter,examples):
        """Remove only the full, exact meter snapshot expressly confirmed by the user."""
        expected=self._deletion_revisions(examples)
        with self.store.connect() as db:
            # Exclude collection and labeling writers from the check-and-delete transaction.
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM meters WHERE id=?",(meter,)).fetchone() is None:return None
            rows=db.execute("SELECT id,revision FROM learning_examples WHERE meter_id=? LIMIT ?",
                            (meter,MAX_METER_COUNT+1)).fetchall()
            current={row["id"]:row["revision"] for row in rows}
            if current!=expected:
                raise LearningConflict("Training examples changed; reload before deleting")
            db.executemany("DELETE FROM learning_examples WHERE meter_id=? AND id=?",
                           [(meter,eid) for eid in expected])
            return self._snapshot(db,meter,False)

    def image(self,meter,eid):
        with self.store.connect() as db:
            row=db.execute("""SELECT image,sha256,width,height,image_bytes FROM learning_examples WHERE meter_id=?
                AND id=? AND image_bytes=length(image) AND image_bytes BETWEEN 1 AND ?""",
                (meter,eid,MAX_IMAGE_BYTES)).fetchone()
        if row is None:return None
        try:
            image=verify_jpeg(row["image"])
            return image if (image.digest,image.width,image.height)==(row["sha256"],row["width"],row["height"]) else None
        except Exception:return None

    def preview(self,meter,eid):
        with self.store.connect() as db:
            row=db.execute("""SELECT image,sha256,width,height,geometry FROM learning_examples WHERE meter_id=?
                AND id=? AND image_bytes=length(image) AND image_bytes BETWEEN 1 AND ?
                AND length(geometry) BETWEEN 1 AND ?""",(meter,eid,MAX_IMAGE_BYTES,MAX_GEOMETRY_BYTES)).fetchone()
        if row is None:return None
        try:
            image=verify_jpeg(row["image"])
            if (image.digest,image.width,image.height)!=(row["sha256"],row["width"],row["height"]):return None
            result=render_learning_preview(image,parse_geometry(row["geometry"]))
            return (result,image.digest) if result is not None else None
        except Exception:return None

    def collect(self,fence,config,token,original,*,sequence,captured_at_ms,clock_verified,completed_at_ms,
                deadline,allowed=lambda:True,pending=None):
        """Best effort, called only after mandatory durable record; no waiting writer."""
        def current():return time.monotonic()<deadline and allowed()
        if (not revision(token) or type(original) is not VerifiedJpeg or not integer(captured_at_ms,0,MAX_TIMESTAMP)
                or not integer(completed_at_ms,0,MAX_TIMESTAMP) or type(clock_verified) is not bool or not current()):
            return False
        try:
            from .reading_store import AttemptFence, _context, _event
            from .configuration import configuration_record,load_state,reference_meta
            if (not isinstance(fence,AttemptFence) or not integer(sequence,fence.first_sequence,fence.last_sequence)
                    or verify_jpeg(original.data)!=original):return False
            geometry=geometry_snapshot(config)
            document=parse_geometry(geometry)
            resolution=parse_m3(document["resolution_m3"])
            if (resolution!=fence.layout.resolution_ml or document["reference"]["digest"]!=fence.reference_digest
                    or config["revision"]!=fence.generation or config["geometry_revision"]!=fence.geometry_revision
                    or not current()):return False
            try:display=_captured_mask(document,fence,pending,original,sequence)
            except Exception:display=None
            # Only the existing bounded aligned last frame may be used. No
            # original JPEG re-alignment or decoding for the comparison.
            try:visual=learning_visual_signature(document,config,fence,pending,original,sequence)
            except Exception:visual=None
            pending=None
            if not current():return False
            meter=fence.snapshot.meter_id
            with self.store.optional_write(deadline,current) as db:
                if db is None:return False
                enabled,rev,cron,zone,watermark=self._setting(db,meter)
                if not enabled or rev!=token:return False
                slot=self._available_slot(cron,zone,watermark,captured_at_ms)
                if slot is None:return False
                context=_context(db,meter,fence.generation,fence.layout.capacity_ml)
                if (context.layout!=fence.layout or context.acquisition_revision!=fence.snapshot.acquisition_revision
                        or context.source_revision!=fence.source_revision or context.reference_digest!=fence.reference_digest
                        or context.manual_event_id!=fence.manual_event_id or context.geometry_revision!=fence.geometry_revision):
                    return False
                # Compare the exact captured whitelist against the same
                # current persisted revision, not just shape/layout weights.
                meter_row=db.execute("SELECT * FROM meters WHERE id=?",(meter,)).fetchone()
                if (meter_row is None or geometry_snapshot(configuration_record(
                        db,meter_row,load_state(db,meter),reference_meta(db,meter)))!=geometry):
                    return False
                parent=db.execute("""SELECT a.status,a.reason,a.completed_at_ms,d.optical_hint_ml
                   FROM reading_attempts a JOIN reading_diagnostics d USING(observation_id)
                   WHERE a.meter_id=? AND a.observation_id=? AND d.original=?""",
                    (meter,fence.observation_id,original.data)).fetchone()
                if (parent is None or parent["completed_at_ms"]!=completed_at_ms
                        or parent["reason"] not in LEARNING_REASONS or not current()):return False
                if db.execute("SELECT 1 FROM learning_examples WHERE meter_id=? AND (sha256=? OR observation_id=?)",
                              (meter,original.digest,fence.observation_id)).fetchone():return False
                _,usage=self._usage(db,meter)
                if usage["full"] or usage["total_image_bytes"]+len(original.data)>MAX_TOTAL_BYTES:return False
                event=_event(db.execute("SELECT * FROM accepted_history WHERE meter_id=? AND observation_id=?",
                                        (meter,fence.observation_id)).fetchone())
                suggestion=None;policy=None;normal=None
                if parent["status"]=="accepted":
                    if (event is None or event.calibration_revision!=fence.snapshot.calibration_revision
                            or event.acquisition_revision!=fence.snapshot.acquisition_revision):return False
                    policy=next((p.policy_id for p in POLICIES if event.provenance==p.serialized),None)
                    if parse_r3_identity(event.provenance) is not None:policy=parse_r3_identity(event.provenance).policy_id
                    if policy not in (V2_CONTEXT_POLICY.policy_id,V2_LAST_CENTER_POLICY.policy_id,V2_ROLLER_POLICY.policy_id,V2_BOOTSTRAP_POLICY.policy_id):
                        normal=event.total_ml
                        count,duplicate=db.execute("""SELECT count(*),coalesce(sum(normal_total_ml=?),0)
                            FROM learning_examples WHERE meter_id=? AND normal_total_ml IS NOT NULL""",
                            (normal,meter)).fetchone()
                        if count>=MAX_NORMAL_COUNT or duplicate:return False
                    # Exact native complete reading from the actual retained
                    # frame only. Context-assisted/partial/per-roller frames never suggest.
                    if (policy==V2_OPERATIONAL_POLICY.policy_id and sequence==fence.last_sequence
                            and event.capture_sequence==sequence and event.observed_at_ms==captured_at_ms and event.accepted_digests
                            and event.accepted_digests[-1]==original.digest):
                        suggestion=event.raw_ml
                elif parent["status"]=="rejected" and sequence==fence.last_sequence:
                    # Stored optical hint was independently bound to this pair
                    # by the mandatory reading writer, not a consensus value.
                    suggestion=parent["optical_hint_ml"]
                if suggestion is not None:
                    try:
                        if label_value(document,format_m3(suggestion))!=suggestion:suggestion=None
                    except ValueError:suggestion=None
                if not current():return False
                if visual is not None:
                    # Scope comparison to the exact geometry and acquisition,
                    # and same outcome/reason. Accepted and difficult examples
                    # are not collapsed across different diagnostic outcomes.
                    # Only metadata BLOBs of known fixed size are loaded.
                    candidates=db.execute("""SELECT visual_signature_v1 FROM learning_examples
                        WHERE meter_id=? AND calibration_revision=? AND acquisition_revision=?
                          AND attempt_status=? AND attempt_reason=? AND geometry=?
                          AND burst_index IS NULL AND visual_signature_v1 IS NOT NULL AND typeof(visual_signature_v1)='blob'
                          AND length(visual_signature_v1)=? LIMIT ?""",
                        (meter,fence.snapshot.calibration_revision,fence.snapshot.acquisition_revision,
                         parent["status"],parent["reason"],geometry,VISUAL_SIGNATURE_BYTES,MAX_METER_COUNT))
                    for row in candidates:
                        if not current():return False
                        try:
                            if visually_near_duplicate(visual,row[0]):return False
                        except Exception:
                            # Comparator unavailable: do not discard a sample.
                            visual=None
                            break
                    # Global independent cap. If full, collection continues
                    # normally without adding further comparison signatures.
                    if db.execute("SELECT count(*) FROM learning_examples WHERE visual_signature_v1 IS NOT NULL").fetchone()[0]>=MAX_VISUAL_SIGNATURES:
                        visual=None
                if not current():return False
                db.execute("""INSERT INTO learning_examples(
                    id,meter_id,suggested_ml,suggested_display,resolution_ml,observation_id,attempt_status,attempt_reason,
                    attempt_completed_at_ms,capture_sequence,capture_observed_at_ms,capture_clock_verified,
                    sha256,width,height,image,image_bytes,calibration_revision,acquisition_revision,geometry,provenance,normal_total_ml,visual_signature_v1)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (str(uuid4()),meter,suggestion,display,resolution,fence.observation_id,parent["status"],parent["reason"],
                     completed_at_ms,sequence,captured_at_ms,int(clock_verified),original.digest,original.width,original.height,
                     original.data,len(original.data),fence.snapshot.calibration_revision,fence.snapshot.acquisition_revision,
                     geometry,policy,normal,visual))
                self._sampled(db,meter,slot)
                if not current():db.rollback();return False
                db.commit()
                return True
        except Exception:
            # Optional learning never affects mandatory measurement, schedule,
            # logs, or publication. Busy/expired/pruned/malformed inputs skip.
            return False


    def collect_burst(self,fence,config,token,observations,*,started,completed,policy,clock_qualified,
                      deadline,allowed=lambda:True,pending=()):
        """Atomically retain all actual captured frames or none, after V2 commit."""
        from dataclasses import replace
        from .scheduler_runtime import _Observation,ClockSample
        from .reading_store import AttemptFence,_context,_event
        from .configuration import configuration_record,load_state,reference_meta
        from .digit_evidence import PendingDigitEvidence,capture_digit_evidence,CapturedDigitEvidence
        from .learning_burst import (build_burst,parse_burst,parse_burst_raw,parse_burst_shadow,
            MAX_SHADOW_METADATA_BYTES,MAX_BURST_COUNT)
        # Reserve one independent bounded metadata allowance per retained group,
        # including a future V3 shadow pin. No later pin competes for that space.
        MAX_GROUP_METADATA_TOTAL=16*1024*1024
        deadline=min(deadline,time.monotonic()+1.0)
        def current():return time.monotonic()<deadline and allowed()
        try:
            if (not revision(token) or type(fence) is not AttemptFence or type(observations) is not tuple
                    or not 1<=len(observations)<=MAX_BURST_COUNT or len(observations)>fence.last_sequence-fence.first_sequence+1
                    or type(started) is not ClockSample or type(completed) is not ClockSample
                    or (clock_qualified is not None and type(clock_qualified) is not bool) or not current()):return False
            # The scheduler has independently verified every JPEG. Revalidate
            # exact retained bytes sequentially, including repeated captures;
            # a duplicate is not evidence of independence but is still a frame.
            verified={};size=0
            for i,obs in enumerate(observations):
                if (not current() or type(obs) is not _Observation or type(obs.sample) is not ClockSample
                        or type(obs.image) is not VerifiedJpeg or obs.sequence!=fence.first_sequence+i):return False
                previous=verified.get(obs.image.digest)
                if previous is not None:
                    if previous!=obs.image:return False
                elif verify_jpeg(obs.image.data)!=obs.image:return False
                verified[obs.image.digest]=obs.image;size+=len(obs.image.data)
            if size>MAX_TOTAL_BYTES or not current():return False
            last=observations[-1];geometry=geometry_snapshot(config);document=parse_geometry(geometry)
            resolution=parse_m3(document['resolution_m3'])
            if (resolution!=fence.layout.resolution_ml or document['reference']['digest']!=fence.reference_digest
                    or config['revision']!=fence.generation or config['geometry_revision']!=fence.geometry_revision):return False
            # Match optional raw metadata to its own image only. Never copy a
            # class, score, suggestion or aligned buffer from another frame.
            matched={}
            for item in pending:
                if type(item) is PendingDigitEvidence and integer(item.sequence,fence.first_sequence,last.sequence):
                    if item.sequence in matched:return False
                    if item.capture_digest!=observations[item.sequence-fence.first_sequence].image.digest:return False
                    matched[item.sequence]=item
            raw=[];displays=[];visuals=[]
            for obs in observations:
                if not current():return False
                item=matched.get(obs.sequence)
                try:display=_captured_mask(document,fence,item,obs.image,obs.sequence,allow_nonlast=True)
                except Exception:display=None
                displays.append(display)
                try:
                    evidence=capture_digit_evidence(fence,config,replace(item,aligned_image=None),deadline) if item is not None else None
                    raw.append(evidence.metadata if type(evidence) is CapturedDigitEvidence and evidence.sheet is None else None)
                except Exception:raw.append(None)
                try:visuals.append(learning_visual_signature(document,config,fence,item,obs.image,obs.sequence,allow_nonlast=True))
                except Exception:visuals.append(None)
            # Missing or incomparable alignment never suppresses a burst.
            # Store complete ordered signature sets or no set at all.
            if not all(type(v) is bytes and len(v)==VISUAL_SIGNATURE_BYTES for v in visuals):visuals=[None]*len(observations)
            matched.clear();pending=();item=None
            if not current():return False
            meter=fence.snapshot.meter_id;observation_id=fence.observation_id
            with self.store.optional_write(deadline,current) as db:
                if db is None:return False
                enabled,rev,cron,zone,watermark=self._setting(db,meter)
                if not enabled or rev!=token:return False
                slot=self._available_slot(cron,zone,watermark,started.utc_ms,
                    capture_times=tuple(obs.sample.utc_ms for obs in observations))
                if slot is None:return False
                context=_context(db,meter,fence.generation,fence.layout.capacity_ml)
                if (context.layout!=fence.layout or context.acquisition_revision!=fence.snapshot.acquisition_revision
                        or context.source_revision!=fence.source_revision or context.reference_digest!=fence.reference_digest
                        or context.manual_event_id!=fence.manual_event_id or context.geometry_revision!=fence.geometry_revision):return False
                meter_row=db.execute('SELECT * FROM meters WHERE id=?',(meter,)).fetchone()
                if (meter_row is None or geometry_snapshot(configuration_record(db,meter_row,load_state(db,meter),reference_meta(db,meter)))!=geometry):return False
                parent=db.execute("""SELECT a.status,a.reason,a.completed_at_ms,d.optical_hint_ml FROM reading_attempts a
                    JOIN reading_diagnostics d USING(observation_id) WHERE a.meter_id=? AND a.observation_id=? AND d.original=?""",
                    (meter,observation_id,last.image.data)).fetchone()
                if (parent is None or parent['completed_at_ms']!=completed.utc_ms or parent['reason'] not in LEARNING_REASONS or not current()):return False
                if db.execute('SELECT 1 FROM learning_examples WHERE meter_id=? AND observation_id=?',(meter,observation_id)).fetchone():return False
                _,usage=self._usage(db,meter)
                if (usage['meter_count']+len(observations)>MAX_METER_COUNT or usage['total_image_bytes']+size>MAX_TOTAL_BYTES):return False
                event=_event(db.execute('SELECT * FROM accepted_history WHERE meter_id=? AND observation_id=?',(meter,observation_id)).fetchone())
                suggestion=None;policy_id=None;normal=None
                if parent['status']=='accepted':
                    if (event is None or event.calibration_revision!=fence.snapshot.calibration_revision
                            or event.acquisition_revision!=fence.snapshot.acquisition_revision):return False
                    policy_id=next((p.policy_id for p in POLICIES if event.provenance==p.serialized),None)
                    if parse_r3_identity(event.provenance) is not None:policy_id=parse_r3_identity(event.provenance).policy_id
                    if policy_id not in (V2_CONTEXT_POLICY.policy_id,V2_LAST_CENTER_POLICY.policy_id,V2_ROLLER_POLICY.policy_id,V2_BOOTSTRAP_POLICY.policy_id):
                        normal=event.total_ml
                        count,duplicate=db.execute('SELECT count(*),coalesce(sum(normal_total_ml=?),0) FROM learning_examples WHERE meter_id=? AND normal_total_ml IS NOT NULL',(normal,meter)).fetchone()
                        if count>=MAX_NORMAL_COUNT or duplicate:return False
                    if (policy_id==V2_OPERATIONAL_POLICY.policy_id and last.sequence==fence.last_sequence
                            and event.capture_sequence==last.sequence and event.observed_at_ms==last.sample.utc_ms
                            and event.accepted_digests and event.accepted_digests[-1]==last.image.digest):suggestion=event.raw_ml
                elif parent['status']=='rejected' and last.sequence==fence.last_sequence:
                    suggestion=parent['optical_hint_ml']
                if suggestion is not None:
                    try:
                        if label_value(document,format_m3(suggestion))!=suggestion:suggestion=None
                    except ValueError:suggestion=None
                metadata=build_burst(fence,policy,started,completed,observations,clock_qualified=clock_qualified,
                    attempt_status=parent['status'],attempt_reason=parent['reason'],operational_policy_id=policy_id)
                parsed=parse_burst(metadata)
                if parsed is None:return False
                raw=[v if v is not None and parse_burst_raw(v,parsed,i,document) is not None else None for i,v in enumerate(raw)]
                # Dedup only across entire groups (ordered actual capture
                # identities); never remove a frame from within a new group.
                digests=tuple(x.image.digest for x in observations)
                for row in db.execute('SELECT metadata FROM learning_bursts WHERE meter_id=? LIMIT ?',(meter,MAX_METER_COUNT+1)):
                    if not current():return False
                    prior=parse_burst(row[0])
                    if (prior is not None and all(prior[k]==parsed[k] for k in ('calibration_revision','acquisition_revision','attempt_status','attempt_reason','expected_count'))
                            and tuple(x['capture_digest'] for x in prior['frames'])==digests):return False
                if len(observations)==1 and db.execute("""SELECT 1 FROM learning_examples WHERE meter_id=? AND burst_index IS NULL
                    AND sha256=? AND calibration_revision=? AND acquisition_revision=? AND attempt_status=? AND attempt_reason=?""",
                    (meter,last.image.digest,fence.snapshot.calibration_revision,fence.snapshot.acquisition_revision,parent['status'],parent['reason'])).fetchone():return False
                if visuals[0] is not None:
                    groups={}
                    candidates=db.execute("""SELECT observation_id,burst_index,visual_signature_v1 FROM learning_examples
                        WHERE meter_id=? AND calibration_revision=? AND acquisition_revision=? AND attempt_status=? AND attempt_reason=? AND geometry=?
                        AND burst_expected_count=? AND burst_actual_count=? AND visual_signature_v1 IS NOT NULL
                        AND typeof(visual_signature_v1)='blob' AND length(visual_signature_v1)=? ORDER BY observation_id,burst_index LIMIT ?""",
                        (meter,fence.snapshot.calibration_revision,fence.snapshot.acquisition_revision,parent['status'],parent['reason'],geometry,
                         parsed['expected_count'],parsed['actual_count'],VISUAL_SIGNATURE_BYTES,MAX_METER_COUNT))
                    for row in candidates:
                        if not current():return False
                        groups.setdefault(row['observation_id'],{})[row['burst_index']]=row['visual_signature_v1']
                    for group in groups.values():
                        if not current():return False
                        # Every actual position must be present, ordered and
                        # comparable. A changed early capture is never hidden
                        # by an unchanged final frame or an incomplete group.
                        if set(group)!=set(range(len(visuals))):continue
                        try:
                            same=True
                            for i,value in enumerate(visuals):
                                if not current():return False
                                if not visually_near_duplicate(value,group[i]):same=False;break
                            if same:return False
                        except Exception:continue
                    count=db.execute('SELECT count(*) FROM learning_examples WHERE visual_signature_v1 IS NOT NULL').fetchone()[0]
                    if count+len(visuals)>MAX_VISUAL_SIGNATURES:visuals=[None]*len(observations)
                metadata_total=db.execute("""SELECT (SELECT coalesce(sum(length(CAST(metadata AS BLOB))+?),0) FROM learning_bursts)
                    +(SELECT coalesce(sum(length(CAST(raw_metadata AS BLOB))),0) FROM learning_examples)""",(MAX_SHADOW_METADATA_BYTES,)).fetchone()[0]
                if metadata_total+len(metadata)+MAX_SHADOW_METADATA_BYTES+sum(len(v) for v in raw if v is not None)>MAX_GROUP_METADATA_TOTAL or not current():return False
                shadow=db.execute('SELECT metadata FROM reading_v3_shadow WHERE observation_id=? AND length(CAST(metadata AS BLOB)) BETWEEN 1 AND ?',
                                  (observation_id,MAX_SHADOW_METADATA_BYTES)).fetchone()
                pinned=shadow[0] if shadow is not None and parse_burst_shadow(shadow[0],parsed,document) is not None else None
                db.execute('INSERT INTO learning_bursts(meter_id,observation_id,metadata,shadow_metadata) VALUES(?,?,?,?)',(meter,observation_id,metadata,pinned))
                for i,obs in enumerate(observations):
                    if not current():db.rollback();return False
                    representative=i==len(observations)-1
                    db.execute("""INSERT INTO learning_examples(id,meter_id,suggested_ml,suggested_display,resolution_ml,observation_id,
                        attempt_status,attempt_reason,attempt_completed_at_ms,capture_sequence,capture_observed_at_ms,capture_clock_verified,
                        sha256,width,height,image,image_bytes,calibration_revision,acquisition_revision,geometry,provenance,normal_total_ml,
                        visual_signature_v1,burst_index,burst_expected_count,burst_actual_count,raw_metadata)
                        VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                        (str(uuid4()),meter,suggestion if representative else None,displays[i],resolution,observation_id,
                         parent['status'],parent['reason'],completed.utc_ms,obs.sequence,obs.sample.utc_ms,int(obs.sample.verified),
                         obs.image.digest,obs.image.width,obs.image.height,obs.image.data,len(obs.image.data),fence.snapshot.calibration_revision,
                         fence.snapshot.acquisition_revision,geometry,policy_id,normal if representative else None,visuals[i],
                         i,parsed['expected_count'],parsed['actual_count'],raw[i]))
                self._sampled(db,meter,slot)
                if not current():db.rollback();return False
                db.commit();return True
        except Exception:return False
