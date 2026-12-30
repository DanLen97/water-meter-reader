"""Pure configured digit region adapter; no reading acceptance or storage."""
from dataclasses import dataclass
from PIL import Image

from .calibration import confirmed_resolution_ml
from .region_crop import confirmed_geometry, crop_region
from .roller import DigitEngine, RollerPolicy, Polarity, recognize_roller_auto


@dataclass(frozen=True)
class CalibratedDigitEvidence:
    region_id: str
    exponent: int
    multiplier_ml: int
    candidate: int | None
    contribution_ml: int | None
    status: str
    reason: str
    confidence: float | None
    polarity: Polarity | None
    raw_candidate: int | None = None


@dataclass(frozen=True)
class CalibratedDigitBatch:
    regions: tuple[CalibratedDigitEvidence, ...]
    contributions_ml: tuple[int, ...] | None
    resolution_ml: int
    reason: str


def recognize_calibrated_digits(
    aligned: Image.Image | None, configuration: dict, engine: DigitEngine, policy: RollerPolicy,
    *, diagnostic_raw: bool = False,
) -> CalibratedDigitBatch:
    """Only on a verified oriented reference or accepted observation alignment.

    An absent alignment means all configured regions are unreadable, with no
    fallback to the reference, previous value or adjacent roller.
    """
    frame, geometry = confirmed_geometry(configuration)
    resolution = confirmed_resolution_ml(geometry, frame)
    image_ok = isinstance(aligned, Image.Image) and aligned.mode == "RGB" and aligned.size == (frame.width, frame.height)
    items = []
    for region in geometry["digits"]:
        exponent = region["exponent"]
        multiplier = 10 ** (exponent + 6)
        if not image_ok:
            reason = "alignment_unavailable" if aligned is None else "alignment_canvas_mismatch"
            items.append(CalibratedDigitEvidence(region["id"], exponent, multiplier,
                          None, None, "unreadable", reason, None, None))
            continue
        crop, _, _ = crop_region(aligned, frame, region["rect"])
        if max(crop.size) > 512:
            crop.thumbnail((512, 512), Image.Resampling.LANCZOS)
        observation, polarity = recognize_roller_auto(crop, engine, policy, alignment_valid=True, diagnostic_raw=diagnostic_raw)
        status = ("candidate" if observation.candidate is not None else
                  "uncertain" if observation.status in ("partial_or_clipped", "polarity_ambiguous", "low_confidence")
                  else "unreadable")
        contribution = None if observation.candidate is None else observation.candidate * multiplier
        items.append(CalibratedDigitEvidence(region["id"], exponent, multiplier,
                          observation.candidate, contribution, status, observation.status,
                          observation.confidence, polarity, observation.raw_candidate))
    if any(item.contribution_ml is None for item in items):
        return CalibratedDigitBatch(tuple(items), None, resolution, "digit_unreadable")
    return CalibratedDigitBatch(tuple(items), tuple(item.contribution_ml for item in items),
                                resolution, "candidate")
