"""Local-only experimental optical complement; no accepted-reading path."""
from dataclasses import dataclass, asdict, replace
import hashlib
import json
import math
from .consensus import Attempt, Reason, Status, _check_capture_envelope, _within_flow
from .digit_evidence import capture_digit_evidence, parse_frame
from .operational_identity import V2_OPERATIONAL_POLICY as V2
from .v3_shadow import TARGET_6_7_PROFILE, validate_frames
from .v3_shadow_r3 import R3Spec, QUALITY_THRESHOLD_PPM
from .volume import MAX_VOLUME_ML
from .window_model import WindowDiagnosticObservation

POLICY = "local-v2-r3-two-burst-pilot-v1"
MIN_INTERVAL_MS = 120_000
MAX_INTERVAL_MS = 300_000
PREFIX_ML = 100_000
MAX_METADATA_BYTES = 16_384
MAX_TOTAL_BYTES = 4 * 1024 * 1024

@dataclass(frozen=True)
class CaptureBinding:
    sequence: int
    digest: str
    sample: object

@dataclass(frozen=True)
class Burst:
    observation_id: str
    meter_id: str
    identity: str
    raw_ml: int
    captures: tuple
    watermark: tuple
    prior_watermark: tuple
    provenance: dict
    envelope: dict

def enabled(value, model, threshold, profile):
    return value == "1" and model == "r3" and threshold == 850_000 and profile == TARGET_6_7_PROFILE

def _clock_delta(a, b):
    return (b["utc_ms"] > a["utc_ms"] and b["monotonic_ms"] > a["monotonic_ms"]
            and abs((b["utc_ms"] - a["utc_ms"]) - (b["monotonic_ms"] - a["monotonic_ms"])) <= 251)

def _time(sample):
    return dict(utc_ms=sample.utc_ms, monotonic_ms=math.floor(sample.monotonic * 1000))

def inspect_burst(prepared, evaluated, observations, r3_frames, spec, config, *, deadline, cross_session_anchor=None):
    """Use only the actual live, already committed native observation."""
    fence=prepared.fence
    decision=evaluated.decision
    prior=fence.snapshot.confirmed
    anchor=fence.context_anchor
    policy=evaluated.learning_policy
    if decision.status!=Status.REJECTED or decision.reason!=Reason.REGION_UNRESOLVED:
        return "v2_precedence",None
    if (not evaluated.pilot_lease or not evaluated.pilot_lease()
            or evaluated.learning_clock_qualified is not True or not fence.clock_session
            or policy is None or policy.adapter_policy_id!=V2.policy_id):
        return "clock_or_identity",None
    anchor_clock_qualified=(anchor is not None and fence.context_latest==anchor and anchor.monotonic_ms is not None)
    anchor_clock_session=fence.clock_session
    if not anchor_clock_qualified:
        if cross_session_anchor is None:return "independent_anchor_required",None
        anchor,anchor_clock_session=cross_session_anchor
        if anchor.monotonic_ms is not None or anchor_clock_session==fence.clock_session:return "independent_anchor_required",None
    if (anchor is None or anchor.policy_id!=V2.policy_id
            or prior is None or (prior.raw_ml,prior.total_ml,prior.observed_at_ms)!=(anchor.raw_ml,anchor.total_ml,anchor.time_ms)
            or fence.layout.capacity_ml is not None or fence.accepted_digests!=anchor.digests):
        return "independent_anchor_required",None
    if (policy.frame_count!=2 or len(observations)!=2 or len(evaluated.pilot_frames)!=2
            or len(evaluated.digit_pending)!=2 or type(spec) is not R3Spec
            or not spec.matches(config,fence.reference_digest)
            or not validate_frames(r3_frames,fence,850_000,quality_threshold_ppm=QUALITY_THRESHOLD_PPM,profile=TARGET_6_7_PROFILE)
            or [r.weight_ml for r in fence.layout.regions]!=[10**power for power in range(10,2,-1)]):
        return "incomplete_or_unsupported",None
    native=Attempt(evaluated.pilot_frames,prepared.started.utc_ms,evaluated.completed.utc_ms,True)
    watermark,error=_check_capture_envelope(fence.snapshot,prior,native,policy)
    if error is not None or watermark!=decision.watermark:
        return "capture_envelope",None
    captures=[]
    for o,frame,pending,r3 in zip(observations,native.frames,evaluated.digit_pending,r3_frames):
        if (frame.registration_gate is not True or frame.carry_coherent is not False or frame.wrap_side is not None
                or frame.alignment_ppm is not None or len(frame.regions)!=8
                or {r.region_id for r in frame.regions}!={r.id for r in fence.layout.regions}
                or not pending.aligned or pending.aligned_image is None
                or o.sequence!=frame.capture_sequence or frame.capture_id!=fence.capture_id(o.sequence)
                or frame.observed_at_ms!=o.sample.utc_ms or not o.sample.verified
                or o.sequence!=pending.sequence or o.sequence!=r3["sequence"]
                or o.digest!=pending.capture_digest or o.digest!=r3["capture_digest"]
                or len(pending.observed)!=8 or len(r3["wheels"])!=8):
            return "capture_or_alignment",None
        if any(type(d) is not WindowDiagnosticObservation or d.raw_reason!='visible_digit'
                or d.raw_confidence!=d.raw_top_score or d.invalid_peak is not None or d.center_count!=8
                for d in pending.observed):return "v2_missing_regions",None
        captured=capture_digit_evidence(fence,config,replace(pending,aligned_image=None),deadline)
        raw=parse_frame(captured.metadata) if captured is not None else None
        if raw is None:return "v2_missing_regions",None
        v2=raw["frame"]
        if (v2["center_count"]!=8 or len({d["center_index"] for d in v2["digits"]})!=8
                or any(d["center_index"] is None or d["center_presence_ppm"] is None
                       or d["center_presence_ppm"]<750_000 or d["candidate"] is None
                       or d["raw_score_ppm"] is None or d["reason"] not in ("raw_digit","low_raw_score")
                       for d in v2["digits"])):
            return "v2_missing_regions",None
        classes=[];scores=[];quality=[];v2_classes=[];v2_scores=[]
        for i,(a,b) in enumerate(zip(v2["digits"],r3["wheels"])):
            cls=b["raw_class"];score=b["score_ppm"];q=b["quality_known_ppm"]
            if type(cls) is not int or not 0<=cls<=9 or q<QUALITY_THRESHOLD_PPM:
                return "r3_quality_or_class",None
            if (i<6 and score<850_000) or (i==6 and score<=500_000):
                return "r3_score",None
            if i==5:
                if not 500_000<a["raw_score_ppm"]<900_000:return "v2_wheel6_score",None
            elif a["raw_score_ppm"]<900_000:return "v2_score",None
            elif a["candidate"]!=cls:return "model_conflict",None
            classes.append(cls);scores.append(score);quality.append(q)
            v2_classes.append(a["candidate"]);v2_scores.append(a["raw_score_ppm"])
        captures.append(dict(capture_id=frame.capture_id,sequence=str(o.sequence),digest=o.digest,
             **_time(o.sample),clock_verified=True,classes=classes,r3_scores_ppm=scores,r3_quality_ppm=quality,
             v2_classes=v2_classes,v2_scores_ppm=v2_scores,center_indices=[d["center_index"] for d in v2["digits"]]))
    a,b=captures
    if not _clock_delta(a,b):return "clock_discontinuity",None
    if a["digest"]==b["digest"] or any(x["digest"] in fence.accepted_digests for x in captures):
        return "capture_replay",None
    if a["classes"]!=b["classes"]:return "burst_disagreement",None
    if not any(x["v2_classes"][5]==x["classes"][5] for x in captures):return "wheel6_no_agreement",None
    if not any(x["r3_scores_ppm"][7]>500_000 for x in captures):return "wheel8_no_support",None
    raw_ml=sum(d*r.weight_ml for d,r in zip(a["classes"],fence.layout.regions))
    delta=raw_ml-prior.raw_ml
    if delta<0 or prior.total_ml+delta>MAX_VOLUME_ML:return "backward_or_overflow",None
    if raw_ml//PREFIX_ML!=prior.raw_ml//PREFIX_ML:return "prefix_changed",None
    anchor_time={"utc_ms":anchor.time_ms,"monotonic_ms":anchor.monotonic_ms}
    for c in captures:
        elapsed=c["utc_ms"]-anchor.time_ms
        # Cross-session UTC arithmetic is an unqualified local plausibility
        # filter, never continuity/physical proof for a prior monotonic clock.
        if elapsed<=0 or (anchor_clock_qualified and not _clock_delta(anchor_time,c)):return "clock_discontinuity",None
        if elapsed>=policy.long_gap_ms:return "long_gap",None
        if not _within_flow(delta,elapsed,policy):return "flow_limit",None
    provenance=dict(policy=POLICY,v2=json.loads(V2.serialized),
        r3=spec.metadata(),profile=TARGET_6_7_PROFILE,threshold_ppm=850_000,
        reference_digest=fence.reference_digest,generation=fence.generation,source_revision=fence.source_revision,
        geometry_revision=fence.geometry_revision,geometry_fingerprint=spec.geometry_fingerprint,
        manual_event_id=fence.manual_event_id,calibration_revision=fence.snapshot.calibration_revision,
        acquisition_revision=fence.snapshot.acquisition_revision,clock_session=fence.clock_session,
        anchor=asdict(anchor),anchor_clock_qualified=anchor_clock_qualified,anchor_clock_session=anchor_clock_session,limits=asdict(policy))
    identity=hashlib.sha256(json.dumps(provenance,sort_keys=True,separators=(",",":"),allow_nan=False).encode()).hexdigest()
    prior_wm=fence.snapshot.watermark
    return "eligible",Burst(fence.observation_id,fence.snapshot.meter_id,identity,raw_ml,tuple(captures),
        (watermark.sequence,watermark.observed_at_ms),(prior_wm.sequence,prior_wm.observed_at_ms),provenance,
        dict(started=_time(prepared.started),completed=_time(evaluated.completed),clock_qualified=True,
             prior_watermark=dict(sequence=str(prior_wm.sequence),utc_ms=prior_wm.observed_at_ms),
             consumed_watermark=dict(sequence=str(watermark.sequence),utc_ms=watermark.observed_at_ms)))

def pair(current,previous):
    """Only live adjacent bursts qualify, never recovered persisted pilots."""
    if previous is None:return "provisional","first_burst",current
    if previous.meter_id==current.meter_id and ({x["digest"] for x in previous.captures}&{x["digest"] for x in current.captures}):
        return "rejected","capture_replay",None
    if (previous.meter_id!=current.meter_id or previous.identity!=current.identity
            or previous.watermark!=current.prior_watermark
            or int(current.captures[0]["sequence"])!=int(previous.captures[-1]["sequence"])+1):
        return "provisional","context_changed",current
    if previous.raw_ml!=current.raw_ml or previous.captures[0]["classes"]!=current.captures[0]["classes"]:
        return "rejected","intervening_disagreement",None
    a,b=previous.captures[-1],current.captures[0]
    elapsed=b["utc_ms"]-a["utc_ms"];monotonic_elapsed=b["monotonic_ms"]-a["monotonic_ms"]
    if not _clock_delta(a,b):return "rejected","clock_discontinuity",None
    if min(elapsed,monotonic_elapsed)<MIN_INTERVAL_MS:return "provisional","interval_too_short",current
    if max(elapsed,monotonic_elapsed)>MAX_INTERVAL_MS:return "provisional","interval_too_long",current
    if current.provenance.get('anchor_clock_qualified') is True and previous.provenance.get('anchor_clock_qualified') is True:
        return "qualified","two_bursts",None
    if current.provenance.get('anchor_clock_qualified') is False and previous.provenance.get('anchor_clock_qualified') is False:
        return "optical_only","prior_clock_unqualified",None
    return "rejected","clock_discontinuity",None

def document(status,reason,current=None,previous=None):
    result=dict(policy=POLICY,status=status,reason=reason,local_only=True)
    if current is not None and status in ("provisional","qualified","optical_only"):
        result.update(raw_ml=str(current.raw_ml),provenance=current.provenance,
                      captures=list(current.captures),observation_ids=[current.observation_id],burst_contexts=[current.envelope])
        if status in ("qualified","optical_only"):
            result["captures"]=list(previous.captures)+result["captures"]
            result["observation_ids"].insert(0,previous.observation_id)
            result["burst_contexts"].insert(0,previous.envelope)
    return result
