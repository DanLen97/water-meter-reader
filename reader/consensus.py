"""Pure, fail-closed native meter reading acceptance. No persistence or I/O.

All volumes are integer millilitres, times integer UTC milliseconds, and
quality scores integer parts-per-million supplied by an independently verified
recognition adapter. This module does not interpret images or publish anything.
"""
from dataclasses import dataclass
from enum import StrEnum
from typing import Literal

from .volume import MAX_VOLUME_ML
from .operational_identity import V2_OPERATIONAL_POLICY,V2_CONTEXT_POLICY,V2_LAST_CENTER_POLICY,V2_ROLLER_POLICY,V2_BOOTSTRAP_POLICY,R3_PRIMARY_POLICY_IDS,R3_PRIMARY_THRESHOLDS
from .physics_context import bound_proof
from .last_center import bound_proof as bound_last_center_proof
from .roller_corroboration import bound_proof as bound_roller_proof
from .manual_bootstrap import bound_proof as bound_bootstrap_proof

_MS_PER_HOUR = 3_600_000
_PPM_MAX = 1_000_000


def _int_between(value: object, lower: int, upper: int) -> bool:
    return type(value) is int and lower <= value <= upper


def _identity(value: object) -> bool:
    return isinstance(value, str) and 1 <= len(value) <= 256 and bool(value.strip())


class Status(StrEnum):
    ACCEPTED = "accepted"
    REJECTED = "rejected"
    CORROBORATION_REQUIRED = "corroboration_required"


class Reason(StrEnum):
    COHERENT = "coherent_complete_burst"
    MANUAL_BOOTSTRAP = "manual_bootstrap_burst"
    ROLLER_CORROBORATED = "roller_corroborated_burst"
    BASELINE_REQUIRED = "manual_baseline_required"
    INVALID_BASELINE = "invalid_baseline"
    CONFIGURATION_CHANGED = "configuration_changed"
    CLOCK_UNVERIFIED = "clock_unverified"
    INVALID_ATTEMPT = "invalid_attempt"
    INCOMPLETE_BURST = "incomplete_burst"
    CAPTURE_IDENTITY = "wrong_capture_identity"
    INVALID_CAPTURE = "invalid_capture_metadata"
    REPLAY = "replayed_capture"
    NONMONOTONIC_CAPTURE = "nonmonotonic_capture"
    CAPTURES_TOO_CLOSE = "captures_too_close"
    BURST_TOO_LONG = "burst_too_long"
    STALE_CAPTURE = "stale_capture"
    ALIGNMENT = "uncertain_alignment"
    CARRY = "uncertain_carry"
    REGIONS = "missing_duplicate_or_foreign_region"
    REGION_UNRESOLVED = "unresolved_region"
    REGION_SIGNIFICANCE = "invalid_region_contribution"
    REGION_CONFIDENCE = "insufficient_region_confidence"
    BURST_DISAGREEMENT = "burst_reading_disagreement"
    BACKWARD = "backward_without_capacity"
    FLOW = "max_flow_exceeded"
    ROLLOVER = "unwitnessed_or_false_rollover"
    MULTIPLE_WRAPS = "ambiguous_unobserved_wrap_count"
    OVERFLOW = "cumulative_overflow"
    R3_CORROBORATION = "r3_requires_second_burst"
    LONG_GAP = "long_gap_requires_corroboration"
    LONG_GAP_WRAP = "long_gap_wrap_requires_separate_proof"


@dataclass(frozen=True, slots=True)
class Region:
    id: str
    weight_ml: int
    kind: Literal["roller", "dial"]


@dataclass(frozen=True, slots=True)
class Layout:
    calibration_revision: str
    resolution_ml: int
    regions: tuple[Region, ...]
    capacity_ml: int | None = None

    def __post_init__(self) -> None:
        if not _identity(self.calibration_revision) or not _int_between(self.resolution_ml, 1, MAX_VOLUME_ML):
            raise ValueError("Invalid calibration identity or resolution")
        if not isinstance(self.regions, tuple) or not 1 <= len(self.regions) <= 18:
            raise ValueError("Invalid number of configured regions")
        if any(not isinstance(region, Region) or not _identity(region.id) or
               not _int_between(region.weight_ml, 1, MAX_VOLUME_ML) or region.kind not in ("roller", "dial")
               for region in self.regions):
            raise ValueError("Invalid region")
        if len({region.id for region in self.regions}) != len(self.regions) or sum(region.kind == "dial" for region in self.regions) > 4:
            raise ValueError("Duplicate region or more than four configured dials")
        weights = [self.resolution_ml * 10**i for i in range(len(self.regions))]
        if sorted(region.weight_ml for region in self.regions) != weights or self.maximum_raw_ml > MAX_VOLUME_ML:
            raise ValueError("Unsupported overlapping, missing or overflowing decimal significance")
        if self.capacity_ml is not None and (not _int_between(self.capacity_ml, 1, MAX_VOLUME_ML) or self.capacity_ml != self.maximum_raw_ml + self.resolution_ml):
            raise ValueError("Configured capacity must equal the verified display wrap boundary")

    @property
    def maximum_raw_ml(self) -> int:
        return 9 * sum(region.weight_ml for region in self.regions)


@dataclass(frozen=True, slots=True)
class RegionEvidence:
    """One resolved component contribution, never an inferred missing digit.

    A roller adapter multiplies a settled digit by its configured weight; a
    dial adapter supplies a resolved exact contribution. All uncertain statuses
    or contributions not representing a permitted decimal place are rejected.
    """
    region_id: str
    contribution_ml: int | None
    confidence_ppm: int | None
    status: str
    # The pinned V2 policy uses a raw model score, not calibrated confidence.
    raw_score_ppm: int | None = None


@dataclass(frozen=True, slots=True)
class Frame:
    meter_id: str
    calibration_revision: str
    acquisition_revision: str
    capture_id: str
    capture_sequence: int
    observed_at_ms: int
    regions: tuple[RegionEvidence, ...]
    alignment_ppm: int | None
    carry_coherent: bool
    wrap_side: Literal["before", "after"] | None = None
    # Boolean outcome of the reviewed static registration gate, not a score.
    registration_gate: bool = False


@dataclass(frozen=True, slots=True)
class Attempt:
    frames: tuple[Frame, ...]
    started_at_ms: int
    completed_at_ms: int
    clock_verified: bool


@dataclass(frozen=True, slots=True)
class Confirmed:
    """Prior explicit manual baseline or durable accepted reading."""
    raw_ml: int
    total_ml: int
    observed_at_ms: int


@dataclass(frozen=True, slots=True)
class Watermark:
    """Last consumed trusted capture sequence and timestamp (not volume)."""
    sequence: int = 0
    observed_at_ms: int = -1


@dataclass(frozen=True, slots=True)
class Snapshot:
    meter_id: str
    calibration_revision: str
    acquisition_revision: str
    confirmed: Confirmed | None
    watermark: Watermark = Watermark()


@dataclass(frozen=True, slots=True)
class Policy:
    max_ml_per_hour: int
    frame_count: int
    min_confidence_ppm: int
    min_alignment_ppm: int
    min_spacing_ms: int
    max_burst_span_ms: int
    max_capture_age_ms: int
    long_gap_ms: int
    substantial_jump_ml: int
    corroboration_window_ms: int
    wrap_window_ml: int
    adapter_policy_id: str | None = None

    def __post_init__(self) -> None:
        for value in (self.max_ml_per_hour, self.min_spacing_ms, self.max_burst_span_ms,
                      self.max_capture_age_ms, self.long_gap_ms, self.substantial_jump_ml,
                      self.corroboration_window_ms, self.wrap_window_ml):
            if not _int_between(value, 1, MAX_VOLUME_ML):
                raise ValueError("Policy requires positive integral limits")
        if not _int_between(self.frame_count, 2, 20):
            raise ValueError("Require between 2 and 20 independent captures")
        if not all(_int_between(value, 1, _PPM_MAX) for value in (self.min_confidence_ppm, self.min_alignment_ppm)):
            raise ValueError("Policy requires explicit positive quality thresholds")
        if self.min_spacing_ms * (self.frame_count - 1) > self.max_burst_span_ms:
            raise ValueError("Burst timing policy cannot permit the required captures")
        if self.adapter_policy_id not in (None, V2_OPERATIONAL_POLICY.policy_id, V2_CONTEXT_POLICY.policy_id,V2_LAST_CENTER_POLICY.policy_id,V2_ROLLER_POLICY.policy_id,V2_BOOTSTRAP_POLICY.policy_id,*R3_PRIMARY_POLICY_IDS):
            raise ValueError("Unknown operational evidence policy")


@dataclass(frozen=True, slots=True)
class CompleteCandidate:
    """One coherent frame for diagnostics; never an accepted measurement."""
    raw_ml: int
    capture_id: str
    capture_sequence: int
    observed_at_ms: int
    minimum_confidence_ppm: int | None
    alignment_ppm: int | None
    minimum_raw_score_ppm: int | None = None
    registration_gate: bool = False


@dataclass(frozen=True, slots=True)
class AcceptedReading:
    meter_id: str
    calibration_revision: str
    acquisition_revision: str
    raw_ml: int
    total_ml: int
    observed_at_ms: int
    capture_id: str
    capture_sequence: int

    @property
    def as_confirmed(self) -> Confirmed:
        return Confirmed(self.raw_ml, self.total_ml, self.observed_at_ms)


@dataclass(frozen=True, slots=True)
class Provisional:
    """A complete but nonaccepted burst; never a measurement or new baseline."""
    snapshot: Snapshot
    layout: Layout
    policy: Policy
    last: Confirmed
    watermark: Watermark
    capture_ids: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Decision:
    status: Status
    reason: Reason
    watermark: Watermark
    accepted: AcceptedReading | None = None
    provisional: Provisional | None = None
    candidates: tuple[CompleteCandidate, ...] = ()


def _valid_observed_time(value: object) -> bool:
    return _int_between(value, 0, MAX_VOLUME_ML)


def _compose_frame(layout: Layout, frame: Frame, policy: Policy, assisted_places=()) -> CompleteCandidate | Reason:
    operational = policy.adapter_policy_id in (V2_OPERATIONAL_POLICY.policy_id,V2_CONTEXT_POLICY.policy_id,V2_LAST_CENTER_POLICY.policy_id,V2_ROLLER_POLICY.policy_id,*R3_PRIMARY_POLICY_IDS)
    if operational:
        # Narrow static raw-digit contract: no dials, guessed carry, wrap,
        # calibrated alignment score or calibrated digit confidence. Static
        # registration must pass its gate and agreement is checked over the
        # entire independent burst, not by manufacturing a phase assertion.
        if (len(layout.regions) != 8 or any(r.kind != "roller" for r in layout.regions)
                or any(a.weight_ml != b.weight_ml * 10 for a,b in zip(layout.regions,layout.regions[1:]))):
            return Reason.REGIONS
        if frame.registration_gate is not True or frame.alignment_ppm is not None:
            return Reason.ALIGNMENT
        if frame.carry_coherent is not False or frame.wrap_side is not None:
            return Reason.CARRY
    else:
        if frame.registration_gate is not False or not _int_between(frame.alignment_ppm, policy.min_alignment_ppm, _PPM_MAX):
            return Reason.ALIGNMENT
        if frame.carry_coherent is not True or frame.wrap_side not in (None, "before", "after"):
            return Reason.CARRY
    if not isinstance(frame.regions, tuple) or len(frame.regions) != len(layout.regions) or any(
            not isinstance(part, RegionEvidence) or not _identity(part.region_id) for part in frame.regions):
        return Reason.REGIONS
    by_id = {part.region_id: part for part in frame.regions}
    if len(by_id) != len(frame.regions) or set(by_id) != {region.id for region in layout.regions}:
        return Reason.REGIONS
    total = 0
    for place,region in enumerate(layout.regions):
        evidence = by_id[region.id]
        if evidence.status != "resolved" or evidence.contribution_ml is None:
            return Reason.REGION_UNRESOLVED
        if not _int_between(evidence.contribution_ml, 0, 9 * region.weight_ml) or evidence.contribution_ml % region.weight_ml:
            return Reason.REGION_SIGNIFICANCE
        if operational:
            minimum=(R3_PRIMARY_THRESHOLDS[place] if policy.adapter_policy_id in R3_PRIMARY_POLICY_IDS
                     else 500_001 if place in assisted_places else max(900_000,policy.min_confidence_ppm))
            if evidence.confidence_ppm is not None or not _int_between(evidence.raw_score_ppm, minimum, _PPM_MAX):
                return Reason.REGION_CONFIDENCE
        elif evidence.raw_score_ppm is not None or not _int_between(evidence.confidence_ppm, policy.min_confidence_ppm, _PPM_MAX):
            return Reason.REGION_CONFIDENCE
        total += evidence.contribution_ml
    if operational:
        return CompleteCandidate(total, frame.capture_id, frame.capture_sequence, frame.observed_at_ms,
                                 None, None, min(part.raw_score_ppm for part in by_id.values()), True)
    return CompleteCandidate(total, frame.capture_id, frame.capture_sequence, frame.observed_at_ms,
                             min(part.confidence_ppm for part in by_id.values()), frame.alignment_ppm)


def _within_flow(delta_ml: int, elapsed_ms: int, policy: Policy) -> bool:
    return 0 <= delta_ml and elapsed_ms > 0 and delta_ml * _MS_PER_HOUR <= policy.max_ml_per_hour * elapsed_ms


def _valid_confirmed(prior: Confirmed, layout: Layout) -> bool:
    return (isinstance(prior, Confirmed) and _int_between(prior.raw_ml, 0, layout.maximum_raw_ml)
            and prior.raw_ml % layout.resolution_ml == 0
            and _int_between(prior.total_ml, 0, MAX_VOLUME_ML)
            and _valid_observed_time(prior.observed_at_ms))


def _check_capture_envelope(snapshot: Snapshot, prior: Confirmed, attempt: Attempt, policy: Policy) -> tuple[Watermark, Reason | None]:
    """Consume only acquisition identities bound to this meter and attempt.

    Invalid/foreign timestamps or identifiers must not poison future attempts.
    Well-formed captures are consumed even if their image evidence fails.
    """
    old = snapshot.watermark
    if attempt.clock_verified is not True:
        return old, Reason.CLOCK_UNVERIFIED
    if (not _valid_observed_time(attempt.started_at_ms) or not _valid_observed_time(attempt.completed_at_ms)
            or attempt.completed_at_ms < attempt.started_at_ms or not isinstance(attempt.frames, tuple)
            or len(attempt.frames) > 20):
        return old, Reason.INVALID_ATTEMPT
    bound = [frame for frame in attempt.frames if isinstance(frame, Frame)
             and frame.meter_id == snapshot.meter_id and frame.calibration_revision == snapshot.calibration_revision
             and frame.acquisition_revision == snapshot.acquisition_revision]
    valid = [frame for frame in bound if _identity(frame.capture_id)
             and _int_between(frame.capture_sequence, 1, MAX_VOLUME_ML)
             and _valid_observed_time(frame.observed_at_ms)
             and attempt.started_at_ms <= frame.observed_at_ms <= attempt.completed_at_ms]
    watermark = Watermark(max([old.sequence, *(frame.capture_sequence for frame in valid)]),
                          max([old.observed_at_ms, *(frame.observed_at_ms for frame in valid)]))
    if len(attempt.frames) != policy.frame_count:
        return watermark, Reason.INCOMPLETE_BURST
    if len(bound) != len(attempt.frames):
        return watermark, Reason.CAPTURE_IDENTITY
    if len(valid) != len(attempt.frames):
        return watermark, Reason.INVALID_CAPTURE
    if (len({frame.capture_id for frame in valid}) != len(valid) or any(
            frame.capture_sequence <= old.sequence or frame.observed_at_ms <= old.observed_at_ms
            or frame.observed_at_ms <= prior.observed_at_ms for frame in valid)):
        return watermark, Reason.REPLAY
    if any(a.capture_sequence >= b.capture_sequence or a.observed_at_ms >= b.observed_at_ms for a,b in zip(valid,valid[1:])):
        return watermark, Reason.NONMONOTONIC_CAPTURE
    if any(b.observed_at_ms-a.observed_at_ms < policy.min_spacing_ms for a,b in zip(valid,valid[1:])):
        return watermark, Reason.CAPTURES_TOO_CLOSE
    if valid[-1].observed_at_ms-valid[0].observed_at_ms > policy.max_burst_span_ms:
        return watermark, Reason.BURST_TOO_LONG
    if attempt.completed_at_ms-valid[-1].observed_at_ms > policy.max_capture_age_ms:
        return watermark, Reason.STALE_CAPTURE
    return watermark, None


def _same_provisional_context(provisional: Provisional | None, snapshot: Snapshot, layout: Layout, policy: Policy) -> bool:
    if not isinstance(provisional, Provisional) or provisional.layout != layout or provisional.policy != policy:
        return False
    old = provisional.snapshot
    return (isinstance(old, Snapshot) and old.meter_id == snapshot.meter_id
            and old.calibration_revision == snapshot.calibration_revision
            and old.acquisition_revision == snapshot.acquisition_revision
            and old.confirmed == snapshot.confirmed and provisional.watermark == snapshot.watermark
            and isinstance(provisional.capture_ids, tuple) and len(provisional.capture_ids) == policy.frame_count
            and all(_identity(value) for value in provisional.capture_ids)
            and len(set(provisional.capture_ids)) == len(provisional.capture_ids))


def _corroborates(provisional: Provisional | None, snapshot: Snapshot, layout: Layout,
                  policy: Policy, first: Confirmed, first_seq: int) -> bool:
    if not _same_provisional_context(provisional, snapshot, layout, policy):
        return False
    prior = snapshot.confirmed
    previous = provisional.last
    if (not _valid_confirmed(previous, layout) or previous.observed_at_ms <= prior.observed_at_ms
            or previous.raw_ml < prior.raw_ml or previous.total_ml-prior.total_ml != previous.raw_ml-prior.raw_ml
            or not _within_flow(previous.total_ml-prior.total_ml, previous.observed_at_ms-prior.observed_at_ms, policy)
            or previous.observed_at_ms-prior.observed_at_ms < policy.long_gap_ms
            or previous.total_ml-prior.total_ml < policy.substantial_jump_ml
            or previous.observed_at_ms != provisional.watermark.observed_at_ms
            or first_seq <= provisional.watermark.sequence):
        return False
    elapsed = first.observed_at_ms - previous.observed_at_ms
    return (0 < elapsed <= policy.corroboration_window_ms
            and _within_flow(first.total_ml-previous.total_ml, elapsed, policy))


def evaluate_burst(snapshot: Snapshot, layout: Layout, attempt: Attempt, policy: Policy,
                   provisional: Provisional | None = None, *, physics_context=None,last_center_context=None,roller_context=None,bootstrap_context=None) -> Decision:
    """Evaluate complete coherent captures against the prior confirmed value.

    The acquisition seam supplies fresh, independently captured IDs/timestamps.
    `clock_verified` must reflect trustworthy elapsed-time continuity (not simply
    that a wall-clock integer exists). Returns no measurement on rejection.
    Caller must atomically CAS the accepted event and capture watermark.
    """
    watermark = snapshot.watermark
    candidates: list[CompleteCandidate] = []
    def reject(reason: Reason) -> Decision:
        return Decision(Status.REJECTED, reason, watermark, candidates=tuple(candidates))
    prior = snapshot.confirmed
    if (not all(_identity(value) for value in (snapshot.meter_id, snapshot.calibration_revision, snapshot.acquisition_revision))
            or snapshot.calibration_revision != layout.calibration_revision):
        return reject(Reason.CONFIGURATION_CHANGED)
    if prior is None:
        return reject(Reason.BASELINE_REQUIRED)
    if (not _valid_confirmed(prior, layout) or not isinstance(watermark, Watermark)
            or not _int_between(watermark.sequence, 0, MAX_VOLUME_ML)
            or not _int_between(watermark.observed_at_ms, -1, MAX_VOLUME_ML)
            or (watermark.sequence == 0) != (watermark.observed_at_ms == -1)):
        return reject(Reason.INVALID_BASELINE)
    watermark, capture_error = _check_capture_envelope(snapshot, prior, attempt, policy)
    if capture_error is not None:
        return reject(capture_error)
    if _same_provisional_context(provisional, snapshot, layout, policy) and any(
            frame.capture_id in provisional.capture_ids for frame in attempt.frames):
        return reject(Reason.REPLAY)
    if policy.adapter_policy_id==V2_BOOTSTRAP_POLICY.policy_id:
        if physics_context is not None or last_center_context is not None or roller_context is not None or provisional is not None:
            return reject(Reason.REGION_UNRESOLVED)
        proof=bound_bootstrap_proof(bootstrap_context,snapshot,layout,attempt,policy)
        if proof is None:return reject(Reason.REGION_UNRESOLVED)
        frame=attempt.frames[proof.observation_index]
        accepted=AcceptedReading(snapshot.meter_id,snapshot.calibration_revision,snapshot.acquisition_revision,
            proof.raw_ml,proof.raw_ml,frame.observed_at_ms,frame.capture_id,frame.capture_sequence)
        return Decision(Status.ACCEPTED,Reason.MANUAL_BOOTSTRAP,watermark,accepted)
    if bootstrap_context is not None:return reject(Reason.REGION_UNRESOLVED)
    if policy.adapter_policy_id==V2_ROLLER_POLICY.policy_id:
        if physics_context is not None or last_center_context is not None or provisional is not None:
            return reject(Reason.REGION_UNRESOLVED)
        proof=bound_roller_proof(roller_context,snapshot,layout,attempt,policy)
        if proof is None:return reject(Reason.REGION_UNRESOLVED)
        frame=attempt.frames[proof.observation_index]
        delta=proof.raw_ml-prior.raw_ml
        if not _within_flow(delta,frame.observed_at_ms-prior.observed_at_ms,policy):
            return reject(Reason.BACKWARD if delta<0 else Reason.FLOW)
        if prior.total_ml+delta>MAX_VOLUME_ML:return reject(Reason.OVERFLOW)
        # No complete optical candidate: accepted timestamp is the actual
        # last-wheel capture, with separately observed invariant places.
        accepted=AcceptedReading(snapshot.meter_id,snapshot.calibration_revision,snapshot.acquisition_revision,
            proof.raw_ml,prior.total_ml+delta,frame.observed_at_ms,frame.capture_id,frame.capture_sequence)
        return Decision(Status.ACCEPTED,Reason.ROLLER_CORROBORATED,watermark,accepted)
    if roller_context is not None:return reject(Reason.REGION_UNRESOLVED)
    if policy.adapter_policy_id==V2_LAST_CENTER_POLICY.policy_id:
        if physics_context is not None or provisional is not None:return reject(Reason.REGION_UNRESOLVED)
        partial=bound_last_center_proof(last_center_context,snapshot,layout,attempt,policy)
        if partial is None:return reject(Reason.REGION_UNRESOLVED)
        # One actual complete frame only; the partial image proves its prefix,
        # not a raw reading. The native envelope has consumed BOTH captures.
        frame=attempt.frames[partial.complete_index]
        candidate=_compose_frame(layout,frame,policy)
        if isinstance(candidate,Reason):return reject(candidate)
        if candidate.raw_ml!=partial.raw_ml:return reject(Reason.REGION_SIGNIFICANCE)
        candidates.append(candidate)
        delta=candidate.raw_ml-prior.raw_ml
        if not _within_flow(delta,frame.observed_at_ms-prior.observed_at_ms,policy):
            return reject(Reason.BACKWARD if delta<0 else Reason.FLOW)
        if prior.total_ml+delta>MAX_VOLUME_ML:return reject(Reason.OVERFLOW)
        accepted=AcceptedReading(snapshot.meter_id,snapshot.calibration_revision,snapshot.acquisition_revision,
            candidate.raw_ml,prior.total_ml+delta,frame.observed_at_ms,frame.capture_id,frame.capture_sequence)
        return Decision(Status.ACCEPTED,Reason.COHERENT,watermark,accepted,candidates=tuple(candidates))
    if last_center_context is not None:return reject(Reason.REGION_UNRESOLVED)
    proof=None
    if policy.adapter_policy_id==V2_CONTEXT_POLICY.policy_id:
        proof=bound_proof(physics_context,snapshot,layout,attempt,policy)
        if proof is None:return reject(Reason.REGION_CONFIDENCE)
    elif physics_context is not None:return reject(Reason.REGION_CONFIDENCE)
    for index,frame in enumerate(attempt.frames):
        candidate = _compose_frame(layout, frame, policy,proof.frames[index].assisted_places if proof else ())
        if isinstance(candidate, Reason):
            return reject(candidate)
        candidates.append(candidate)
    if policy.adapter_policy_id in (V2_OPERATIONAL_POLICY.policy_id,V2_CONTEXT_POLICY.policy_id,*R3_PRIMARY_POLICY_IDS) and len({c.raw_ml for c in candidates}) != 1:
        return reject(Reason.BURST_DISAGREEMENT)
    capacity = layout.capacity_ml
    elapsed = attempt.frames[-1].observed_at_ms - prior.observed_at_ms
    if capacity is not None and policy.max_ml_per_hour * elapsed >= capacity * _MS_PER_HOUR:
        # If a whole display cycle was physically possible since the last
        # confirmation, raw observations cannot establish the count of wraps.
        return reject(Reason.MULTIPLE_WRAPS)
    last = prior
    first: Confirmed | None = None
    wraps = 0
    for index, (frame, candidate) in enumerate(zip(attempt.frames, candidates)):
        raw = candidate.raw_ml
        delta = raw - last.raw_ml
        if delta < 0:
            if capacity is None:
                return reject(Reason.BACKWARD)
            if (index == 0 or wraps or 2 * policy.wrap_window_ml >= capacity
                    or attempt.frames[index-1].wrap_side != "before" or frame.wrap_side != "after"
                    or capacity-last.raw_ml > policy.wrap_window_ml or raw > policy.wrap_window_ml):
                # A previous-confirmed value plus a lower current raw value
                # alone cannot prove wraps, replacement, or carry.
                return reject(Reason.ROLLOVER)
            delta += capacity
            wraps += 1
        if not _within_flow(delta, frame.observed_at_ms-last.observed_at_ms, policy):
            return reject(Reason.FLOW)
        if last.total_ml + delta > MAX_VOLUME_ML:
            return reject(Reason.OVERFLOW)
        last = Confirmed(raw, last.total_ml + delta, frame.observed_at_ms)
        if first is None:
            first = last
    assert first is not None  # envelope requires at least two valid captures
    if elapsed >= policy.long_gap_ms and last.total_ml-prior.total_ml >= policy.substantial_jump_ml:
        if wraps:
            # This conservative contract does not silently combine distinct
            # long-gap and wrap evidence; require a separately developed proof.
            return reject(Reason.LONG_GAP_WRAP)
        if not _corroborates(provisional, snapshot, layout, policy, first, attempt.frames[0].capture_sequence):
            pending = Provisional(snapshot, layout, policy, last, watermark, tuple(candidate.capture_id for candidate in candidates))
            return Decision(Status.CORROBORATION_REQUIRED, Reason.LONG_GAP, watermark, provisional=pending, candidates=tuple(candidates))
    final = attempt.frames[-1]
    accepted = AcceptedReading(snapshot.meter_id, snapshot.calibration_revision,
                               snapshot.acquisition_revision, last.raw_ml, last.total_ml,
                               last.observed_at_ms, final.capture_id, final.capture_sequence)
    return Decision(Status.ACCEPTED, Reason.COHERENT, watermark, accepted, candidates=tuple(candidates))
