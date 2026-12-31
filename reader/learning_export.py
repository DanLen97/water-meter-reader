"""Bounded, scoped export of explicitly confirmed learning examples only.

The archive is fully validated before HTTP headers are sent. A short metadata
snapshot pins the confirmed rows/revisions; each JPEG is read under a separate
short query, then decoded outside SQLite so the export cannot hold a read
transaction throughout image validation or a slow download. No database writes.
"""
from __future__ import annotations

import json
import re
import tempfile
import threading
import weakref
import zipfile

from fastapi import HTTPException
from starlette.responses import StreamingResponse

from .calibration import confirmed_display_bounds_ml, format_m3, orientation_frame
from .consensus import Reason
from .images import MAX_IMAGE_BYTES, verify_jpeg
from .learning_store import (MAX_METER_COUNT, MAX_TOTAL_BYTES, MAX_GEOMETRY_BYTES,
                             MAX_REVISION, MAX_TIMESTAMP, parse_geometry)
from .operational_identity import V2_OPERATIONAL_POLICY, V2_CONTEXT_POLICY, V2_LAST_CENTER_POLICY
from .store import Store
from .volume import MAX_VOLUME_ML, parse_m3

_MAX_ROWS = MAX_METER_COUNT
_MAX_IMAGE_TOTAL = MAX_TOTAL_BYTES
_MAX_GEOMETRY_BYTES = MAX_GEOMETRY_BYTES
_MAX_MANIFEST_LINE_BYTES = 24 * 1024
_MAX_MANIFEST_BYTES = _MAX_ROWS * _MAX_MANIFEST_LINE_BYTES
_MAX_ARCHIVE_BYTES = _MAX_IMAGE_TOTAL + _MAX_MANIFEST_BYTES + 128 * 1024
_CHUNK_BYTES = 64 * 1024
_EXPORT_SLOT = threading.Lock()
_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\Z")
_SHA = re.compile(r"[0-9a-f]{64}\Z")
_POLICIES = frozenset(p.policy_id for p in (V2_OPERATIONAL_POLICY, V2_CONTEXT_POLICY, V2_LAST_CENTER_POLICY))
_ATTEMPT_STATUSES = frozenset(("accepted", "rejected", "provisional", "failed"))
# Only reviewed, stable adapter/consensus reason codes can leave the database;
# arbitrary exception messages, user strings and source configuration cannot.
_REASONS = frozenset(r.value for r in Reason) | frozenset((
    "prepare_error", "prepare_timeout", "snapshot_stale", "capture_error", "capture_timeout",
    "invalid_frame", "frame_budget", "evaluation_error", "evaluation_timeout", "invalid_evaluation",
    "adapter_cancelled", "scheduler_error", "record_unconfirmed", "invalid_evidence", "invalid_provisional",
    "configuration_review_required", "invalid_source", "camera_redirect", "camera_auth", "camera_http",
    "camera_timeout", "camera_connection", "camera_busy", "image_type", "image_invalid", "image_size",
    "image_dimensions",
))


def _matched(pattern, value):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def _integer(value, low=0, high=MAX_VOLUME_ML):
    return type(value) is int and low <= value <= high


def _unavailable():
    return HTTPException(503, "Learning export unavailable")


def _snapshot(store, meter_id):
    # No image or unbounded TEXT is fetched by this query. An invalid row is
    # not silently excluded: the entire export fails closed.
    with store.connect(timeout=.25) as db:
        db.execute("BEGIN")
        if db.execute("SELECT 1 FROM meters WHERE id=?", (meter_id,)).fetchone() is None:
            raise HTTPException(404, "Meter not found")
        rows = db.execute("""
            SELECT CASE WHEN length(id)=36 THEN id END AS id,
                   CASE WHEN typeof(revision)='integer' THEN revision END AS revision,
                   CASE WHEN typeof(image_bytes)='integer' THEN image_bytes END AS image_bytes,
                   length(image) AS actual_bytes,
                   length(CAST(geometry AS BLOB)) AS geometry_bytes
            FROM learning_examples WHERE meter_id=? AND status='confirmed'
            ORDER BY id LIMIT ?
        """, (meter_id, _MAX_ROWS + 1)).fetchall()
    if len(rows) > _MAX_ROWS:
        raise _unavailable()
    result = []
    total = 0
    for row in rows:
        size = row["image_bytes"]
        if (not _matched(_UUID, row["id"]) or not _integer(row["revision"], 0, MAX_REVISION)
                or not _integer(size, 1, MAX_IMAGE_BYTES) or row["actual_bytes"] != size
                or not _integer(row["geometry_bytes"], 1, _MAX_GEOMETRY_BYTES)):
            raise _unavailable()
        total += size
        if total > _MAX_IMAGE_TOTAL:
            raise _unavailable()
        result.append((row["id"], row["revision"], size))
    return result


def _read_example(store, meter_id, identity):
    example_id, revision, size = identity
    # Pin identity, revision and confirmed status. SQL guards cap each text
    # field and image BEFORE materializing it in Python. If the example was
    # corrected or removed since the snapshot, abort rather than mix labels.
    with store.connect(timeout=.25) as db:
        row = db.execute("""
            SELECT id, meter_id, revision, label_ml, resolution_ml, observation_id,
                   attempt_status, attempt_reason, attempt_completed_at_ms,
                   capture_sequence, capture_observed_at_ms, capture_clock_verified,
                   sha256, width, height, image, image_bytes, calibration_revision,
                   acquisition_revision, geometry, provenance
            FROM learning_examples
            WHERE id=? AND meter_id=? AND revision=? AND status='confirmed'
              AND typeof(image)='blob' AND length(image)=? AND image_bytes=?
              AND typeof(image_bytes)='integer' AND typeof(revision)='integer'
              AND typeof(label_ml)='integer' AND typeof(resolution_ml)='integer'
              AND typeof(attempt_completed_at_ms)='integer' AND typeof(capture_sequence)='integer'
              AND typeof(capture_observed_at_ms)='integer' AND typeof(capture_clock_verified)='integer'
              AND typeof(width)='integer' AND typeof(height)='integer'
              AND typeof(geometry)='text' AND length(CAST(geometry AS BLOB)) BETWEEN 1 AND ?
              AND length(observation_id)=36 AND length(sha256)=64
              AND length(calibration_revision)=64 AND length(acquisition_revision)=64
              AND length(attempt_status)<=16 AND length(attempt_reason)<=64
              AND (provenance IS NULL OR length(provenance)<=128)
        """, (example_id, meter_id, revision, size, size, _MAX_GEOMETRY_BYTES)).fetchone()
    if row is None:
        raise _unavailable()
    return row


def _manifest(row, meter_id):
    # Core parsing validates the exact canonical acquisition geometry and
    # whitelists all nested fields (not the whole configuration document).
    geometry = parse_geometry(row["geometry"])
    if not isinstance(geometry, dict):
        raise _unavailable()
    reference = geometry["reference"]
    frame = orientation_frame({"width": reference["width"], "height": reference["height"]}, geometry["orientation"])
    resolution, maximum = confirmed_display_bounds_ml(geometry, frame)
    label = row["label_ml"]
    if (row["meter_id"] != meter_id or not _matched(_UUID, row["id"])
            or not _matched(_UUID, row["observation_id"]) or not _integer(row["revision"], 0, MAX_REVISION)
            or not _integer(label, 0, maximum) or label % resolution
            or not _integer(row["resolution_ml"], 1) or row["resolution_ml"] != resolution
            or parse_m3(geometry["resolution_m3"]) != resolution
            or not _matched(_SHA, row["sha256"]) or not _matched(_SHA, row["calibration_revision"])
            or not _matched(_SHA, row["acquisition_revision"])
            or row["attempt_status"] not in _ATTEMPT_STATUSES or row["attempt_reason"] not in _REASONS
            or not _integer(row["attempt_completed_at_ms"], 0, MAX_TIMESTAMP)
            or not _integer(row["capture_sequence"], 1)
            or not _integer(row["capture_observed_at_ms"], 0, MAX_TIMESTAMP)
            or not _integer(row["capture_clock_verified"], 0, 1)
            or (row["provenance"] is not None and row["provenance"] not in _POLICIES)):
        raise _unavailable()
    image = row["image"]
    if type(image) is not bytes or len(image) != row["image_bytes"]:
        raise _unavailable()
    verified = verify_jpeg(image)
    if (verified.digest != row["sha256"] or not _integer(row["width"], 1)
            or not _integer(row["height"], 1) or verified.width != row["width"] or verified.height != row["height"]):
        raise _unavailable()
    image_path = f"images/{row['id']}.jpg"
    record = {
        "schema_version": 1,
        "example_id": row["id"], "meter_id": meter_id, "revision": row["revision"],
        "image": image_path, "sha256": verified.digest, "width": verified.width, "height": verified.height,
        "label_m3": format_m3(label), "resolution_m3": format_m3(resolution),
        "observation_id": row["observation_id"], "attempt_status": row["attempt_status"],
        "attempt_reason": row["attempt_reason"], "attempt_completed_at_ms": row["attempt_completed_at_ms"],
        "capture_sequence": row["capture_sequence"], "capture_observed_at_ms": row["capture_observed_at_ms"],
        "capture_clock_verified": bool(row["capture_clock_verified"]),
        "calibration_revision": row["calibration_revision"], "acquisition_revision": row["acquisition_revision"],
        "geometry": geometry, "operational_policy_id": row["provenance"],
    }
    line = (json.dumps(record, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False) + "\n").encode("ascii")
    if len(line) > _MAX_MANIFEST_LINE_BYTES:
        raise _unavailable()
    return image_path, image, line


def _release(file):
    try:
        file.close()
    except OSError:
        # Never surface ephemeral filesystem details after a response ended.
        pass
    finally:
        _EXPORT_SLOT.release()


class _ExportResponse(StreamingResponse):
    """One reserve until actual ASGI completion, including disconnect/failure."""

    def __init__(self, file, size):
        def chunks():
            while chunk := file.read(_CHUNK_BYTES):
                yield chunk
        super().__init__(chunks(), media_type="application/zip", headers={
            "Content-Disposition": 'attachment; filename="learning-examples.zip"',
            "Content-Length": str(size), "Cache-Control": "no-store",
        })
        # If a response is abandoned before ASGI invocation, its last reference
        # still releases the private ephemeral file and process-wide slot.
        self._release = weakref.finalize(self, _release, file)

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            self._release()


def export_learning(store: Store, meter_id: str) -> StreamingResponse:
    """Build a bounded ZIP in ephemeral private storage; caller uses worker thread."""
    if not _matched(_UUID, meter_id):
        raise HTTPException(404, "Meter not found")
    if not _EXPORT_SLOT.acquire(blocking=False):
        raise HTTPException(409, "Learning export already running")
    file = None
    transferred = False
    try:
        examples = _snapshot(store, meter_id)
        file = tempfile.TemporaryFile(mode="w+b")
        # Only metadata lines are retained in RAM (separately bounded). Each
        # JPEG is read and validated once, written as-is, then released.
        manifest = bytearray()
        with zipfile.ZipFile(file, "w", compression=zipfile.ZIP_STORED, allowZip64=False) as archive:
            for identity in examples:
                row = _read_example(store, meter_id, identity)
                path, image, line = _manifest(row, meter_id)
                archive.writestr(path, image)
                manifest.extend(line)
                if len(manifest) > _MAX_MANIFEST_BYTES or file.tell() > _MAX_ARCHIVE_BYTES:
                    raise _unavailable()
                del row, image, line
            archive.writestr("manifest.jsonl", manifest)
        size = file.tell()
        if size > _MAX_ARCHIVE_BYTES:
            raise _unavailable()
        file.seek(0)
        response = _ExportResponse(file, size)
        transferred = True
        return response
    except HTTPException:
        raise
    except Exception:
        # No DB path, image bytes, exception detail or source metadata leaks.
        raise _unavailable() from None
    finally:
        if not transferred:
            if file is None:
                _EXPORT_SLOT.release()
            else:
                _release(file)