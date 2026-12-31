"""Pure proof of a conservative observed invariant digit exception.

This does not accept or publish readings. Trusted adapter and durable writer
independently bind evidence to actual acquisition and accepted history.
"""
from dataclasses import dataclass, asdict
import json

BASE_POLICY = "own-window-rollover-v2-static-burst-v1"
CONTEXT_POLICY = "own-window-rollover-v2-static-burst-physics-context-v1"
MS_PER_HOUR = 3_600_000
MAX_ML = 2**63 - 1
NORMAL_PPM = 900_000
CONTEXT_MIN_EXCLUSIVE_PPM = 500_000
PRESENCE_PPM = 750_000


@dataclass(frozen=True)
class Identity:
    meter: str
    source: str
    calibration: str
    acquisition: str
    manual_event: str
    configuration: str


@dataclass(frozen=True)
class Prior:
    identity: Identity
    observation_id: str
    raw_ml: int
    total_ml: int
    time_ms: int
    sequence: int
    policy_id: str
    digests: tuple[str, ...]
    monotonic_ms: int | None = None


@dataclass(frozen=True)
class Limits:
    resolution_ml: int
    max_ml_per_hour: int
    frame_count: int
    min_spacing_ms: int
    max_span_ms: int
    max_age_ms: int
    long_gap_ms: int
    capacity_ml: int | None


@dataclass(frozen=True)
class Digit:
    place: int  # physical left-to-right index; place 0 most significant
    raw_class: int  # original unique visible argmax, unknown is not 0-9
    raw_score_ppm: int  # floor of unmodified normalized model output
    presence_ppm: int
    center_index: int
    center_count: int


@dataclass(frozen=True)
class Capture:
    identity: Identity
    capture_id: str
    sequence: int
    time_ms: int
    digest: str
    registered: bool
    digits: tuple[Digit, ...]
    monotonic_ms: int | None = None


@dataclass(frozen=True)
class Context:
    identity: Identity
    latest: Prior  # actual latest committed reading, NOT arbitrary candidate
    anchor: Prior  # latest independently qualified, unassisted accepted reading
    watermark_sequence: int
    watermark_time_ms: int
    limits: Limits
    clock_verified: bool
    started_ms: int
    completed_ms: int
    frames: tuple[Capture, ...]
    clock_session: str


@dataclass(frozen=True)
class FrameProof:
    capture_id: str
    sequence: int
    time_ms: int
    digest: str
    reachable_ml: tuple[int, int]
    invariant_places: tuple[int, ...]
    assisted_places: tuple[int, ...]
    raw_classes: tuple[int, ...]
    raw_scores_ppm: tuple[int, ...]
    presence_ppm: tuple[int, ...]
    center_indices: tuple[int, ...]


@dataclass(frozen=True)
class ContextProof:
    policy_id: str
    identity: Identity
    anchor_event_id: str
    latest_event_id: str
    raw_ml: int
    limits: Limits
    frames: tuple[FrameProof, ...]


def _integer(value, lo=0, hi=MAX_ML):
    return type(value) is int and lo <= value <= hi


def _identifier(value):
    return type(value) is str and 0 < len(value) <= 256 and bool(value.strip())


def _digest(value):
    return type(value) is str and len(value) == 64 and all(c in "0123456789abcdef" for c in value)


def _identity(value):
    return type(value) is Identity and all(_identifier(v) for v in vars(value).values())


def _prior(prior, identity, resolution, maximum):
    return (type(prior) is Prior and prior.identity == identity
            and _identifier(prior.observation_id) and _integer(prior.raw_ml, 0, maximum)
            and prior.raw_ml % resolution == 0 and _integer(prior.total_ml)
            and _integer(prior.time_ms) and _integer(prior.sequence, 1) and _integer(prior.monotonic_ms)
            and prior.policy_id in (BASE_POLICY, CONTEXT_POLICY)
            and type(prior.digests) is tuple and 2 <= len(prior.digests) <= 10
            and all(_digest(d) for d in prior.digests)
            and len(set(prior.digests)) == len(prior.digests))


def context_proof(context: Context) -> ContextProof | None:
    """Return a contextual *proposal* only for a complete qualifying burst.

    The caller must still execute the actual native acceptance and durable
    replay/CAS/lease checks. No proof is emitted for ordinary >=.9 decisions.
    """
    if type(context) is not Context or not _identity(context.identity) or not _identifier(context.clock_session):
        return None
    limits = context.limits
    if (type(limits) is not Limits or not _integer(limits.resolution_ml, 1)
            or not _integer(limits.max_ml_per_hour, 1)
            or not _integer(limits.frame_count, 2, 10)
            or not all(_integer(v, 1) for v in (limits.min_spacing_ms, limits.max_span_ms,
                       limits.max_age_ms, limits.long_gap_ms))
            or limits.min_spacing_ms * (limits.frame_count-1) > limits.max_span_ms
            or limits.capacity_ml is not None):
        return None
    resolution = limits.resolution_ml
    maximum = resolution * 99_999_999
    if maximum > MAX_ML:
        return None
    latest, anchor = context.latest, context.anchor
    if not (_prior(latest, context.identity, resolution, maximum) and
            _prior(anchor, context.identity, resolution, maximum)):
        return None
    if (anchor.policy_id != BASE_POLICY
            or anchor.sequence > latest.sequence or anchor.time_ms > latest.time_ms
            or anchor.monotonic_ms>latest.monotonic_ms
            or anchor.raw_ml > latest.raw_ml
            or anchor.total_ml + (latest.raw_ml-anchor.raw_ml) != latest.total_ml
            or (latest.raw_ml-anchor.raw_ml)*MS_PER_HOUR >
                limits.max_ml_per_hour*(latest.time_ms-anchor.time_ms)
            or (anchor == latest) != (anchor.sequence == latest.sequence)
            or (anchor == latest) != (anchor.observation_id == latest.observation_id)
            or (anchor != latest and (anchor.time_ms >= latest.time_ms or anchor.monotonic_ms>=latest.monotonic_ms))
            or (latest.policy_id == BASE_POLICY and anchor != latest)):
        return None
    if (context.clock_verified is not True
            or not _integer(context.watermark_sequence, latest.sequence)
            or not _integer(context.watermark_time_ms, latest.time_ms)
            or not _integer(context.started_ms, context.watermark_time_ms)
            or not _integer(context.completed_ms, context.started_ms)
            or type(context.frames) is not tuple or len(context.frames) != limits.frame_count):
        return None
    ids, digests = set(), set(anchor.digests + latest.digests)
    previous_sequence, previous_time = context.watermark_sequence, context.watermark_time_ms
    previous_raw, previous_raw_time = latest.raw_ml, latest.time_ms
    previous_mono=latest.monotonic_ms
    proof = []
    raw = None
    for frame in context.frames:
        if (type(frame) is not Capture or frame.identity != context.identity
                or not _identifier(frame.capture_id) or frame.capture_id in ids
                or not _digest(frame.digest) or frame.digest in digests
                or frame.registered is not True
                or not _integer(frame.sequence, previous_sequence+1)
                or not _integer(frame.monotonic_ms,previous_mono+1)
                or not _integer(frame.time_ms, max(previous_time+1, context.started_ms), context.completed_ms)
                or context.completed_ms-frame.time_ms > limits.max_age_ms
                or max(frame.time_ms-anchor.time_ms,frame.monotonic_ms-anchor.monotonic_ms+1) >= limits.long_gap_ms
                or (proof and (frame.time_ms-previous_time < limits.min_spacing_ms or frame.monotonic_ms-previous_mono < limits.min_spacing_ms))
                or (proof and (frame.time_ms-proof[0].time_ms > limits.max_span_ms or frame.monotonic_ms-context.frames[0].monotonic_ms > limits.max_span_ms))
                or type(frame.digits) is not tuple or len(frame.digits) != 8):
            return None
        # The inclusive raw interval uses the existing exact integer inequality.
        # Reject if crossing the display boundary is physically possible; do not
        # clip the bound and accidentally assert invariance across a reset/wrap.
        elapsed_upper=max(frame.time_ms-anchor.time_ms,frame.monotonic_ms-anchor.monotonic_ms+1)
        upper = (anchor.raw_ml + limits.max_ml_per_hour * elapsed_upper // MS_PER_HOUR
                 + resolution)  # full display resolution for quantization uncertainty
        if upper >= maximum + resolution:
            return None
        upper = upper // resolution * resolution
        invariant = tuple(i for i in range(8)
                          if anchor.raw_ml // (resolution*10**(7-i)) ==
                          upper // (resolution*10**(7-i)))
        seen, centers, scores, classes, presence, assisted = set(), [], [], [], [], []
        for i, digit in enumerate(frame.digits):
            if (type(digit) is not Digit or not _integer(digit.place, i, i)
                    or not _integer(digit.raw_class, 0, 9)
                    or not _integer(digit.raw_score_ppm, 0, 1_000_000)
                    or not _integer(digit.presence_ppm, PRESENCE_PPM, 1_000_000)
                    or not _integer(digit.center_index, 0, 95)
                    or not _integer(digit.center_count, 8, 8)
                    or digit.center_index in seen):
                return None
            expected = anchor.raw_ml // (resolution*10**(7-i)) % 10
            if digit.raw_score_ppm < NORMAL_PPM:
                if (digit.raw_score_ppm <= CONTEXT_MIN_EXCLUSIVE_PPM
                        or i not in invariant or digit.raw_class != expected):
                    return None
                assisted.append(i)
            # Even high-confidence contradictory optical evidence is not fixed.
            if i in invariant and digit.raw_class != expected:
                return None
            seen.add(digit.center_index)
            centers.append(digit.center_index)
            classes.append(digit.raw_class)
            scores.append(digit.raw_score_ppm)
            presence.append(digit.presence_ppm)
        candidate = sum(n*resolution*10**(7-i) for i, n in enumerate(classes))
        if (not anchor.raw_ml <= candidate <= upper or
                (raw is not None and candidate != raw)
                or candidate < previous_raw
                or (candidate-previous_raw)*MS_PER_HOUR > limits.max_ml_per_hour*(frame.time_ms-previous_raw_time)
                or latest.total_ml + candidate-latest.raw_ml > MAX_ML):
            return None
        raw = candidate
        proof.append(FrameProof(frame.capture_id, frame.sequence, frame.time_ms, frame.digest,
                                (anchor.raw_ml, upper), invariant, tuple(assisted), tuple(classes),
                                tuple(scores), tuple(presence), tuple(centers)))
        ids.add(frame.capture_id)
        digests.add(frame.digest)
        previous_sequence, previous_time = frame.sequence, frame.time_ms
        previous_raw, previous_raw_time = candidate, frame.time_ms
        previous_mono=frame.monotonic_ms
    if not any(frame.assisted_places for frame in proof):
        return None
    return ContextProof(CONTEXT_POLICY, context.identity, anchor.observation_id,
                        latest.observation_id, raw, limits, tuple(proof))


# Fixed limits shared by the native reviewed policy and storage revalidation.
def operational_limits(layout, frame_count, max_flow):
    return Limits(layout.resolution_ml,max_flow,frame_count,1_000,120_000,120_000,
                  86_400_000,layout.capacity_ml)


def native_attempt(context, layout):
    """Only original observed class scores/contributions become native evidence."""
    from .consensus import Attempt, Frame, RegionEvidence
    return Attempt(tuple(Frame(f.identity.meter,f.identity.calibration,f.identity.acquisition,
        f.capture_id,f.sequence,f.time_ms,
        tuple(RegionEvidence(r.id,d.raw_class*r.weight_ml,None,"resolved",d.raw_score_ppm)
              for r,d in zip(layout.regions,f.digits)),None,False,None,f.registered)
        for f in context.frames),context.started_ms,context.completed_ms,context.clock_verified)


def bound_proof(context,snapshot,layout,attempt,policy):
    """Recompute proof; require exact native capture/evidence and policy binding."""
    proof=context_proof(context)
    if proof is None:return None
    latest=context.latest
    if (context.identity.meter!=snapshot.meter_id or context.identity.calibration!=snapshot.calibration_revision
            or context.identity.acquisition!=snapshot.acquisition_revision
            or snapshot.confirmed is None
            or (latest.raw_ml,latest.total_ml,latest.time_ms)!=(snapshot.confirmed.raw_ml,snapshot.confirmed.total_ml,snapshot.confirmed.observed_at_ms)
            or (context.watermark_sequence,context.watermark_time_ms)!=(snapshot.watermark.sequence,snapshot.watermark.observed_at_ms)
            or context.limits!=Limits(layout.resolution_ml,policy.max_ml_per_hour,policy.frame_count,
                 policy.min_spacing_ms,policy.max_burst_span_ms,policy.max_capture_age_ms,
                 policy.long_gap_ms,layout.capacity_ml)
            or policy.min_confidence_ppm!=NORMAL_PPM or len(layout.regions)!=8
            or any(r.kind!="roller" or r.weight_ml!=layout.resolution_ml*10**(7-i)
                   for i,r in enumerate(layout.regions))
            or attempt!=native_attempt(context,layout)):
        return None
    return proof


MAX_CONTEXT_BYTES=32_768


def serialize_context(context):
    """Canonical JSON of actual bound evidence; no diagnostics/images required."""
    encoded=json.dumps(asdict(context),sort_keys=True,separators=(",",":"),allow_nan=False)
    if len(encoded)>MAX_CONTEXT_BYTES:raise ValueError("Oversized physical context")
    return encoded


def deserialize_context(encoded):
    """Strict canonical round trip and semantic proof validation, fail closed."""
    if type(encoded) is not str or len(encoded)>MAX_CONTEXT_BYTES:return None
    try:
        value=json.loads(encoded)
        def identity(v):return Identity(**v)
        def prior(v):
            return Prior(**{**v,"identity":identity(v["identity"]),"digests":tuple(v["digests"])})
        def capture(v):
            return Capture(**{**v,"identity":identity(v["identity"]),
                               "digits":tuple(Digit(**d) for d in v["digits"])})
        context=Context(**{**value,"identity":identity(value["identity"]),
            "latest":prior(value["latest"]),"anchor":prior(value["anchor"]),
            "limits":Limits(**value["limits"]),"frames":tuple(capture(f) for f in value["frames"])})
        if serialize_context(context)!=encoded or context_proof(context) is None:return None
        return context
    except (ValueError,TypeError,KeyError,AttributeError,OverflowError,RecursionError):return None
