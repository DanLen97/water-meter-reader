"""First optical reading bootstrap. Manual baseline is never an optical candidate."""
from dataclasses import dataclass,asdict
import json
from .physics_context import Identity,Limits,MAX_ML,MS_PER_HOUR,_integer,_identity,_identifier,_digest
from .roller_corroboration import Capture,Wheel,_bounds,_local,native_attempt
from .last_center import MAX_PROOF_BYTES

POLICY="own-window-rollover-v2-static-burst-manual-bootstrap-v1"

@dataclass(frozen=True)
class BootstrapContext:
    identity:Identity
    baseline_ml:int
    baseline_ms:int
    watermark_sequence:int
    watermark_time_ms:int
    limits:Limits
    clock_verified:bool
    started_ms:int
    started_mono_ms:int
    completed_ms:int
    frames:tuple[Capture,...]
    clock_session:str
    bounds:tuple[tuple[float,float],...]

@dataclass(frozen=True)
class Proof:
    raw_ml:int
    observation_index:int
    weak_score_ppm:int
    strong_score_ppm:int

def bootstrap_proof(c):
    if type(c) is not BootstrapContext or not _identity(c.identity) or not _identifier(c.clock_session) or not _bounds(c.bounds):return None
    l=c.limits
    if (type(l) is not Limits or not _integer(l.resolution_ml,1) or not _integer(l.max_ml_per_hour,1)
        or type(l.frame_count) is not int or l.frame_count!=2 or l.capacity_ml is not None
        or not all(_integer(v,1) for v in (l.min_spacing_ms,l.max_span_ms,l.max_age_ms,l.long_gap_ms))
        or l.min_spacing_ms>l.max_span_ms):return None
    r=l.resolution_ml;maximum=r*99_999_999
    if (maximum>MAX_ML or not _integer(c.baseline_ml,0,maximum) or c.baseline_ml%r
        or not _integer(c.baseline_ms,1) or not _integer(c.watermark_sequence)
        or not _integer(c.watermark_time_ms,-1) or (c.watermark_sequence==0)!=(c.watermark_time_ms==-1)
        or not _integer(c.started_ms,max(c.baseline_ms,c.watermark_time_ms))
        or not _integer(c.started_mono_ms) or not _integer(c.completed_ms,c.started_ms)
        or c.clock_verified is not True or type(c.frames) is not tuple or len(c.frames)!=2):return None
    ids=set();digests=set();seq=c.watermark_sequence;utc=max(c.baseline_ms,c.watermark_time_ms);mono=c.started_mono_ms
    for i,f in enumerate(c.frames):
        if (type(f) is not Capture or f.identity!=c.identity or f.registered is not True
            or not _identifier(f.capture_id) or f.capture_id in ids or not _digest(f.digest) or f.digest in digests
            or not _integer(f.sequence,seq+1) or not _integer(f.time_ms,max(utc+1,c.started_ms),c.completed_ms)
            or not _integer(f.monotonic_ms,mono+(1 if i else 0))
            or c.completed_ms-f.time_ms>l.max_age_ms or f.time_ms-c.baseline_ms>=l.long_gap_ms
            or (i and (not l.min_spacing_ms<=f.time_ms-utc<=l.max_span_ms or not l.min_spacing_ms<=f.monotonic_ms-mono<=l.max_span_ms))
            or type(f.wheels) is not tuple or len(f.wheels)!=8 or not _integer(f.center_count,8,8)):return None
        seen=set()
        for place,w in enumerate(f.wheels):
            if (type(w) is not Wheel or not _integer(w.place,place,place) or w.reason!="matched"
                or not _integer(w.raw_class,0,9) or not _integer(w.raw_score_ppm,900000 if place<7 else 850000,1000000)
                or not _integer(w.presence_ppm,750000,1000000) or not _local(w,c.bounds) or w.center_index in seen):return None
            seen.add(w.center_index)
        ids.add(f.capture_id);digests.add(f.digest);seq,utc,mono=f.sequence,f.time_ms,f.monotonic_ms
    a,b=c.frames
    if tuple(w.raw_class for w in a.wheels)!=tuple(w.raw_class for w in b.wheels):return None
    scores=[f.wheels[-1].raw_score_ppm for f in c.frames]
    if not 850000<=min(scores)<900000 or max(scores)<950000:return None
    index=scores.index(max(scores))
    raw=sum(w.raw_class*r*10**(7-j) for j,w in enumerate(a.wheels))
    delta=raw-c.baseline_ml
    # Without a durable monotonic marker at manual confirmation, never borrow
    # elapsed time from the historical timestamp. Only time actually witnessed
    # by the ready clock in this attempt can support an increase.
    elapsed=min(a.time_ms-c.started_ms,max(0,a.monotonic_ms-c.started_mono_ms-1))
    if (delta<0 or delta*MS_PER_HOUR>l.max_ml_per_hour*elapsed
        or delta*MS_PER_HOUR>l.max_ml_per_hour*(a.time_ms-c.baseline_ms)):return None
    if c.baseline_ml+l.max_ml_per_hour*max(b.time_ms-c.baseline_ms,b.monotonic_ms-c.started_mono_ms+1)//MS_PER_HOUR+r>=maximum+r:return None
    return Proof(raw,index,min(scores),max(scores))

def bound_proof(c,snapshot,layout,attempt,policy):
    proof=bootstrap_proof(c)
    if proof is None:return None
    if (c.identity.meter!=snapshot.meter_id or c.identity.calibration!=snapshot.calibration_revision
        or c.identity.acquisition!=snapshot.acquisition_revision or snapshot.confirmed is None
        or (c.baseline_ml,c.baseline_ml,c.baseline_ms)!=(snapshot.confirmed.raw_ml,snapshot.confirmed.total_ml,snapshot.confirmed.observed_at_ms)
        or (c.watermark_sequence,c.watermark_time_ms)!=(snapshot.watermark.sequence,snapshot.watermark.observed_at_ms)
        or c.limits!=Limits(layout.resolution_ml,policy.max_ml_per_hour,policy.frame_count,policy.min_spacing_ms,
            policy.max_burst_span_ms,policy.max_capture_age_ms,policy.long_gap_ms,layout.capacity_ml)
        or policy.min_confidence_ppm!=900000 or len(layout.regions)!=8
        or any(reg.kind!="roller" or reg.weight_ml!=layout.resolution_ml*10**(7-i) for i,reg in enumerate(layout.regions))
        or attempt!=native_attempt(c,layout)):return None
    return proof

def serialize_context(c):
    encoded=json.dumps(asdict(c),sort_keys=True,separators=(",",":"),allow_nan=False)
    if len(encoded)>MAX_PROOF_BYTES:raise ValueError("Oversized bootstrap proof")
    return encoded

def deserialize_context(encoded):
    if type(encoded) is not str or len(encoded)>MAX_PROOF_BYTES:return None
    try:
        v=json.loads(encoded)
        def identity(v):return Identity(**v)
        def frame(v):return Capture(**{**v,"identity":identity(v["identity"]),"wheels":tuple(Wheel(**w) for w in v["wheels"])})
        c=BootstrapContext(**{**v,"identity":identity(v["identity"]),"limits":Limits(**v["limits"]),
            "frames":tuple(frame(f) for f in v["frames"]),"bounds":tuple(tuple(b) for b in v["bounds"])})
        return c if serialize_context(c)==encoded and bootstrap_proof(c) is not None else None
    except (ValueError,TypeError,KeyError,AttributeError,OverflowError,RecursionError):return None
