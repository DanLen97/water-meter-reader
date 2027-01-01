"""Bounded local display evidence from one actual V2 observation.

No reading candidate is constructed here. Fixed contact-sheet tiles depict
aligned configured rectangles, not independent whole-strip model inputs.
"""
from __future__ import annotations

from dataclasses import dataclass
import io
import json
import math
import re
import time
from PIL import Image, ImageOps

from .images import ImageError, VerifiedJpeg, verify_jpeg
from .operational_identity import V2_OPERATIONAL_POLICY as IDENTITY,V2_CONTEXT_POLICY,V2_LAST_CENTER_POLICY,V2_ROLLER_POLICY,V2_BOOTSTRAP_POLICY
from .physics_context import context_proof
from .last_center import last_center_proof
from .roller_corroboration import roller_proof
from .manual_bootstrap import bootstrap_proof
from .region_crop import confirmed_geometry, crop_region
from .window_model import WindowDiagnosticObservation

MAX_FRAMES=10
MAX_METADATA_BYTES=8192
MAX_SHEET_BYTES=65536
# Extra aligned image references retained across mandatory frame evaluation.
# Two typical expanded 1600x1200 captures require ~21.35 MiB. Cap per
# attempt; default scheduler concurrency two plus one detached optional
# worker => at most 96 MiB retained RGB references (four bytes/pixel).
MAX_PENDING_ALIGNED_BYTES=32*1024*1024
TILE=(80,96)
SHEET=(640,96)
DIGIT_REASONS={
    "raw_digit","context_supported","low_raw_score","unknown_class","tied_class","center_unmatched",
    "center_ambiguous","center_offset_invalid","roller_single_source","window_geometry_invalid","inference_unavailable",
    "alignment_failed","observation_unavailable",
}
FRAME_REASONS={"complete","alignment_failed","incomplete","inference_unavailable"}
_HASH=re.compile(r"[a-f0-9]{64}\Z")
_UUID=re.compile(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}\Z")
_REASON=re.compile(r"[a-z0-9_]{1,64}\Z")
_ID=re.compile(r"[A-Za-z0-9_-]{1,64}\Z")


@dataclass(frozen=True)
class PendingDigitEvidence:
    """Reference to actual optical result; no crop/encode work in inference."""
    capture_digest: str
    sequence: int
    aligned: bool
    alignment_reason: str
    aligned_image: Image.Image | None
    observed: tuple
    resolved: bool


@dataclass(frozen=True)
class CapturedDigitEvidence:
    metadata: str
    sheet: VerifiedJpeg | None


def _integer(value,low,high):
    return type(value) is int and low<=value<=high


def _ppm(value):
    return math.floor(value*1_000_000) if type(value) in (int,float) and math.isfinite(value) and 0<=value<=1 else None


def _matches(pattern,value):
    return type(value) is str and pattern.fullmatch(value) is not None


def _canonical(document):
    return json.dumps(document,sort_keys=True,separators=(",",":"),ensure_ascii=True,allow_nan=False)


def capture_aligned_sheet(aligned,config,deadline):
    # This optional work must not induce an recording timeout near its
    # deadline. Never expand crop bounds, infer against a newer calibration,
    # run the model again or reconstruct against a different calibration.
    if aligned is None or deadline-time.monotonic()<.15:
        return None
    try:
        canvas=Image.new("RGB",SHEET,(28,28,28))
        frame,geometry=confirmed_geometry(config)
        for i,region in enumerate(geometry["digits"]):
            if deadline-time.monotonic()<.08:
                return None
            crop,_,_=crop_region(aligned,frame,region["rect"])
            tile=ImageOps.contain(crop,TILE,Image.Resampling.LANCZOS)
            canvas.paste(tile,(i*TILE[0]+(TILE[0]-tile.width)//2,(TILE[1]-tile.height)//2))
        if deadline-time.monotonic()<.05:
            return None
        output=io.BytesIO()
        canvas.save(output,"JPEG",quality=75)
        data=output.getvalue()
        if len(data)>MAX_SHEET_BYTES:
            return None
        return verify_jpeg(data)
    except (ValueError,TypeError,KeyError,ImageError,OSError):
        return None


def capture_digit_evidence(fence,config,pending,deadline):
    """Snapshot exact per-frame V2 optical outputs; unavailable if unsupported.

    Caller invokes after the selected verified V2 native decision, with the
    same validated original, alignment, geometry, and model inference result
    that were used by the existing raw gate. No phase evidence determines
    these labels. Missing/invalid display evidence never vetoes a reading.
    """
    if type(pending) is not PendingDigitEvidence:return None
    sequence,observed=pending.sequence,pending.observed
    aligned=pending.aligned
    if (type(sequence) is not int or not fence.first_sequence<=sequence<=fence.last_sequence
            or len(config["digits"])!=8 or config["dials"]):
        return None
    expected=config["digits"]
    match={}
    duplicate=set()
    if type(observed) is tuple:
        for item in observed:
            if type(item) is WindowDiagnosticObservation and type(item.region_id) is str:
                if item.region_id in match:duplicate.add(item.region_id)
                match[item.region_id]=item
    digits=[];counts=set()
    for position,region in enumerate(expected):
        item=match.get(region["id"])
        candidate=score=presence=index=None
        reason="alignment_failed" if not aligned else "observation_unavailable"
        if aligned and item is not None and region["id"] not in duplicate and item.exponent==region["exponent"]:
            if _integer(item.center_count,0,96):counts.add(item.center_count)
            if _integer(item.raw_candidate,0,9):candidate=item.raw_candidate
            score=_ppm(item.raw_top_score)
            presence=_ppm(item.center_presence)
            if _integer(item.center_index,0,95):index=item.center_index
            if candidate is not None and score is not None:
                reason="raw_digit" if score>=900_000 else "low_raw_score"
            elif item.raw_reason in {"unknown_class","tied_class"}:
                reason=item.raw_reason
            else:
                reason={
                    "window_center_unmatched":"center_unmatched",
                    "window_center_ambiguous":"center_ambiguous",
                    "window_center_offset_invalid":"center_offset_invalid",
                    "window_geometry_invalid":"window_geometry_invalid",
                    "phase_engine_unavailable":"inference_unavailable",
                }.get(item.evidence.reason,"observation_unavailable")
            if reason not in {"raw_digit","low_raw_score","unknown_class","tied_class"}:
                candidate=score=presence=index=None
        digits.append({"position":position,"region_id":region["id"],"exponent":region["exponent"],
                       "candidate":candidate,"raw_score_ppm":score,"center_presence_ppm":presence,
                       "center_index":index,"reason":reason})
    center_count=next(iter(counts)) if len(counts)==1 else None
    frame_reason=("alignment_failed" if not aligned else "complete" if pending.resolved else
                  "inference_unavailable" if all(d["reason"] in {"inference_unavailable","window_geometry_invalid","observation_unavailable"} for d in digits)
                  else "incomplete")
    sheet=capture_aligned_sheet(pending.aligned_image,config,deadline)
    document={"meter_id":fence.snapshot.meter_id,"observation_id":fence.observation_id,
              "policy_id":IDENTITY.policy_id,"model_id":IDENTITY.model_id,"model_sha256":IDENTITY.model_sha256,"manifest_sha256":IDENTITY.manifest_sha256,
              "calibration_revision":fence.snapshot.calibration_revision,"acquisition_revision":fence.snapshot.acquisition_revision,
              "frame":{"frame_index":sequence-fence.first_sequence,"capture_sequence":str(sequence),
                       "capture_digest":pending.capture_digest,"aligned":aligned,"alignment_reason":pending.alignment_reason,
                       "center_count":center_count,"frame_reason":frame_reason,"has_sheet":sheet is not None,"digits":digits}}
    encoded=_canonical(document)
    return CapturedDigitEvidence(encoded,sheet) if parse_frame(encoded) is not None else None


def parse_frame(encoded):
    """Strict bounded metadata validation for persistence and retrieval."""
    if type(encoded) is not str or len(encoded)>MAX_METADATA_BYTES or not encoded.isascii():
        return None
    try:
        data=json.loads(encoded)
        if _canonical(data)!=encoded or type(data) is not dict:
            return None
        if set(data)!={"meter_id","observation_id","policy_id","model_id","model_sha256","manifest_sha256",
                       "calibration_revision","acquisition_revision","frame"}:
            return None
        if (not _matches(_UUID,data["meter_id"]) or not _matches(_UUID,data["observation_id"])
                or data["policy_id"] not in (IDENTITY.policy_id,V2_CONTEXT_POLICY.policy_id,V2_LAST_CENTER_POLICY.policy_id,V2_ROLLER_POLICY.policy_id,V2_BOOTSTRAP_POLICY.policy_id) or data["model_id"]!=IDENTITY.model_id or data["model_sha256"]!=IDENTITY.model_sha256
                or data["manifest_sha256"]!=IDENTITY.manifest_sha256
                or not _matches(_HASH,data["calibration_revision"]) or not _matches(_HASH,data["acquisition_revision"])):
            return None
        f=data["frame"]
        if type(f) is not dict or set(f)!={"frame_index","capture_sequence","capture_digest","aligned",
                "alignment_reason","center_count","frame_reason","has_sheet","digits"}:
            return None
        seq=f["capture_sequence"]
        if (not _integer(f["frame_index"],0,MAX_FRAMES-1)
                or type(seq) is not str or not re.fullmatch(r"[1-9][0-9]{0,18}",seq)
                or int(seq)>9_223_372_036_854_775_807 or not _matches(_HASH,f["capture_digest"])
                or type(f["aligned"]) is not bool or not _matches(_REASON,f["alignment_reason"])
                or f["frame_reason"] not in FRAME_REASONS or type(f["has_sheet"]) is not bool
                or (f["center_count"] is not None and not _integer(f["center_count"],0,96))
                or (f["aligned"]!=(f["alignment_reason"]=="aligned"))
                or (not f["aligned"] and (f["frame_reason"]!="alignment_failed" or f["has_sheet"] or f["center_count"] is not None))
                or (f["aligned"] and f["frame_reason"]=="alignment_failed")):
            return None
        if type(f["digits"]) is not list or len(f["digits"])!=8:return None
        ids=set();exponents=[];centers=[]
        for i,d in enumerate(f["digits"]):
            if type(d) is not dict or set(d)!={"position","region_id","exponent","candidate","raw_score_ppm","center_presence_ppm","center_index","reason"}:
                return None
            if (not _integer(d["position"],i,i) or not _matches(_ID,d["region_id"]) or d["region_id"] in ids
                    or not _integer(d["exponent"],-6,12) or d["reason"] not in DIGIT_REASONS
                    or (d["candidate"] is not None and not _integer(d["candidate"],0,9))
                    or (d["raw_score_ppm"] is not None and not _integer(d["raw_score_ppm"],0,1_000_000))
                    or (d["center_presence_ppm"] is not None and not _integer(d["center_presence_ppm"],750_000,1_000_000))
                    or (d["center_index"] is not None and not _integer(d["center_index"],0,95))):
                return None
            ids.add(d["region_id"]);exponents.append(d["exponent"])
            r=d["reason"];score=d["raw_score_ppm"];presence=d["center_presence_ppm"];index=d["center_index"]
            if r in {"raw_digit","context_supported","roller_single_source","low_raw_score","unknown_class","tied_class"}:
                if presence is None or index is None or not f["aligned"]:return None
                centers.append(index)
                if r=="context_supported" and (data["policy_id"]!=V2_CONTEXT_POLICY.policy_id or d["candidate"] is None or not _integer(score,500_001,899_999)):return None
                if r=="roller_single_source" and (data["policy_id"]!=V2_ROLLER_POLICY.policy_id or d["candidate"] is None or not _integer(score,950_000,1_000_000)):return None
                if r=="raw_digit" and (d["candidate"] is None or not _integer(score,900_000,1_000_000)):return None
                if r=="low_raw_score" and (d["candidate"] is None or not _integer(score,0,899_999)):return None
                if r=="unknown_class" and (d["candidate"] is not None or score is None):return None
                if r=="tied_class" and (d["candidate"] is not None or score is not None):return None
            elif any(d[k] is not None for k in ("candidate","raw_score_ppm","center_presence_ppm","center_index")):
                return None
            if (r=="alignment_failed")!= (not f["aligned"]):return None
        if any(a-b!=1 for a,b in zip(exponents,exponents[1:])):return None
        complete=f["aligned"] and f["center_count"]==8 and len(set(centers))==8 and all(d["reason"] in {"raw_digit","context_supported","roller_single_source"} for d in f["digits"])
        if (f["frame_reason"]=="complete")!=complete:return None
        if data["policy_id"]==V2_CONTEXT_POLICY.policy_id and not complete:return None
        if data["policy_id"]==V2_LAST_CENTER_POLICY.policy_id:
            if complete:
                if f["digits"][-1]["raw_score_ppm"]<950_000:return None
            elif (not f["aligned"] or f["frame_reason"]!="incomplete" or f["center_count"]!=7
                    or len(set(centers))!=7 or any(d["reason"]!="raw_digit" for d in f["digits"][:7])
                    or f["digits"][-1]["reason"]!="center_unmatched"):
                return None
        if data["policy_id"]==V2_ROLLER_POLICY.policy_id:
            reasons=[d["reason"] for d in f["digits"]]
            missing=reasons.count("center_unmatched")
            invalid=reasons.count("center_offset_invalid")
            weak=reasons.count("low_raw_score")
            if (not f["aligned"] or f["center_count"] not in (7,8)
                    or missing+invalid+weak>1 or len(centers)!=len(set(centers))
                    or len(centers)+invalid!=f["center_count"] or missing!=8-f["center_count"]
                    or any(r not in {"raw_digit","roller_single_source","low_raw_score","center_unmatched","center_offset_invalid"} for r in reasons)):
                return None
        if data["policy_id"]==V2_BOOTSTRAP_POLICY.policy_id:
            reasons=[d["reason"] for d in f["digits"]]
            last=f["digits"][-1]
            if (not f["aligned"] or f["center_count"]!=8 or len(set(centers))!=8 or reasons[:7]!=["raw_digit"]*7
                or (last["reason"]=="low_raw_score" and not _integer(last["raw_score_ppm"],850000,899999))
                or (last["reason"]=="raw_digit" and not _integer(last["raw_score_ppm"],950000,1000000))
                or last["reason"] not in ("raw_digit","low_raw_score")):return None
        return data
    except (ValueError,TypeError,KeyError,AttributeError,OverflowError,RecursionError):
        return None


def verified_sheet(data):
    if type(data) is not bytes or not 1<=len(data)<=MAX_SHEET_BYTES:
        return None
    try:
        # Reject wrong dimensions from the header before pixel decoding.
        with Image.open(io.BytesIO(data),formats=["JPEG"]) as image:
            if image.size!=SHEET or image.getexif().get(274,1)!=1:return None
        value=verify_jpeg(data)
        return value if (value.width,value.height)==SHEET else None
    except (ImageError,Image.DecompressionBombError,ValueError,TypeError,OSError,SyntaxError,AttributeError):
        return None


def prepare_retained_frames(values,fence,original,accepted_digests):
    """Return bounded DB rows or abstain; optional evidence cannot veto commit."""
    if (type(values) is not tuple or len(values)!=fence.last_sequence-fence.first_sequence+1
            or not 2<=len(values)<=MAX_FRAMES):
        return ()
    rows=[];digests=[]
    try:
        expected=tuple((r.id,r.weight_ml,r.kind) for r in fence.layout.regions)
        for i,value in enumerate(values):
            if type(value) is not CapturedDigitEvidence:return ()
            doc=parse_frame(value.metadata)
            if doc is None or doc["policy_id"]!=IDENTITY.policy_id:return ()
            frame=doc["frame"]
            if (doc["meter_id"]!=fence.snapshot.meter_id or doc["observation_id"]!=fence.observation_id
                    or doc["calibration_revision"]!=fence.snapshot.calibration_revision
                    or doc["acquisition_revision"]!=fence.snapshot.acquisition_revision
                    or frame["frame_index"]!=i or frame["capture_sequence"]!=str(fence.first_sequence+i)
                    or tuple((d["region_id"],10**(d["exponent"]+6),"roller") for d in frame["digits"])!=expected):
                return ()
            sheet=None
            if value.sheet is not None:
                if type(value.sheet) is not VerifiedJpeg or verified_sheet(value.sheet.data)!=value.sheet:return ()
                sheet=value.sheet.data
            if frame["has_sheet"]!=(sheet is not None):return ()
            rows.append((fence.observation_id,i,value.metadata,sheet,len(value.metadata)+(len(sheet) if sheet else 0)))
            digests.append(frame["capture_digest"])
        if digests[-1]!=original.digest or (accepted_digests and tuple(digests)!=accepted_digests):return ()
        return tuple(rows)
    except Exception:
        # Optional metadata/image problems must not alter a reading outcome.
        return ()


def evidence_envelope(rows,meter_id,observation_id):
    """Validate metadata-only readback without ever retrieving sheet blobs."""
    if not 2<=len(rows)<=MAX_FRAMES:return None
    expected=None;frames=[];first=None;layout=None
    for i,row in enumerate(rows):
        doc=parse_frame(row["metadata"])
        if doc is None:return None
        frame=doc.pop("frame")
        sequence=int(frame["capture_sequence"])
        if first is None:first=sequence
        positions=tuple((d["region_id"],d["exponent"]) for d in frame["digits"])
        if layout is None:layout=positions
        if (doc["meter_id"]!=meter_id or doc["observation_id"]!=observation_id
                or (expected is not None and doc!=expected) or positions!=layout
                or frame["frame_index"]!=i or row["frame_index"]!=i or sequence!=first+i
                or bool(row["has_sheet"])!=frame["has_sheet"]):
            return None
        expected=doc;frames.append(frame)
    if expected["policy_id"]==V2_LAST_CENTER_POLICY.policy_id:
        if len(frames)!=2 or {f["frame_reason"] for f in frames}!={"complete","incomplete"}:return None
        if [d["candidate"] for d in frames[0]["digits"][:7]]!=[d["candidate"] for d in frames[1]["digits"][:7]]:return None
    if expected["policy_id"]==V2_ROLLER_POLICY.policy_id:
        if len(frames)!=2:return None
        shared=0;single=0
        for a,b in zip(frames[0]["digits"],frames[1]["digits"]):
            if a["candidate"] is not None and b["candidate"] is not None and a["candidate"]!=b["candidate"]:return None
            if a["reason"]==b["reason"]=="raw_digit":shared+=1
            elif (a["reason"]=="roller_single_source" and b["reason"] in {"low_raw_score","center_unmatched","center_offset_invalid"}
                  or b["reason"]=="roller_single_source" and a["reason"] in {"low_raw_score","center_unmatched","center_offset_invalid"}):single+=1
            else:return None
        if shared<6 or single not in (1,2):return None
    if expected["policy_id"]==V2_BOOTSTRAP_POLICY.policy_id:
        if len(frames)!=2 or frames[0]["capture_digest"]==frames[1]["capture_digest"] or {f["frame_reason"] for f in frames}!={"complete","incomplete"}:return None
        if [d["candidate"] for d in frames[0]["digits"]]!=[d["candidate"] for d in frames[1]["digits"]]:return None
    return {**expected,"frames":frames}


def contextualize_retained_frames(rows,evidence):
    """Writer-owned annotation from the independently validated proof only.

    Optional UI detail must exactly match the proof's original raw evidence;
    otherwise discard it rather than show static-policy failure as acceptance.
    """
    proof=context_proof(evidence)
    if proof is None or len(rows)!=len(proof.frames):return ()
    result=[]
    for row,frame in zip(rows,proof.frames):
        oid,index,metadata,sheet,size=row
        doc=parse_frame(metadata)
        if doc is None:return ()
        f=doc["frame"]
        if (f["capture_digest"]!=frame.digest or f["capture_sequence"]!=str(frame.sequence)
                or f["center_count"]!=8 or f["aligned"] is not True):return ()
        for i,d in enumerate(f["digits"]):
            if (d["candidate"],d["raw_score_ppm"],d["center_presence_ppm"],d["center_index"])!=(
                   frame.raw_classes[i],frame.raw_scores_ppm[i],frame.presence_ppm[i],frame.center_indices[i]):return ()
            d["reason"]="context_supported" if i in frame.assisted_places else "raw_digit"
        doc["policy_id"]=V2_CONTEXT_POLICY.policy_id
        f["frame_reason"]="complete"
        encoded=_canonical(doc)
        if parse_frame(encoded) is None:return ()
        result.append((oid,index,encoded,sheet,len(encoded)+(len(sheet) if sheet else 0)))
    return tuple(result)


def label_last_center_frames(rows,evidence):
    """Writer-owned provenance annotation, not a reconstruction of a missing digit."""
    proof=last_center_proof(evidence)
    if proof is None or len(rows)!=2:return ()
    result=[]
    for row,observed in zip(rows,evidence.frames):
        oid,index,metadata,sheet,size=row
        doc=parse_frame(metadata)
        if doc is None or doc["policy_id"]!=IDENTITY.policy_id:return ()
        frame=doc["frame"]
        if (frame["capture_digest"]!=observed.digest or frame["capture_sequence"]!=str(observed.sequence)
                or frame["center_count"]!=observed.center_count or frame["aligned"] is not True
                or frame["frame_reason"]!=("incomplete" if observed.absent_last_center else "complete")):
            return ()
        for digit,actual in zip(frame["digits"],observed.digits):
            if (digit["reason"],digit["candidate"],digit["raw_score_ppm"],digit["center_presence_ppm"],digit["center_index"])!=(
                "raw_digit",actual.raw_class,actual.raw_score_ppm,actual.presence_ppm,actual.center_index):return ()
        if observed.absent_last_center:
            missing=frame["digits"][-1]
            if missing["reason"]!="center_unmatched" or any(missing[k] is not None for k in (
                "candidate","raw_score_ppm","center_presence_ppm","center_index")):return ()
        doc["policy_id"]=V2_LAST_CENTER_POLICY.policy_id
        encoded=_canonical(doc)
        if parse_frame(encoded) is None:return ()
        result.append((oid,index,encoded,sheet,len(encoded)+(len(sheet) if sheet else 0)))
    return tuple(result)

def label_roller_frames(rows,evidence):
    """Match actual detail to independently validated durable proof; no fill."""
    proof=roller_proof(evidence)
    if proof is None or len(rows)!=2:return ()
    result=[]
    for row,observed in zip(rows,evidence.frames):
        oid,index,metadata,sheet,size=row
        doc=parse_frame(metadata)
        if doc is None or doc["policy_id"]!=IDENTITY.policy_id:return ()
        frame=doc["frame"]
        if (frame["capture_digest"]!=observed.digest or frame["capture_sequence"]!=str(observed.sequence)
                or frame["center_count"]!=observed.center_count or frame["aligned"] is not True):
            return ()
        for d,w,source in zip(frame["digits"],observed.wheels,proof.sources):
            if w.reason=="matched":
                reason="raw_digit" if w.raw_score_ppm>=900_000 else "low_raw_score"
                if (d["reason"],d["candidate"],d["raw_score_ppm"],d["center_presence_ppm"],d["center_index"])!=(
                        reason,w.raw_class,w.raw_score_ppm,w.presence_ppm,w.center_index):return ()
                if source==(1<<index):d["reason"]="roller_single_source"
            else:
                reason="center_unmatched" if w.reason=="absent" else "center_offset_invalid"
                if d["reason"]!=reason or any(d[k] is not None for k in ("candidate","raw_score_ppm","center_presence_ppm","center_index")):return ()
        doc["policy_id"]=V2_ROLLER_POLICY.policy_id
        encoded=_canonical(doc)
        if parse_frame(encoded) is None:return ()
        result.append((oid,index,encoded,sheet,len(encoded)+(len(sheet) if sheet else 0)))
    return tuple(result)

def label_bootstrap_frames(rows,evidence):
    proof=bootstrap_proof(evidence)
    if proof is None or len(rows)!=2:return ()
    result=[]
    for row,observed in zip(rows,evidence.frames):
        oid,index,metadata,sheet,size=row
        doc=parse_frame(metadata)
        if doc is None or doc["policy_id"]!=IDENTITY.policy_id:return ()
        frame=doc["frame"]
        if (frame["capture_digest"]!=observed.digest or frame["capture_sequence"]!=str(observed.sequence)
            or frame["center_count"]!=8 or frame["aligned"] is not True):return ()
        for d,w in zip(frame["digits"],observed.wheels):
            if (d["reason"],d["candidate"],d["raw_score_ppm"],d["center_presence_ppm"],d["center_index"])!=(
                "raw_digit" if w.raw_score_ppm>=900000 else "low_raw_score",w.raw_class,w.raw_score_ppm,w.presence_ppm,w.center_index):return ()
        doc["policy_id"]=V2_BOOTSTRAP_POLICY.policy_id
        encoded=_canonical(doc)
        if parse_frame(encoded) is None:return ()
        result.append((oid,index,encoded,sheet,len(encoded)+(len(sheet) if sheet else 0)))
    return tuple(result)
