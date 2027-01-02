"""Bounded, scoped learning exports; legacy confirmed-only and explicit bursts.

The archive is fully validated before HTTP headers are sent. A short metadata
snapshot pins the confirmed rows/revisions; each JPEG is read under a separate
short query, then decoded outside SQLite so the export cannot hold a read
transaction throughout image validation or a slow download. No database writes.
"""
from __future__ import annotations

import json
import os
import re
import tempfile
import threading
import weakref
import zipfile

from fastapi import HTTPException
from starlette.responses import StreamingResponse

from .calibration import confirmed_display_bounds_ml, format_m3, orientation_frame
from .images import MAX_IMAGE_BYTES, verify_jpeg
from .learning_store import (MAX_METER_COUNT, MAX_TOTAL_BYTES, MAX_GEOMETRY_BYTES,
                             MAX_REVISION, MAX_TIMESTAMP, LEARNING_REASONS, parse_geometry)
from .operational_identity import V2_OPERATIONAL_POLICY, V2_CONTEXT_POLICY, V2_LAST_CENTER_POLICY, V2_ROLLER_POLICY, V2_BOOTSTRAP_POLICY, R3_PRIMARY_POLICY_IDS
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
_POLICIES = frozenset(p.policy_id for p in (V2_OPERATIONAL_POLICY, V2_CONTEXT_POLICY, V2_LAST_CENTER_POLICY, V2_ROLLER_POLICY, V2_BOOTSTRAP_POLICY)) | frozenset(R3_PRIMARY_POLICY_IDS)
_ATTEMPT_STATUSES = frozenset(("accepted", "rejected", "provisional", "failed"))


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


def _manifest(row, meter_id, *, allow_unreviewed=False):
    # Core parsing validates the exact canonical acquisition geometry and
    # whitelists all nested fields (not the whole configuration document).
    geometry = parse_geometry(row["geometry"])
    if not isinstance(geometry, dict):
        raise _unavailable()
    reference = geometry["reference"]
    frame = orientation_frame({"width": reference["width"], "height": reference["height"]}, geometry["orientation"])
    resolution, maximum = confirmed_display_bounds_ml(geometry, frame)
    label = row["label_ml"]
    if allow_unreviewed:
        status = row["status"]
        valid_label = ((status == "confirmed" and _integer(label, 0, maximum) and label % resolution == 0)
                       or (status in ("pending", "uncertain") and label is None))
    else:
        valid_label = _integer(label, 0, maximum) and label % resolution == 0
    if (row["meter_id"] != meter_id or not _matched(_UUID, row["id"])
            or not _matched(_UUID, row["observation_id"]) or not _integer(row["revision"], 0, MAX_REVISION)
            or not valid_label
            or not _integer(row["resolution_ml"], 1) or row["resolution_ml"] != resolution
            or parse_m3(geometry["resolution_m3"]) != resolution
            or not _matched(_SHA, row["sha256"]) or not _matched(_SHA, row["calibration_revision"])
            or not _matched(_SHA, row["acquisition_revision"])
            or row["attempt_status"] not in _ATTEMPT_STATUSES or row["attempt_reason"] not in LEARNING_REASONS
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
        "label_m3": format_m3(label) if label is not None else None, "resolution_m3": format_m3(resolution),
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

    def __init__(self, file, size, filename="water-meter-learning.zip"):
        def chunks():
            while chunk := file.read(_CHUNK_BYTES):
                yield chunk
        super().__init__(chunks(), media_type="application/zip", headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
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
        # Standalone and HA app can run with a read-only root filesystem.
        # The existing private database volume is writable; TemporaryFile
        # is anonymous/unlinked on POSIX and removed on close elsewhere.
        file = tempfile.TemporaryFile(mode="w+b", dir=store.path.parent)
        if os.name == "posix":
            os.fchmod(file.fileno(),0o600)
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


# Burst export is intentionally a separate archive. Its metadata and all original
# photos are private, including explicitly unreviewed examples. Keep one shared
# export reserve and never load unbounded TEXT or BLOBs into Python.
_MAX_BURST_METADATA_BYTES = 16 * 1024
_MAX_SHADOW_METADATA_BYTES = 16 * 1024
_MAX_RAW_METADATA_BYTES = 8 * 1024
_MAX_BURST_LINE_BYTES = 192 * 1024
_MAX_BURST_MANIFEST_BYTES = 12 * 1024 * 1024
_MAX_BURST_ARCHIVE_BYTES = _MAX_IMAGE_TOTAL + _MAX_BURST_MANIFEST_BYTES + 128 * 1024


def _burst_snapshot(store, meter_id):
    """Pin every retained new example and its burst metadata, including shadow.

    This transaction ends before image decoding. Legacy examples cannot enter
    the replay archive; no status filter silently discards unreviewed siblings.
    """
    with store.connect(timeout=.25) as db:
        db.execute("BEGIN")
        if db.execute("SELECT 1 FROM meters WHERE id=?", (meter_id,)).fetchone() is None:
            raise HTTPException(404, "Meter not found")
        rows = db.execute("""SELECT CASE WHEN length(id)=36 THEN id END AS id,
            CASE WHEN length(observation_id)=36 THEN observation_id END AS observation_id,
            CASE WHEN typeof(revision)='integer' THEN revision END AS revision,
            CASE WHEN typeof(status)='text' AND length(status)<=9 THEN status END AS status,
            CASE WHEN typeof(label_ml)='integer' THEN label_ml WHEN label_ml IS NULL THEN NULL ELSE -1 END AS label_ml,
            CASE WHEN typeof(image_bytes)='integer' THEN image_bytes END AS image_bytes,length(image) AS actual_bytes,
            length(CAST(geometry AS BLOB)) AS geometry_bytes,
            CASE WHEN typeof(burst_index)='integer' THEN burst_index END AS burst_index,
            CASE WHEN typeof(burst_expected_count)='integer' THEN burst_expected_count END AS burst_expected_count,
            CASE WHEN typeof(burst_actual_count)='integer' THEN burst_actual_count END AS burst_actual_count,
            CASE WHEN typeof(capture_sequence)='integer' THEN capture_sequence END AS capture_sequence,
            CASE WHEN typeof(sha256)='text' AND length(sha256)=64 THEN sha256 END AS sha256,
            length(CAST(raw_metadata AS BLOB)) AS raw_bytes
            FROM learning_examples WHERE meter_id=? AND burst_index IS NOT NULL
            ORDER BY observation_id,burst_index LIMIT ?""", (meter_id,_MAX_ROWS+1)).fetchall()
        if len(rows)>_MAX_ROWS:raise _unavailable()
        total=0;identities=[];parents={}
        for row in rows:
            size=row['image_bytes'];observation=row['observation_id'];index=row['burst_index']
            if (not _matched(_UUID,row['id']) or not _matched(_UUID,observation)
                    or not _integer(row['revision'],0,MAX_REVISION) or row['status'] not in ('pending','confirmed','uncertain')
                    or (row['status']=='confirmed')!=(row['label_ml'] is not None)
                    or (row['label_ml'] is not None and not _integer(row['label_ml']))
                    or not _integer(size,1,MAX_IMAGE_BYTES) or row['actual_bytes']!=size
                    or not _integer(row['geometry_bytes'],1,_MAX_GEOMETRY_BYTES)
                    or not _integer(row['burst_expected_count'],1,10)
                    or not _integer(row['burst_actual_count'],1,row['burst_expected_count'])
                    or not _integer(index,0,row['burst_actual_count']-1)
                    or not _integer(row['capture_sequence'],1) or not _matched(_SHA,row['sha256'])
                    or (row['raw_bytes'] is not None and not _integer(row['raw_bytes'],1,_MAX_RAW_METADATA_BYTES))):
                raise _unavailable()
            total+=size
            if total>_MAX_IMAGE_TOTAL:raise _unavailable()
            identities.append(tuple(row))
            if observation not in parents:
                parent=db.execute("""SELECT metadata,shadow_metadata FROM learning_bursts
                    WHERE meter_id=? AND observation_id=?
                      AND typeof(metadata)='text' AND length(CAST(metadata AS BLOB)) BETWEEN 1 AND ?
                      AND (shadow_metadata IS NULL OR (typeof(shadow_metadata)='text' AND length(CAST(shadow_metadata AS BLOB)) BETWEEN 1 AND ?))""",
                    (meter_id,observation,_MAX_BURST_METADATA_BYTES,_MAX_SHADOW_METADATA_BYTES)).fetchone()
                if parent is None:raise _unavailable()
                parents[observation]=tuple(parent)
        return identities,parents


def _read_burst_example(store,meter_id,identity):
    (example_id,observation,revision,status,label,size,actual,geometry_bytes,index,expected_count,
     actual_count,sequence,digest,raw_bytes)=identity
    with store.connect(timeout=.25) as db:
        row=db.execute("""SELECT id,meter_id,revision,status,label_ml,resolution_ml,observation_id,
            attempt_status,attempt_reason,attempt_completed_at_ms,capture_sequence,capture_observed_at_ms,
            capture_clock_verified,sha256,width,height,image,image_bytes,calibration_revision,acquisition_revision,
            geometry,provenance,burst_index,burst_expected_count,burst_actual_count,raw_metadata
            FROM learning_examples WHERE id=? AND meter_id=? AND observation_id=? AND revision=? AND status=?
              AND label_ml IS ? AND burst_index=? AND burst_expected_count=? AND burst_actual_count=?
              AND capture_sequence=? AND sha256=? AND typeof(image)='blob' AND length(image)=? AND image_bytes=?
              AND typeof(geometry)='text' AND length(CAST(geometry AS BLOB))=?
              AND (raw_metadata IS NULL OR (typeof(raw_metadata)='text' AND length(CAST(raw_metadata AS BLOB)) BETWEEN 1 AND ?))
              AND length(CAST(raw_metadata AS BLOB)) IS ?
              AND typeof(resolution_ml)='integer' AND typeof(attempt_completed_at_ms)='integer'
              AND typeof(capture_observed_at_ms)='integer' AND typeof(capture_clock_verified)='integer'
              AND typeof(width)='integer' AND typeof(height)='integer'
              AND length(calibration_revision)=64 AND length(acquisition_revision)=64
              AND length(attempt_status)<=16 AND length(attempt_reason)<=64
              AND (provenance IS NULL OR length(provenance)<=128)""",
            (example_id,meter_id,observation,revision,status,label,index,expected_count,actual_count,sequence,digest,
             size,actual,geometry_bytes,_MAX_RAW_METADATA_BYTES,raw_bytes)).fetchone()
    if row is None:raise _unavailable()
    return row


def _burst_frame(row,meter_id,parent):
    """Validate the existing image/geometry contract without labeling any sibling."""
    from .learning_burst import parse_burst_raw
    path,image,line=_manifest(row,meter_id,allow_unreviewed=True)
    record=json.loads(line)
    record.pop('schema_version')
    geometry=record.pop('geometry')
    index=row['burst_index'];frame=parent['frames'][index]
    if (parent['meter_id']!=meter_id or parent['observation_id']!=row['observation_id']
            or parent['actual_count']!=row['burst_actual_count'] or parent['expected_count']!=row['burst_expected_count']
            or parent['calibration_revision']!=row['calibration_revision'] or parent['acquisition_revision']!=row['acquisition_revision']
            or parent['reference_digest']!=geometry['reference']['digest']
            or parent['attempt_status']!=row['attempt_status'] or parent['attempt_reason']!=row['attempt_reason']
            or parent['completed']['utc_ms']!=row['attempt_completed_at_ms'] or parent['operational_policy_id']!=row['provenance']
            or frame['index']!=index or frame['capture_sequence']!=str(row['capture_sequence'])
            or frame['capture_digest']!=row['sha256'] or frame['clock']['utc_ms']!=row['capture_observed_at_ms']
            or frame['clock']['verified']!=bool(row['capture_clock_verified'])):raise _unavailable()
    record['status']=row['status']
    record['capture_sequence']=str(record['capture_sequence'])
    record['frame_index']=index
    record['raw']=None
    if row['raw_metadata'] is not None:
        raw=parse_burst_raw(row['raw_metadata'],parent,index,geometry)
        if raw is None:raise _unavailable()
        record['raw']=raw
    return path,image,record,geometry


def export_learning_bursts(store: Store, meter_id: str) -> StreamingResponse:
    """Explicit private schema-2 export: every retained photo in each new burst.

    No partial response: validate originals, exact per-frame evidence, grouped
    immutable metadata and final revision/parent snapshot before HTTP headers.
    Legacy single-frame rows appear only in the original confirmed-only archive.
    """
    from .learning_burst import parse_burst,parse_burst_shadow
    if not _matched(_UUID,meter_id):raise HTTPException(404,"Meter not found")
    if not _EXPORT_SLOT.acquire(blocking=False):raise HTTPException(409,"Learning export already running")
    file=None;transferred=False
    try:
        identities,parents=_burst_snapshot(store,meter_id)
        file=tempfile.TemporaryFile(mode='w+b',dir=store.path.parent)
        if os.name=='posix':os.fchmod(file.fileno(),0o600)
        manifest=bytearray();groups={}
        with zipfile.ZipFile(file,'w',compression=zipfile.ZIP_STORED,allowZip64=False) as archive:
            for identity in identities:
                observation=identity[1]
                row=_read_burst_example(store,meter_id,identity)
                group=groups.get(observation)
                if group is None:
                    parent=parse_burst(parents[observation][0])
                    if parent is None or parent['meter_id']!=meter_id or parent['observation_id']!=observation:
                        raise _unavailable()
                    group={'schema_version':2,'burst':parent,'geometry':None,'shadow':None,'frames':[]}
                    groups[observation]=group
                path,image,entry,geometry=_burst_frame(row,meter_id,group['burst'])
                if group['geometry'] is None:
                    group['geometry']=geometry
                    pinned=parents[observation][1]
                    if pinned is not None:
                        shadow=parse_burst_shadow(pinned,group['burst'],geometry)
                        if shadow is None:raise _unavailable()
                        group['shadow']=shadow
                elif group['geometry']!=geometry:raise _unavailable()
                if group['frames'] and entry['frame_index']<=group['frames'][-1]['frame_index']:
                    raise _unavailable()
                group['frames'].append(entry)
                archive.writestr(path,image)
                if file.tell()>_MAX_BURST_ARCHIVE_BYTES:raise _unavailable()
                del row,image,entry
            for group in groups.values():
                retained={f['frame_index'] for f in group['frames']}
                group['retained_count']=len(retained)
                group['missing_indices']=[i for i in range(group['burst']['actual_count']) if i not in retained]
                # Distinguish incomplete capture (actual < expected) from later
                # removal (retained < actual). No invented rows, labels or JPEGs.
                line=(json.dumps(group,sort_keys=True,separators=(',',':'),ensure_ascii=True,allow_nan=False)+'\n').encode('ascii')
                if len(line)>_MAX_BURST_LINE_BYTES:raise _unavailable()
                manifest.extend(line)
                if len(manifest)>_MAX_BURST_MANIFEST_BYTES:raise _unavailable()
            archive.writestr('manifest.jsonl',manifest)
        # Catch both label changes and asynchronous shadow arrival while the
        # archive was assembled. A caller can retry for the newer snapshot.
        if _burst_snapshot(store,meter_id)!=(identities,parents):raise _unavailable()
        size=file.tell()
        if size>_MAX_BURST_ARCHIVE_BYTES:raise _unavailable()
        file.seek(0)
        response=_ExportResponse(file,size,'water-meter-learning-bursts.zip');transferred=True
        return response
    except HTTPException:raise
    except Exception:raise _unavailable() from None
    finally:
        if not transferred:
            if file is None:_EXPORT_SLOT.release()
            else:_release(file)
