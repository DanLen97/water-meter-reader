"""Explicit geometry-bound R3 primary, two independent complete captures.

No V2 model, score or centre enters the proof. The direct and historical dual
burst policies have distinct identities and proof shapes; both rederive native
optical, clock and physical checks from the same exact R3 artifact profile.
"""
from dataclasses import asdict, dataclass
import json
import math
import os
import time
from threading import RLock
from .consensus import (Attempt, Frame, RegionEvidence, Policy, Snapshot, Confirmed,
                        Watermark, Decision, Status, Reason, evaluate_burst)
from .operational_identity import (approved_r3_identity, is_r3_primary_identity,
    R3_PRIMARY_POLICY_ID, R3_SINGLE_POLICY_ID, R3_PRIMARY_POLICY_IDS, R3_PRIMARY_THRESHOLDS, operational_layout_supported)
from .v3_shadow import PACKAGE_DIR,TARGET_6_7_PROFILE,validate_frame_list,wheel_thresholds
from .v3_shadow_r3 import QUALITY_THRESHOLD_PPM,load_spec,load_artifacts,R3Worker,input_pixels
from .scheduler import GuardedLease

PRIMARY_ENV="WMR_R3_PRIMARY"
MODE_ENV="WMR_R3_PRIMARY_MODE"
MIN_INTERVAL_MS=120000
MAX_INTERVAL_MS=300000
CONFIRM_DELAY_SECONDS=125
MAX_PROOF_BYTES=32768


def policy_for(layout,max_flow,frame_count,policy_id=R3_PRIMARY_POLICY_ID):
    if (frame_count!=2 or len(layout.regions)!=8 or layout.capacity_ml is not None
            or policy_id not in R3_PRIMARY_POLICY_IDS):
        raise ValueError("R3 primary requires eight non-wrap rollers and two observations")
    if R3_PRIMARY_THRESHOLDS!=wheel_thresholds(850000,TARGET_6_7_PROFILE,r3=True):
        raise ValueError("Incompatible R3 profile")
    return Policy(max_flow,frame_count,900000,900000,1000,120000,120000,86400000,
                  max(1,layout.resolution_ml*10),300000,max(1,layout.resolution_ml*2),
                  policy_id)


def canonical(proof):
    value=json.dumps(proof,sort_keys=True,separators=(",",":"),allow_nan=False)
    if len(value.encode("utf-8"))>MAX_PROOF_BYTES:raise ValueError("R3 proof size")
    return value


def read_proof(value):
    try:
        if not isinstance(value,str) or len(value)>MAX_PROOF_BYTES:return None
        doc=json.loads(value)
        return doc if type(doc) is dict and canonical(doc)==value else None
    except (ValueError,TypeError,OverflowError,RecursionError):return None


def prompt_free_clock_time(sample):
    return {"utc_ms":sample.utc_ms,"monotonic_ms":math.floor(sample.monotonic*1000),"verified":sample.verified}


def _clock_time(v):
    return (type(v) is dict and set(v)=={"utc_ms","monotonic_ms","verified"}
            and all(type(v[k]) is int and 0<=v[k]<(1<<63) for k in ("utc_ms","monotonic_ms"))
            and v["verified"] is True)


def _clock_delta(a,b,strict=False):
    return (_clock_time(a) and _clock_time(b) and b["utc_ms"]>=a["utc_ms"]+(1 if strict else 0)
            and b["monotonic_ms"]>=a["monotonic_ms"]+(1 if strict else 0)
            and abs(b["utc_ms"]-a["utc_ms"]-b["monotonic_ms"]+a["monotonic_ms"])<=250)


def make_burst(fence,identity,geometry,started,completed,observations,evidence):
    return {"observation_id":fence.observation_id,"identity":identity.serialized,
        "geometry_fingerprint":geometry,"reference_digest":fence.reference_digest,
        "generation":fence.generation,"source_revision":fence.source_revision,
        "geometry_revision":fence.geometry_revision,"manual_event_id":fence.manual_event_id,
        "clock_session":fence.clock_session,"snapshot":asdict(fence.snapshot),
        "started":prompt_free_clock_time(started),"completed":prompt_free_clock_time(completed),
        "frames":[{"capture_id":fence.capture_id(o.sequence),**prompt_free_clock_time(o.sample),
                   "optical":e} for o,e in zip(observations,evidence)]}


def snapshot_of(burst):
    s=burst["snapshot"]
    return Snapshot(s["meter_id"],s["calibration_revision"],s["acquisition_revision"],
                    Confirmed(**s["confirmed"]),Watermark(**s["watermark"]))


def _binding(b):
    return tuple(b[k] for k in ("identity","geometry_fingerprint","reference_digest","generation",
                  "source_revision","geometry_revision","manual_event_id","clock_session"))


def single_burst(b,layout,policy,identity):
    """Native consensus rederived from the complete R3 evidence; no stored digit guessing."""
    try:
        from .model_package import canonical_sha
        if (not is_r3_primary_identity(identity) or policy.adapter_policy_id!=identity.policy_id
                or type(b) is not dict or set(b)!={
            "observation_id","identity","geometry_fingerprint","reference_digest","generation",
            "source_revision","geometry_revision","manual_event_id","clock_session","snapshot",
            "started","completed","frames"}):return None
        if (b["identity"]!=identity.serialized or not canonical_sha(b["geometry_fingerprint"])
                or not canonical_sha(b["reference_digest"]) or not isinstance(b["clock_session"],str)
                or not 1<=len(b["clock_session"])<=100
                or not isinstance(b["observation_id"],str) or not 1<=len(b["observation_id"])<=100
                or any(type(b[k]) is not int or b[k]<0 for k in
                    ("generation","source_revision","geometry_revision","manual_event_id"))
                or type(b["frames"]) is not list or len(b["frames"])!=2):return None
        optical=[f["optical"] for f in b["frames"]]
        seqs=[f["sequence"] for f in optical]
        if (not validate_frame_list(optical,seqs[0],seqs[-1],[r.weight_ml for r in layout.regions],
                   850000,quality_threshold_ppm=QUALITY_THRESHOLD_PPM,profile=TARGET_6_7_PROFILE)
                or len({f["capture_digest"] for f in optical})!=2):return None
        snapshot=snapshot_of(b)
        samples=[b["started"]]
        frames=[]
        for item,actual in zip(b["frames"],optical):
            if type(item) is not dict or set(item)!={"capture_id","utc_ms","monotonic_ms","verified","optical"}:return None
            sample={k:item[k] for k in ("utc_ms","monotonic_ms","verified")}
            samples.append(sample)
            if actual["reason"] in ("complete","incomplete"):
                parts=tuple(RegionEvidence(reg.id,None if w["candidate"] is None else w["candidate"]*reg.weight_ml,
                               None,"resolved" if w["candidate"] is not None else "unknown",w["score_ppm"])
                            for reg,w in zip(layout.regions,actual["wheels"]))
            else:parts=tuple(RegionEvidence(reg.id,None,None,"unknown") for reg in layout.regions)
            frames.append(Frame(snapshot.meter_id,snapshot.calibration_revision,snapshot.acquisition_revision,
                       item["capture_id"],actual["sequence"],item["utc_ms"],parts,None,False,
                       registration_gate=actual["reason"] in ("complete","incomplete")))
        samples.append(b["completed"])
        if not all(_clock_delta(samples[0],s) and _clock_delta(a,s)
                   for a,s in zip(samples,samples[1:])):return None
        return evaluate_burst(snapshot,layout,Attempt(tuple(frames),b["started"]["utc_ms"],
                                     b["completed"]["utc_ms"],True),policy)
    except (TypeError,ValueError,KeyError,AttributeError,OverflowError):return None


def digests_of(burst):
    return tuple(f["optical"]["capture_digest"] for f in burst["frames"])


def direct_decision(current,layout,policy,identity):
    """One *complete* agreeing two-image burst. Never fuse or guess a digit."""
    if not is_r3_primary_identity(identity) or identity.policy_id!=R3_SINGLE_POLICY_ID:return None
    now=single_burst(current,layout,policy,identity)
    if now is None:return None
    if now.status!=Status.ACCEPTED:
        # Long-gap/flow/clock/optical failures remain failures, not an automatic
        # confirmation or a source for an inferred incomplete measurement.
        return Decision(Status.REJECTED,now.reason,now.watermark)
    return now


def pair_decision(current,previous,layout,policy,identity):
    """Return native decision with second-burst fence, plus whether prior was used.

    The first qualifying burst is never a reading. A new complete burst after a
    too-short/too-long interval seeds a new pair; a contradicting one rejects.
    """
    if not is_r3_primary_identity(identity) or identity.policy_id!=R3_PRIMARY_POLICY_ID:return None,False
    now=single_burst(current,layout,policy,identity)
    if now is None:return None,False
    if now.status!=Status.ACCEPTED:
        # Long gaps / unverified or incomplete evidence never qualify here.
        return Decision(Status.REJECTED,now.reason,now.watermark),False
    pending=Decision(Status.CORROBORATION_REQUIRED,Reason.R3_CORROBORATION,now.watermark,
                     candidates=now.candidates)
    if previous is None:return pending,False
    before=single_burst(previous,layout,policy,identity)
    if (before is None or before.status!=Status.ACCEPTED or _binding(current)!=_binding(previous)
        or snapshot_of(current).confirmed!=snapshot_of(previous).confirmed
        or snapshot_of(current).watermark!=before.watermark
        or current["frames"][0]["optical"]["sequence"]!=before.watermark.sequence+1
        or current["observation_id"]==previous["observation_id"]):
        return pending,False
    if set(digests_of(current))&set(digests_of(previous)):
        return Decision(Status.REJECTED,Reason.REPLAY,now.watermark),False
    if before.accepted.raw_ml!=now.accepted.raw_ml:
        return Decision(Status.REJECTED,Reason.BURST_DISAGREEMENT,now.watermark),False
    a={k:previous["frames"][-1][k] for k in ("utc_ms","monotonic_ms","verified")}
    b={k:current["frames"][0][k] for k in ("utc_ms","monotonic_ms","verified")}
    if not _clock_delta(a,b,strict=True):return Decision(Status.REJECTED,Reason.CLOCK_UNVERIFIED,now.watermark),False
    dt=b["utc_ms"]-a["utc_ms"];dm=b["monotonic_ms"]-a["monotonic_ms"]
    if min(dt,dm)<MIN_INTERVAL_MS or max(dt,dm)>MAX_INTERVAL_MS:return pending,False
    return now,True


def current_bound(burst,fence,identity,geometry,completed_at_ms):
    try:
        return (burst["observation_id"]==fence.observation_id and burst["identity"]==identity.serialized
                and burst["geometry_fingerprint"]==geometry and burst["reference_digest"]==fence.reference_digest
                and (burst["generation"],burst["source_revision"],burst["geometry_revision"],burst["manual_event_id"],
                     burst["clock_session"])==(fence.generation,fence.source_revision,fence.geometry_revision,
                                                fence.manual_event_id,fence.clock_session)
                and snapshot_of(burst)==fence.snapshot and burst["completed"]["utc_ms"]==completed_at_ms
                and len(burst["frames"])==fence.last_sequence-fence.first_sequence+1
                and all(f["optical"]["sequence"]==seq and f["capture_id"]==fence.capture_id(seq)
                        for f,seq in zip(burst["frames"],range(fence.first_sequence,fence.last_sequence+1))))
    except (TypeError,ValueError,KeyError,AttributeError):return False


@dataclass(frozen=True)
class R3Pending:
    burst:dict
    lease:object


class R3PrimaryVision:
    def __init__(self,spec,identity,worker):
        if (not is_r3_primary_identity(identity) or approved_r3_identity(spec,identity.policy_id)!=identity):
            raise ValueError("Unreviewed R3 package")
        self.spec=spec;self.identity=identity;self.worker=worker;self._lock=RLock()

    @property
    def available(self):return self.worker.available is True

    def is_supported(self,config):
        try:return (self.available and operational_layout_supported(config)
                    and self.spec.matches(config,config["reference"]["digest"])
                    and config["operation"]["frames_per_attempt"]==2
                    and config["operation"]["rollover_capacity_m3"] is None)
        except (TypeError,KeyError,AttributeError):return False

    def qualification_lease(self):
        return GuardedLease(lambda:self.available,self._lock)

    def close(self):
        with self._lock:self.worker.close()

    def observe(self,reference,obs,config,fence,deadline,sequence,*,pipeline_input=None):
        from .phase_runtime import align_window_observation,PhaseVision
        from .images import verify_jpeg
        from .attempt_timing import profile_stage
        from .scheduler import AttemptFailure
        with profile_stage("preparation"):
            PhaseVision._check_fence(reference,config,fence)
            if verify_jpeg(obs.data)!=obs or not self.is_supported(config):
                raise AttemptFailure("configuration_review_required",retryable=False)
            if pipeline_input is None:result,aligned,_=align_window_observation(reference,obs,config)
            else:result,aligned,_=align_window_observation(reference,obs,config,
                on_oriented=lambda image:pipeline_input.update(oriented=image))
        base={"sequence":sequence,"capture_digest":obs.digest}
        if not result.accepted or aligned is None:
            return {**base,"reason":"alignment_failed","wheels":[]},None,result.reason
        with profile_stage("recognition"):
            pixels=input_pixels(aligned,config)
            wheels=self.worker.infer(pixels,deadline)
            if pipeline_input is not None:pipeline_input.update(rgb=pixels)
        return {**base,"reason":"complete" if all(w["candidate"] is not None for w in wheels) else "incomplete",
                "wheels":[{"exponent":r["exponent"],**w} for r,w in zip(config["digits"],wheels)]},aligned,result.reason


def configured_primary():
    # Fixed local package and explicit operator opt-in, never selected by HTTP.
    if (os.environ.get(PRIMARY_ENV)!="1" or os.environ.get("WMR_V3_SHADOW_MODEL")!="r3"
            or os.environ.get("WMR_V3_SHADOW_THRESHOLD_PPM")!="850000"
            or os.environ.get("WMR_V3_SHADOW_PROFILE")!=TARGET_6_7_PROFILE):return None
    mode=os.environ.get(MODE_ENV,"single")
    if mode not in ("single","dual"):return None
    policy_id=R3_SINGLE_POLICY_ID if mode=="single" else R3_PRIMARY_POLICY_ID
    try:
        spec=load_spec(PACKAGE_DIR,os.environ.get("WMR_V3_SHADOW_MANIFEST_SHA256",""))
        identity=approved_r3_identity(spec,policy_id)
        if identity is None:return None
        worker=R3Worker(spec,load_artifacts(PACKAGE_DIR,spec),threshold_ppm=850000,profile=TARGET_6_7_PROFILE)
        return R3PrimaryVision(spec,identity,worker)
    except Exception:return None
