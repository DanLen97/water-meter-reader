"""Experimental, pure integer carry resolution for complete independent frames.

A qualified wheel phase is evidence for an adjacent pair, never fractional
volume. This intentionally narrow conditional mechanical contract requires
actual lower-place evidence, consistent direction/side, independent burst
corroboration and the existing exact elapsed-flow validation. It is not a
validated mechanical profile or permission to activate phase recognition,
and does not capture, persist, infer from a prior digit, or publish.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
import math
from typing import Literal

from .consensus import (
    Attempt, Decision, Frame, Layout, Policy, Provisional, Reason, RegionEvidence,
    Snapshot, Status, evaluate_burst,
)
from .wheel_phase import WheelPhaseEvidence

_MIN_PHASE_MASS = .95  # strict provider evidence; never the experimental .8
_PPM = 1_000_000


@dataclass(frozen=True, slots=True)
class WheelObservation:
    region_id: str
    evidence: WheelPhaseEvidence


@dataclass(frozen=True, slots=True)
class PhaseFrame:
    meter_id: str
    calibration_revision: str
    acquisition_revision: str
    capture_id: str
    capture_sequence: int
    observed_at_ms: int
    wheels: tuple[WheelObservation, ...]
    settled: tuple[RegionEvidence, ...]  # independent integer wheel/dial observations
    alignment_ppm: int | None


@dataclass(frozen=True, slots=True)
class PhaseAttempt:
    frames: tuple[PhaseFrame, ...]
    started_at_ms: int
    completed_at_ms: int
    clock_verified: bool


@dataclass(frozen=True, slots=True)
class PhaseResolution:
    decision: Decision
    reason: str                      # fine-grained diagnostic, not new acceptance status
    frames: tuple[Frame, ...] = ()    # only wholly resolved candidate frames, never a new baseline


@dataclass(frozen=True, slots=True)
class _Phase:
    digit: int
    pair: tuple[int,int] | None
    side: Literal["before","after"] | None
    phase_tenth: int
    quality_ppm: int


class _Abstain(ValueError):
    pass


def _integer(value, low, high):
    return type(value) is int and low<=value<=high


def _same_mass(a,b):
    return type(a) in (float,int) and math.isfinite(a) and abs(a-b)<=1e-8


def _phase(evidence:WheelPhaseEvidence,minimum_ppm:int) -> _Phase:
    """Check original finite masses; don't trust raw/experimental aliases."""
    if not isinstance(evidence,WheelPhaseEvidence) or evidence.status not in {"settled_candidate","transition_candidate"}:
        raise _Abstain("phase_unqualified")
    masses=evidence.masses
    if (not isinstance(masses,tuple) or len(masses)!=100 or any(type(v) not in (int,float)
            or not math.isfinite(v) or not 0<=v<=1 for v in masses)):
        raise _Abstain("phase_invalid_distribution")
    total=math.fsum(masses)
    if not 0<total<=1.000001 or not _same_mass(evidence.missing_mass,max(0.,1-total)):
        raise _Abstain("phase_invalid_distribution")
    top=max(range(100),key=masses.__getitem__)
    # Tied peaks are not a direction or observed settled point.
    if sum(value==masses[top] for value in masses)!=1:
        raise _Abstain("phase_side_uncertain")
    if (not _integer(evidence.phase_tenth,0,99) or not _integer(evidence.raw_phase_tenth,0,99)
            or evidence.phase_tenth!=top or evidence.raw_phase_tenth!=top):
        raise _Abstain("phase_invalid_distribution")
    threshold=max(_MIN_PHASE_MASS,minimum_ppm/_PPM)
    if evidence.status=="settled_candidate":
        digit=evidence.candidate
        if (evidence.reason!="observed_settled" or not _integer(digit,0,9)
                or evidence.adjacent is not None or top!=digit*10):
            raise _Abstain("phase_invalid_distribution")
        mass=math.fsum(masses[i] for i in ((digit*10-1)%100,digit*10,(digit*10+1)%100))
        if not _same_mass(evidence.group_mass,mass):
            raise _Abstain("phase_invalid_distribution")
        if mass<threshold or mass>1.0:
            raise _Abstain("phase_low_mass")
        return _Phase(digit,None,None,top,math.floor(mass*_PPM))
    pair=evidence.adjacent
    if (evidence.reason!="observed_adjacent_transition" or evidence.candidate is not None
            or not isinstance(pair,tuple) or len(pair)!=2 or not all(_integer(v,0,9) for v in pair)
            or pair[1]!=(pair[0]+1)%10 or not pair[0]*10+2<=top<=pair[0]*10+8):
        raise _Abstain("phase_invalid_distribution")
    first=pair[0]*10
    group=math.fsum(masses[first+2:first+9])
    if not _same_mass(evidence.group_mass,group):
        raise _Abstain("phase_invalid_distribution")
    if group<threshold or group>1.0:
        raise _Abstain("phase_low_mass")
    # A grouped 0.95 across both halves is not sufficient direction
    # evidence. Require the actual mass in one strict side itself.
    before=math.fsum(masses[first+2:first+5])
    after=math.fsum(masses[first+6:first+9])
    if top<first+5 and before>=threshold:
        return _Phase(pair[0],pair,"before",top,math.floor(before*_PPM))
    if top>first+5 and after>=threshold:
        return _Phase(pair[1],pair,"after",top,math.floor(after*_PPM))
    raise _Abstain("phase_side_uncertain")


def _frame_base(item,regions=(),*,coherent=False,side=None):
    return Frame(item.meter_id,item.calibration_revision,item.acquisition_revision,item.capture_id,
                 item.capture_sequence,item.observed_at_ms,regions,item.alignment_ppm,coherent,side)


def _resolve_frame(item:PhaseFrame,layout:Layout,policy:Policy):
    if (not isinstance(item.wheels,tuple) or not isinstance(item.settled,tuple)
            or len(item.wheels)+len(item.settled)!=len(layout.regions)
            or any(not isinstance(w,WheelObservation) or not isinstance(w.region_id,str) for w in item.wheels)
            or any(not isinstance(s,RegionEvidence) or not isinstance(s.region_id,str) for s in item.settled)):
        raise _Abstain("phase_incomplete_frame")
    phase_by_id={w.region_id:w.evidence for w in item.wheels}
    settled={s.region_id:s for s in item.settled}
    if (len(phase_by_id)!=len(item.wheels) or len(settled)!=len(item.settled)
            or set(phase_by_id)&set(settled)
            or set(phase_by_id)|set(settled)!={r.id for r in layout.regions}):
        raise _Abstain("phase_incomplete_frame")
    ordered=sorted(layout.regions,key=lambda r:r.weight_ml)
    resolved={}
    observations={}
    lower_digit=None
    for region in ordered:
        if region.id in settled:
            evidence=settled[region.id]
            if (evidence.status!="resolved" or not _integer(evidence.contribution_ml,0,9*region.weight_ml)
                    or evidence.contribution_ml%region.weight_ml
                    or not _integer(evidence.confidence_ppm,policy.min_confidence_ppm,_PPM)):
                raise _Abstain("phase_unresolved_lower_or_region")
            digit=evidence.contribution_ml//region.weight_ml
            resolved[region.id]=evidence
            observations[region.id]=_Phase(digit,None,None,digit*10,evidence.confidence_ppm)
        else:
            if region.kind!="roller":
                raise _Abstain("phase_invalid_region")
            phase=_phase(phase_by_id[region.id],policy.min_confidence_ppm)
            if phase.pair is not None:
                if lower_digit is None:
                    raise _Abstain("phase_lower_place_missing")
                # Conditional ten-place carry profile: upper wheel physically
                # changes at the lower wheel's 9->0 boundary. Never derive
                # the lower contribution from fractional wheel phase.
                if (phase.side=="before" and lower_digit!=9) or (phase.side=="after" and lower_digit!=0):
                    raise _Abstain("phase_carry_mismatch")
            digit=phase.digit
            resolved[region.id]=RegionEvidence(region.id,digit*region.weight_ml,phase.quality_ppm,"resolved")
            observations[region.id]=phase
        lower_digit=digit
    return _frame_base(item,tuple(resolved[r.id] for r in layout.regions),coherent=True),observations


def _check_independent_transition_support(observations):
    # The consensus envelope separately validates distinct capture IDs,
    # ordered sequences/timestamps and clock/spacing before any acceptance.
    for index,current in enumerate(observations):
        for region_id,phase in current.items():
            if phase.pair is None:
                continue
            peers=[other[region_id] for i,other in enumerate(observations) if i!=index]
            if not any(peer.pair==phase.pair or (peer.pair is None and peer.digit==phase.digit)
                       for peer in peers):
                raise _Abstain("phase_transition_unwitnessed")
    # When consecutive observations visibly show the same transition, reject
    # backwards optical progress even if both resolve to the same integer.
    for left,right in zip(observations,observations[1:]):
        for region_id,a in left.items():
            b=right[region_id]
            if a.pair is not None and a.pair==b.pair and b.phase_tenth<a.phase_tenth:
                raise _Abstain("phase_sequence_regressed")


def _wrap_witness(frames,observations,layout):
    if layout.capacity_ml is None:
        return frames
    highest=max(layout.regions,key=lambda r:r.weight_ml).id
    marked=list(frames)
    def raw(frame):
        return sum(region.contribution_ml for region in frame.regions)
    for i,(before,after) in enumerate(zip(frames,frames[1:])):
        if raw(after)>=raw(before):
            continue
        a,b=observations[i][highest],observations[i+1][highest]
        # Never invent wrap flags from merely decreasing raw values. Both
        # sides of the actual highest 9->0 transition must be observed.
        if a.pair==(9,0) and b.pair==(9,0) and a.side=="before" and b.side=="after":
            marked[i]=replace(marked[i],wrap_side="before")
            marked[i+1]=replace(marked[i+1],wrap_side="after")
    return tuple(marked)


def resolve_phase_burst(snapshot:Snapshot,layout:Layout,attempt:PhaseAttempt,policy:Policy,
                        provisional:Provisional|None=None) -> PhaseResolution:
    """Compose only complete observed integer regions, then use consensus.

    Failed phase resolution still consumes only trusted acquisition envelope
    evidence through evaluate_burst. It cannot change the confirmed value.
    Independent physical-model qualification (including actual aligned
    context, phase direction and confidence) is required before runtime use.
    """
    if (not isinstance(attempt,PhaseAttempt) or not isinstance(attempt.frames,tuple)
            or len(attempt.frames)>20 or any(not isinstance(frame,PhaseFrame) for frame in attempt.frames)):
        decision=Decision(Status.REJECTED,Reason.INVALID_ATTEMPT,snapshot.watermark)
        return PhaseResolution(decision,decision.reason.value)
    # First reject identity/clock/replay envelope using the existing seam.
    # An otherwise valid envelope reaches CARRY because these are placeholders.
    placeholder=Attempt(tuple(_frame_base(f) for f in attempt.frames),attempt.started_at_ms,
                        attempt.completed_at_ms,attempt.clock_verified)
    envelope=evaluate_burst(snapshot,layout,placeholder,policy,provisional)
    if envelope.reason!=Reason.CARRY:
        return PhaseResolution(envelope,envelope.reason.value)
    try:
        pairs=tuple(_resolve_frame(f,layout,policy) for f in attempt.frames)
        frames=tuple(pair[0] for pair in pairs)
        observations=tuple(pair[1] for pair in pairs)
        _check_independent_transition_support(observations)
        frames=_wrap_witness(frames,observations,layout)
    except _Abstain as exc:
        return PhaseResolution(envelope,str(exc))
    verified=Attempt(frames,attempt.started_at_ms,attempt.completed_at_ms,attempt.clock_verified)
    decision=evaluate_burst(snapshot,layout,verified,policy,provisional)
    return PhaseResolution(decision,decision.reason.value,frames)
