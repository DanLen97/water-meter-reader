"""Pure two-capture, per-roller corroboration proof. Never a complete frame."""
from dataclasses import dataclass,asdict
import json
import math
from .physics_context import (Identity,Prior,Limits,BASE_POLICY, MS_PER_HOUR,MAX_ML,
    NORMAL_PPM,PRESENCE_PPM,_integer,_identifier,_digest,_identity,_prior)
from .last_center import LAST_MIN_PPM,MAX_PROOF_BYTES

ROLLER_POLICY="own-window-rollover-v2-static-burst-roller-corroboration-v1"

@dataclass(frozen=True)
class Wheel:
    place:int
    reason:str  # matched, absent or invalid_offset; weak remains matched
    raw_class:int|None
    raw_score_ppm:int|None
    presence_ppm:int|None
    center_index:int|None
    offset:float|None

@dataclass(frozen=True)
class Capture:
    identity:Identity
    capture_id:str
    sequence:int
    time_ms:int
    digest:str
    registered:bool
    wheels:tuple[Wheel,...]
    monotonic_ms:int
    center_count:int

@dataclass(frozen=True)
class RollerContext:
    identity:Identity
    prior:Prior
    watermark_sequence:int
    watermark_time_ms:int
    limits:Limits
    clock_verified:bool
    started_ms:int
    completed_ms:int
    frames:tuple[Capture,...]
    clock_session:str
    # Pixel-edge region bounds in the resized model's 384-pixel strip.
    bounds:tuple[tuple[float,float],...]

@dataclass(frozen=True)
class RollerProof:
    observation_index:int
    raw_ml:int
    minimum_raw_score_ppm:int
    last_score_ppm:int
    # Per place: 1=first capture, 2=second, 3=both fully qualified.
    sources:tuple[int,...]

def _finite(v):
    return type(v) in (float,int) and -384<=v<=384 and math.isfinite(v)

def _bounds(bounds):
    return (type(bounds) is tuple and len(bounds)==8
        and all(type(b) is tuple and len(b)==2 and all(_finite(v) for v in b)
                and 0<=b[0]<b[1]<=384 and b[1]-b[0]>=8 for b in bounds)
        and all(a[1]<=b[0] for a,b in zip(bounds,bounds[1:])))

def _local(w,bounds):
    if not _integer(w.center_index,0,95) or not _finite(w.offset):return False
    actual=(w.center_index+.5+w.offset)*4
    left,right=bounds[w.place]
    def central(x):
        return left<=x<right and abs(x-(left+right)/2)<=.35*(right-left)
    if w.reason=="matched":return -.5<=w.offset<=.5 and central(actual)
    return (.5<abs(w.offset)<=.51 and central((w.center_index+.5)*4) and central(actual))

def _quality(w):
    return w.reason=="matched" and w.raw_score_ppm>=NORMAL_PPM

def roller_proof(context):
    if type(context) is not RollerContext or not _identity(context.identity) or not _identifier(context.clock_session) or not _bounds(context.bounds):
        return None
    l=context.limits
    if (type(l) is not Limits or not _integer(l.resolution_ml,1) or not _integer(l.max_ml_per_hour,1)
        or type(l.frame_count) is not int or l.frame_count!=2 or l.capacity_ml is not None
        or not all(_integer(v,1) for v in (l.min_spacing_ms,l.max_span_ms,l.max_age_ms,l.long_gap_ms))
        or l.min_spacing_ms>l.max_span_ms):return None
    r=l.resolution_ml;maximum=r*99_999_999;p=context.prior
    if (maximum>MAX_ML or not _prior(p,context.identity,r,maximum) or p.policy_id!=BASE_POLICY or len(p.digests)!=2
        or context.clock_verified is not True or not _integer(context.watermark_sequence,p.sequence)
        or not _integer(context.watermark_time_ms,p.time_ms) or not _integer(context.started_ms,context.watermark_time_ms)
        or not _integer(context.completed_ms,context.started_ms) or type(context.frames) is not tuple or len(context.frames)!=2):
        return None
    ids=set();digests=set(p.digests);sequence=context.watermark_sequence;utc=context.watermark_time_ms;mono=p.monotonic_ms
    for i,f in enumerate(context.frames):
        if (type(f) is not Capture or f.identity!=context.identity or not _identifier(f.capture_id) or f.capture_id in ids
            or not _digest(f.digest) or f.digest in digests or f.registered is not True or not _integer(f.sequence,sequence+1)
            or not _integer(f.time_ms,max(utc+1,context.started_ms),context.completed_ms) or not _integer(f.monotonic_ms,mono+1)
            or context.completed_ms-f.time_ms>l.max_age_ms
            or (i and (not l.min_spacing_ms<=f.time_ms-utc<=l.max_span_ms or not l.min_spacing_ms<=f.monotonic_ms-mono<=l.max_span_ms))
            or type(f.wheels) is not tuple or len(f.wheels)!=8 or not _integer(f.center_count,7,8)):return None
        elapsed=max(f.time_ms-p.time_ms,f.monotonic_ms-p.monotonic_ms+1)
        upper=p.raw_ml+l.max_ml_per_hour*elapsed//MS_PER_HOUR+r
        if elapsed>=l.long_gap_ms or upper>=maximum+r:return None
        centers=set();weak=0
        for j,w in enumerate(f.wheels):
            if type(w) is not Wheel or not _integer(w.place,j,j) or type(w.reason) is not str or w.reason not in ("matched","absent","invalid_offset"):return None
            if w.reason=="absent":
                if any(v is not None for v in (w.raw_class,w.raw_score_ppm,w.presence_ppm,w.center_index,w.offset)):return None
                weak+=1;continue
            # Unknown/tied or non-majority classes are not accepted as weak.
            # Invalid-peak logits are only conflict vetoes, never selected.
            if (not _integer(w.raw_class,0,9) or not _integer(w.raw_score_ppm,500001,1_000_000)
                or not _integer(w.presence_ppm,PRESENCE_PPM,1_000_000) or not _local(w,context.bounds)
                or w.center_index in centers):return None
            centers.add(w.center_index)
            if not _quality(w):weak+=1
        if weak>1 or len(centers)!=f.center_count:return None
        ids.add(f.capture_id);digests.add(f.digest);sequence,utc,mono=f.sequence,f.time_ms,f.monotonic_ms
    # Invariant limits are assessed over the entire burst through its later
    # capture, not just the earlier secure observation.
    upper=(upper//r)*r
    sources=[];classes=[];scores=[]
    a,b=context.frames
    for place,(x,y) in enumerate(zip(a.wheels,b.wheels)):
        # No differing unique visible class is discarded, even weak/invalid.
        if x.raw_class is not None and y.raw_class is not None and x.raw_class!=y.raw_class:return None
        mask=int(_quality(x))+2*int(_quality(y))
        if mask==0:return None
        chosen=x if mask&1 else y
        if mask!=3:
            if chosen.raw_score_ppm<LAST_MIN_PPM:return None
            if place<7:
                weight=r*10**(7-place)
                if p.raw_ml//weight!=upper//weight or chosen.raw_class!=p.raw_ml//weight%10:return None
        sources.append(mask);classes.append(chosen.raw_class)
        scores.extend(w.raw_score_ppm for w in (x,y) if w.reason=="matched")
    if sources.count(3)<6 or all(s==3 for s in sources):return None
    # Do not let a direct caller/writer relabel a burst already eligible for
    # a higher-priority policy. All matched, weak higher-only invariant
    # observations with secure agreeing last classes are #35, not #49.
    if sources[-1]==3 and all(w.reason=="matched" for f in context.frames for w in f.wheels):
        return None
    # A true absent-last-only peer and an otherwise complete strong capture
    # belong to #42. The selected complete last already passed >=.95 above.
    if all(s==3 for s in sources[:-1]) and sources[-1] in (1,2):
        peer=b if sources[-1]==1 else a
        if peer.wheels[-1].reason=="absent":return None
    # If only one frame securely sees the last wheel, use its actual UTC.
    # Otherwise use the later actual observation, no synthesized frame.
    index=0 if sources[-1]==1 else 1
    selected=context.frames[index]
    raw=sum(n*r*10**(7-j) for j,n in enumerate(classes))
    delta=raw-p.raw_ml
    if delta<0 or delta*MS_PER_HOUR>l.max_ml_per_hour*(selected.time_ms-p.time_ms) or p.total_ml+delta>MAX_ML:return None
    # Both captures' actual leading prefix must be reachable at their own
    # times, respecting inter-frame monotonic flow. If both last classes
    # qualify, the same observed raw number must be reachable earlier too.
    if sources[-1]==3:
        if delta*MS_PER_HOUR>l.max_ml_per_hour*(a.time_ms-p.time_ms):return None
    else:
        other=context.frames[1-index]
        prefix=(raw//(10*r))*(10*r)
        lower=max(p.raw_ml,prefix);high=min(prefix+9*r,p.raw_ml+l.max_ml_per_hour*(other.time_ms-p.time_ms)//MS_PER_HOUR)
        rate=l.max_ml_per_hour*abs(other.time_ms-selected.time_ms)//MS_PER_HOUR
        if index==1:lower=max(lower,raw-rate);high=min(high,raw)
        else:lower=max(lower,raw);high=min(high,raw+rate)
        if (lower+r-1)//r>high//r:return None
    return RollerProof(index,raw,min(scores),selected.wheels[-1].raw_score_ppm,tuple(sources))

def native_attempt(context,layout):
    from .consensus import Attempt,Frame,RegionEvidence
    frames=[]
    for f in context.frames:
        parts=tuple(RegionEvidence(reg.id,w.raw_class*reg.weight_ml,None,"resolved",w.raw_score_ppm)
                    if w.reason=="matched" else RegionEvidence(reg.id,None,None,"unknown")
                    for reg,w in zip(layout.regions,f.wheels))
        frames.append(Frame(f.identity.meter,f.identity.calibration,f.identity.acquisition,f.capture_id,
            f.sequence,f.time_ms,parts,None,False,None,f.registered))
    return Attempt(tuple(frames),context.started_ms,context.completed_ms,context.clock_verified)

def bound_proof(context,snapshot,layout,attempt,policy):
    proof=roller_proof(context)
    if proof is None:return None
    p=context.prior
    if (context.identity.meter!=snapshot.meter_id or context.identity.calibration!=snapshot.calibration_revision
        or context.identity.acquisition!=snapshot.acquisition_revision or snapshot.confirmed is None
        or (p.raw_ml,p.total_ml,p.time_ms)!=(snapshot.confirmed.raw_ml,snapshot.confirmed.total_ml,snapshot.confirmed.observed_at_ms)
        or (context.watermark_sequence,context.watermark_time_ms)!=(snapshot.watermark.sequence,snapshot.watermark.observed_at_ms)
        or context.limits!=Limits(layout.resolution_ml,policy.max_ml_per_hour,policy.frame_count,policy.min_spacing_ms,
                policy.max_burst_span_ms,policy.max_capture_age_ms,policy.long_gap_ms,layout.capacity_ml)
        or policy.min_confidence_ppm!=NORMAL_PPM or len(layout.regions)!=8
        or any(reg.kind!="roller" or reg.weight_ml!=layout.resolution_ml*10**(7-i) for i,reg in enumerate(layout.regions))
        or attempt!=native_attempt(context,layout)):return None
    return proof

def serialize_context(context):
    encoded=json.dumps(asdict(context),sort_keys=True,separators=(",",":"),allow_nan=False)
    if len(encoded)>MAX_PROOF_BYTES:raise ValueError("Oversized roller proof")
    return encoded

def deserialize_context(encoded):
    if type(encoded) is not str or len(encoded)>MAX_PROOF_BYTES:return None
    try:
        v=json.loads(encoded)
        def identity(v):return Identity(**v)
        def prior(v):return Prior(**{**v,"identity":identity(v["identity"]),"digests":tuple(v["digests"])})
        def frame(v):return Capture(**{**v,"identity":identity(v["identity"]),"wheels":tuple(Wheel(**w) for w in v["wheels"])})
        context=RollerContext(**{**v,"identity":identity(v["identity"]),"prior":prior(v["prior"]),
            "limits":Limits(**v["limits"]),"frames":tuple(frame(f) for f in v["frames"]),"bounds":tuple(tuple(b) for b in v["bounds"])})
        return context if serialize_context(context)==encoded and roller_proof(context) is not None else None
    except (ValueError,TypeError,KeyError,AttributeError,OverflowError,RecursionError):return None
