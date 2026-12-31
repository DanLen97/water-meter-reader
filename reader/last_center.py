"""Pure proof for one complete V2 frame and one seven-center corroboration.

The incomplete frame never becomes a candidate. Its seven observed places
only constrain the physically possible prefix. The accepted value/time comes
from the actual complete image; both independent acquisitions are consumed.
"""
from dataclasses import dataclass,asdict
import json

from .physics_context import (Identity,Prior,Limits,Digit,BASE_POLICY,MS_PER_HOUR,
    MAX_ML,NORMAL_PPM,PRESENCE_PPM,_integer,_identifier,_digest,_identity,_prior)

LAST_CENTER_POLICY="own-window-rollover-v2-static-burst-last-center-absent-v1"
LAST_MIN_PPM=950_000
MAX_PROOF_BYTES=32_768


@dataclass(frozen=True)
class Capture:
    identity: Identity
    capture_id: str
    sequence: int
    time_ms: int
    digest: str
    registered: bool
    digits: tuple[Digit,...]
    monotonic_ms: int
    center_count: int
    absent_last_center: bool
    absence_reason: str | None  # actual model observation reason; no last digit evidence


@dataclass(frozen=True)
class LastCenterContext:
    identity: Identity
    prior: Prior  # actual latest committed, independently qualified v1 event
    watermark_sequence: int
    watermark_time_ms: int
    limits: Limits
    clock_verified: bool
    started_ms: int
    completed_ms: int
    frames: tuple[Capture,...]
    clock_session: str


@dataclass(frozen=True)
class LastCenterProof:
    complete_index: int
    raw_ml: int
    minimum_raw_score_ppm: int
    complete_last_score_ppm: int


def last_center_proof(context:LastCenterContext) -> LastCenterProof|None:
    """Only exactly one complete frame and one genuine absent-last-center frame.

    Full raw may progress from prior; the partial prefix must be reachable at
    its own time and compatible with the complete value. No missing digit is
    selected, even for an internal candidate.
    """
    if type(context) is not LastCenterContext or not _identity(context.identity) or not _identifier(context.clock_session):
        return None
    limits=context.limits
    if (type(limits) is not Limits or not _integer(limits.resolution_ml,1)
            or not _integer(limits.max_ml_per_hour,1) or type(limits.frame_count) is not int or limits.frame_count!=2
            or not all(_integer(v,1) for v in (limits.min_spacing_ms,limits.max_span_ms,limits.max_age_ms,limits.long_gap_ms))
            or limits.min_spacing_ms>limits.max_span_ms or limits.capacity_ml is not None):
        return None
    resolution=limits.resolution_ml;maximum=resolution*99_999_999
    prior=context.prior
    if (maximum>MAX_ML or not _prior(prior,context.identity,resolution,maximum)
            or prior.policy_id!=BASE_POLICY or len(prior.digests)!=2 or context.clock_verified is not True
            or not _integer(context.watermark_sequence,prior.sequence)
            or not _integer(context.watermark_time_ms,prior.time_ms)
            or not _integer(context.started_ms,context.watermark_time_ms)
            or not _integer(context.completed_ms,context.started_ms)
            or type(context.frames) is not tuple or len(context.frames)!=2):
        return None
    ids=set();digests=set(prior.digests);complete_index=None
    sequence=context.watermark_sequence;utc=context.watermark_time_ms;mono=prior.monotonic_ms
    for i,frame in enumerate(context.frames):
        if (type(frame) is not Capture or frame.identity!=context.identity
                or not _identifier(frame.capture_id) or frame.capture_id in ids or not _digest(frame.digest) or frame.digest in digests
                or frame.registered is not True or not _integer(frame.sequence,sequence+1)
                or not _integer(frame.time_ms,max(utc+1,context.started_ms),context.completed_ms)
                or not _integer(frame.monotonic_ms,mono+1)
                or context.completed_ms-frame.time_ms>limits.max_age_ms
                or (i and (not limits.min_spacing_ms<=frame.time_ms-utc<=limits.max_span_ms
                           or not limits.min_spacing_ms<=frame.monotonic_ms-mono<=limits.max_span_ms))
                or type(frame.digits) is not tuple or type(frame.absent_last_center) is not bool):
            return None
        elapsed_upper=max(frame.time_ms-prior.time_ms,frame.monotonic_ms-prior.monotonic_ms+1)
        if elapsed_upper>=limits.long_gap_ms or prior.raw_ml+limits.max_ml_per_hour*elapsed_upper//MS_PER_HOUR+resolution>=maximum+resolution:
            return None
        count=7 if frame.absent_last_center else 8
        if (not _integer(frame.center_count,count,count) or len(frame.digits)!=count
                or (frame.absence_reason!="window_center_unmatched" if frame.absent_last_center else frame.absence_reason is not None)):
            return None
        if count==8:
            if complete_index is not None:return None
            complete_index=i
        centers=set()
        for place,digit in enumerate(frame.digits):
            if (type(digit) is not Digit or not _integer(digit.place,place,place)
                    or not _integer(digit.raw_class,0,9)
                    or not _integer(digit.raw_score_ppm,LAST_MIN_PPM if place==7 else NORMAL_PPM,1_000_000)
                    or not _integer(digit.presence_ppm,PRESENCE_PPM,1_000_000)
                    or not _integer(digit.center_index,0,95) or digit.center_index in centers
                    or not _integer(digit.center_count,count,count)):
                return None
            centers.add(digit.center_index)
        ids.add(frame.capture_id);digests.add(frame.digest)
        sequence,utc,mono=frame.sequence,frame.time_ms,frame.monotonic_ms
    if complete_index is None:return None
    complete=context.frames[complete_index];partial=context.frames[1-complete_index]
    if len(partial.digits)!=7 or tuple(d.raw_class for d in partial.digits)!=tuple(d.raw_class for d in complete.digits[:7]):
        return None
    raw=sum(d.raw_class*resolution*10**(7-d.place) for d in complete.digits)
    delta=raw-prior.raw_ml
    if delta<0 or delta*MS_PER_HOUR>limits.max_ml_per_hour*(complete.time_ms-prior.time_ms) or prior.total_ml+delta>MAX_ML:
        return None
    if complete_index==1:
        # The partial prefix observed BEFORE the complete reading must admit
        # some resolution-aligned volume reachable from prior AND able to
        # reach the real complete value within the inter-frame flow limit.
        # This is existence only; do not choose a value for the missing digit.
        prefix=raw//(10*resolution)*(10*resolution)
        lower=max(prior.raw_ml,prefix,raw-limits.max_ml_per_hour*(complete.time_ms-partial.time_ms)//MS_PER_HOUR)
        upper=min(raw,prefix+9*resolution,prior.raw_ml+limits.max_ml_per_hour*(partial.time_ms-prior.time_ms)//MS_PER_HOUR)
        if (lower+resolution-1)//resolution>upper//resolution:return None
    return LastCenterProof(complete_index,raw,min(d.raw_score_ppm for f in context.frames for d in f.digits),
                           complete.digits[-1].raw_score_ppm)


def native_attempt(context,layout):
    """Actual partial frame has seven resolved parts and one explicit unresolved part."""
    from .consensus import Attempt,Frame,RegionEvidence
    frames=[]
    for f in context.frames:
        regions=tuple(RegionEvidence(r.id,d.raw_class*r.weight_ml,None,"resolved",d.raw_score_ppm)
                      for r,d in zip(layout.regions,f.digits))
        if f.absent_last_center:regions+= (RegionEvidence(layout.regions[-1].id,None,None,"unknown"),)
        frames.append(Frame(f.identity.meter,f.identity.calibration,f.identity.acquisition,
            f.capture_id,f.sequence,f.time_ms,regions,None,False,None,f.registered))
    return Attempt(tuple(frames),context.started_ms,context.completed_ms,context.clock_verified)


def bound_proof(context,snapshot,layout,attempt,policy):
    proof=last_center_proof(context)
    if proof is None:return None
    prior=context.prior
    if (context.identity.meter!=snapshot.meter_id or context.identity.calibration!=snapshot.calibration_revision
            or context.identity.acquisition!=snapshot.acquisition_revision or snapshot.confirmed is None
            or (prior.raw_ml,prior.total_ml,prior.time_ms)!=(snapshot.confirmed.raw_ml,snapshot.confirmed.total_ml,snapshot.confirmed.observed_at_ms)
            or (context.watermark_sequence,context.watermark_time_ms)!=(snapshot.watermark.sequence,snapshot.watermark.observed_at_ms)
            or context.limits!=Limits(layout.resolution_ml,policy.max_ml_per_hour,policy.frame_count,policy.min_spacing_ms,
                policy.max_burst_span_ms,policy.max_capture_age_ms,policy.long_gap_ms,layout.capacity_ml)
            or policy.min_confidence_ppm!=NORMAL_PPM or len(layout.regions)!=8
            or any(r.kind!="roller" or r.weight_ml!=layout.resolution_ml*10**(7-i) for i,r in enumerate(layout.regions))
            or attempt!=native_attempt(context,layout)):
        return None
    return proof


def serialize_context(context):
    encoded=json.dumps(asdict(context),sort_keys=True,separators=(",",":"),allow_nan=False)
    if len(encoded)>MAX_PROOF_BYTES:raise ValueError("Oversized partial corroboration")
    return encoded


def deserialize_context(encoded):
    if type(encoded) is not str or len(encoded)>MAX_PROOF_BYTES:return None
    try:
        value=json.loads(encoded)
        def identity(v):return Identity(**v)
        def prior(v):return Prior(**{**v,"identity":identity(v["identity"]),"digests":tuple(v["digests"])})
        def capture(v):return Capture(**{**v,"identity":identity(v["identity"]),"digits":tuple(Digit(**d) for d in v["digits"])})
        context=LastCenterContext(**{**value,"identity":identity(value["identity"]),"prior":prior(value["prior"]),
            "limits":Limits(**value["limits"]),"frames":tuple(capture(f) for f in value["frames"])})
        return context if serialize_context(context)==encoded and last_center_proof(context) is not None else None
    except (ValueError,TypeError,KeyError,AttributeError,OverflowError,RecursionError):return None
