"""One aligned mechanical roller -> local recognition candidate, never a reading."""
from dataclasses import dataclass
import math
from typing import Literal, Protocol

from PIL import Image, ImageOps

Polarity = Literal["dark_on_light", "light_on_dark"]
RollerStatus = Literal[
    "settled_candidate", "geometry_invalid", "partial_or_clipped",
    "image_quality", "polarity_ambiguous", "unreadable", "low_confidence", "engine_unavailable",
]


@dataclass(frozen=True)
class DigitReading:
    text: str
    confidence: float


class DigitEngine(Protocol):
    def recognize(self, image: Image.Image) -> DigitReading | None:
        """Return at most one raw OCR result from a bounded grayscale input."""


class EngineUnavailable(Exception):
    """Local engine missing, timed out, or could not deliver bounded output."""


@dataclass(frozen=True)
class RollerPolicy:
    # Benchmark threshold, not a physical meter accuracy guarantee.
    min_confidence: int = 90

    def __post_init__(self):
        if type(self.min_confidence) is not int or not 0 <= self.min_confidence <= 100:
            raise ValueError("confidence threshold must be an integer 0..100")


@dataclass(frozen=True)
class RollerEvidence:
    candidate: int | None
    status: RollerStatus
    confidence: float | None = None
    raw_candidate: int | None = None


def _percentile(hist: list[int], fraction: float) -> int:
    target = math.ceil(sum(hist) * fraction)
    count = 0
    for value, n in enumerate(hist):
        count += n
        if count >= target:
            return value
    return 255


def recognize_roller(
    roi: Image.Image,
    polarity: Polarity,
    engine: DigitEngine,
    policy: RollerPolicy,
    *,
    alignment_valid: bool,
    diagnostic_raw: bool = False,
) -> RollerEvidence:
    """Only recognize an explicitly aligned, bounded ROI of known polarity.

    Edge ink or invalid geometry is uncertainty, not a guessed transition.
    All results are candidates; downstream physical evidence and burst checks
    are necessary for acceptance. No prior numeric reading is supplied here.
    """
    if (alignment_valid is not True or polarity not in ("dark_on_light", "light_on_dark")
            or roi.mode not in ("RGB", "L") or not 24 <= roi.width <= 512
            or not 32 <= roi.height <= 512 or not .4 <= roi.width / roi.height <= .9):
        return RollerEvidence(None, "geometry_invalid")
    gray = roi.convert("L").resize((32, 48), Image.Resampling.LANCZOS)
    if polarity == "light_on_dark":
        gray = ImageOps.invert(gray)
    hist = gray.histogram()
    # Broader quantile for the explicitly diagnostic path only: thin glyphs
    # occupy less than ten percent of a normal ROI. Never widen acceptance.
    tail = .05 if diagnostic_raw else .10
    lo, hi = _percentile(hist, tail), _percentile(hist, 1-tail)
    if hi - lo < 65:
        return RollerEvidence(None, "image_quality")
    normalized = gray.point([max(0, min(255, round((v - lo) * 255 / (hi - lo))))
                             for v in range(256)])
    mask = normalized.point(lambda v: 255 if v < 110 else 0)
    box = mask.getbbox()
    if box is None:
        return RollerEvidence(None, "image_quality")
    x0, y0, x1, y1 = box
    if y0 < 4 or y1 > 44 or x0 < 2 or x1 > 30:
        return RollerEvidence(None, "partial_or_clipped")
    quality_rejected = not (90 <= mask.histogram()[255] <= 650 and 19 <= y1-y0 <= 39
                            and 9 <= x1-x0 <= 28)
    if quality_rejected and not diagnostic_raw:
        return RollerEvidence(None, "image_quality")
    prepared = ImageOps.expand(
        normalized.resize((128, 192), Image.Resampling.BICUBIC),
        border=24, fill=255,
    )
    try:
        result = engine.recognize(prepared)
    except EngineUnavailable:
        return RollerEvidence(None, "image_quality" if quality_rejected else "engine_unavailable")
    if (not isinstance(result, DigitReading) or type(result.text) is not str
            or len(result.text) != 1 or result.text not in "0123456789"
            or type(result.confidence) not in (int, float)
            or not math.isfinite(result.confidence) or not 0 <= result.confidence <= 100):
        return RollerEvidence(None, "image_quality" if quality_rejected else "unreadable")
    raw = int(result.text)
    if quality_rejected:
        return RollerEvidence(None, "image_quality", result.confidence, raw)
    if result.confidence < policy.min_confidence:
        return RollerEvidence(None, "low_confidence", result.confidence, raw)
    return RollerEvidence(raw, "settled_candidate", result.confidence, raw)

def recognize_roller_auto(
    roi: Image.Image,
    engine: DigitEngine,
    policy: RollerPolicy,
    *,
    alignment_valid: bool,
    diagnostic_raw: bool = False,
) -> tuple[RollerEvidence, Polarity | None]:
    """Conservative proposal of ink polarity from a uniform border.

    Ambiguous or mixed bright/dark foreground and insufficient contrast are
    abstentions, never attempts of both polarities until OCR emits a digit.
    """
    if (alignment_valid is not True or roi.mode not in ("RGB", "L")
            or not 24 <= roi.width <= 512 or not 32 <= roi.height <= 512
            or not .4 <= roi.width / roi.height <= .9):
        return RollerEvidence(None, "geometry_invalid"), None
    image = roi.convert("L").resize((32, 48), Image.Resampling.LANCZOS)
    pixels = list(image.get_flattened_data())
    border = sorted(pixels[y*32+x] for y in range(48) for x in range(32)
                    if x < 3 or x >= 29 or y < 3 or y >= 45)
    middle = border[len(border)//2]
    uniform = sum(abs(v-middle) <= 25 for v in border) / len(border)
    interior = [pixels[y*32+x] for y in range(3,45) for x in range(3,29)]
    bright = sum(v-middle >= 65 for v in interior) / len(interior)
    dark = sum(middle-v >= 65 for v in interior) / len(interior)
    if uniform < .90 or not ((bright >= .05 and dark <= .02)
                              or (dark >= .05 and bright <= .02)):
        return RollerEvidence(None, "polarity_ambiguous"), None
    polarity: Polarity = "light_on_dark" if bright >= .05 else "dark_on_light"
    return recognize_roller(roi, polarity, engine, policy,
                            alignment_valid=alignment_valid, diagnostic_raw=diagnostic_raw), polarity
