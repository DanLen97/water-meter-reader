"""Revisioned configuration aggregate and database-boundary helpers.

Geometry revisions are independent from operation settings. A confirmation
binds exact geometry to the saved reference digest and source identity.
Manual baseline state is distinct from recognition/accepted readings.
"""
from datetime import datetime, timezone
import json

from .calibration import (
    DEFAULT_OPERATION, CalibrationError, confirmed_resolution_ml, format_m3,
    orientation_frame, baseline_problem,
)


class ConfigurationConflict(CalibrationError):
    """The owner is editing a stale configuration revision."""


def default_state():
    return {
        "revision": 0,
        "geometry_revision": 0,
        "confirmed_geometry_revision": None,
        "confirmed_reference_digest": None,
        "confirmed_source_id": None,
        "orientation": {"quarter_turns":0,"fine_millidegrees":0},
        "digits": [],
        "dials": [],
        "anchors": {},
        "operation": {key:value for key,value in DEFAULT_OPERATION.items() if key != "baseline_m3"},
        "baseline_confirmed": False,
        "baseline_invalidation_reason": None,
    }


def encode_state(state):
    return json.dumps(state, separators=(",", ":"), allow_nan=False)


def load_state(db, meter_id):
    row = db.execute("SELECT document FROM meter_configuration WHERE meter_id=?", (meter_id,)).fetchone()
    if row is None:
        raise RuntimeError("Missing meter configuration state")
    return json.loads(row["document"])


def insert_state(db, meter_id, state=None):
    db.execute("INSERT INTO meter_configuration (meter_id, document) VALUES (?,?)",
               (meter_id, encode_state(default_state() if state is None else state)))


def save_state(db, meter_id, state):
    db.execute("UPDATE meter_configuration SET document=? WHERE meter_id=?",
               (encode_state(state), meter_id))


def reference_meta(db, meter_id):
    row = db.execute("SELECT digest,width,height FROM meter_references WHERE meter_id=?", (meter_id,)).fetchone()
    return None if row is None else dict(row)


def reference_dimensions(reference):
    if reference is None:
        raise CalibrationError("A reference image is required")
    return {"width": reference["width"], "height": reference["height"]}


def bump(state, *, geometry=False):
    state["revision"] += 1
    if geometry:
        state["geometry_revision"] += 1
        state["confirmed_geometry_revision"] = None
        state["confirmed_reference_digest"] = None
        state["confirmed_source_id"] = None
        state["operation"]["enabled"] = False
        state["operation"]["rollover_capacity_m3"] = None


def require_revision(state, expected):
    if type(expected) is not int or expected < 0:
        raise CalibrationError("Expected configuration revision must be a nonnegative integer")
    if state["revision"] != expected:
        raise ConfigurationConflict("Configuration changed; reload before saving")


def record_manual_baseline(db, meter_id, baseline_ml, confirmed, reason=None):
    # This is an audit action, never an accepted observation or reading.
    db.execute("""
        INSERT INTO manual_baseline_events (meter_id, baseline_ml, confirmed, recorded_at, reason)
        VALUES (?,?,?,?,?)
    """, (meter_id, baseline_ml, int(confirmed), datetime.now(timezone.utc).isoformat(), reason))
    db.execute("""
        DELETE FROM manual_baseline_events WHERE meter_id=? AND id NOT IN (
            SELECT id FROM manual_baseline_events WHERE meter_id=? ORDER BY id DESC LIMIT 1000
        )
    """, (meter_id, meter_id))


def baseline_issue(state, reference, baseline_ml):
    # A historical manual value is not a currently compatible baseline
    # when the reference or complete validated geometry is missing.
    if reference is None or not state["digits"]:
        return "baseline_geometry_incomplete"
    try:
        frame = orientation_frame(reference_dimensions(reference), state["orientation"])
        return baseline_problem(state, frame, baseline_ml)
    except CalibrationError:
        return "baseline_geometry_incomplete"


def invalidate_baseline(db, meter_id, state, baseline_ml, reason):
    state["operation"]["enabled"] = False
    if state["baseline_confirmed"]:
        state["baseline_confirmed"] = False
        state["baseline_invalidation_reason"] = reason
        record_manual_baseline(db, meter_id, baseline_ml, False, reason)


def source_revision(db, source_id):
    if source_id is None:
        return None
    row = db.execute("SELECT revision FROM sources WHERE id=?", (source_id,)).fetchone()
    return None if row is None else row["revision"]


def configuration_record(db, meter, state, reference):
    resolution_ml = None
    status = "unconfigured"
    if reference is not None and state["digits"]:
        status = "needs_confirmation"
        try:
            frame = orientation_frame(reference_dimensions(reference), state["orientation"])
            resolution_ml = str(confirmed_resolution_ml(state, frame))
        except CalibrationError:
            pass
        if (resolution_ml is not None
                and state["confirmed_geometry_revision"] == state["geometry_revision"]
                and state["confirmed_reference_digest"] == reference["digest"]
                and state["confirmed_source_id"] == meter["source_id"]):
            status = "confirmed"
    issue = baseline_issue(state, reference, meter["baseline_ml"])
    reason = issue or (state.get("baseline_invalidation_reason")
                       if state.get("baseline_invalidation_reason") == "baseline_source_changed" else None)
    return {
        "id":meter["id"], "name":meter["name"], "source_id":meter["source_id"],
        "source_revision":source_revision(db, meter["source_id"]),
        "revision":state["revision"], "geometry_revision":state["geometry_revision"],
        "confirmed_geometry_revision":state["confirmed_geometry_revision"] if status == "confirmed" else None,
        "calibration_status":status, "reference":reference,
        "orientation":state["orientation"], "digits":state["digits"], "dials":state["dials"],
        **({"static_anchors":state["static_anchors"]} if state.get("static_anchors") else {}),
        "operation":{**DEFAULT_OPERATION, **state["operation"], "baseline_m3":format_m3(meter["baseline_ml"]),
                     "baseline_confirmed":state["baseline_confirmed"] and issue is None,
                     "baseline_confirmation_error":reason},
        "resolution_ml":resolution_ml,
    }
