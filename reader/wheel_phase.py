"""Finite mechanical wheel phase evidence, not an accepted meter reading."""
from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Protocol

from PIL import Image

# No previous reading is available at this optical seam.
class PhaseEngineUnavailable(Exception):
    """Optional model cannot provide valid local evidence."""


class WheelPhaseEngine(Protocol):
    def infer(self, cell: Image.Image, context: Image.Image) -> tuple[float, ...]:
        """100 observed log masses for fractional wheel positions 0.0..9.9."""


class UnavailableWheelPhaseEngine:
    """Default until an optical provider has been independently selected."""

    def infer(self, cell: Image.Image, context: Image.Image) -> tuple[float, ...]:
        raise PhaseEngineUnavailable("No wheel phase model selected")


@dataclass(frozen=True)
class PhasePolicy:
    # Candidate-only experimental threshold. Not real-meter validated.
    min_mass: float = .95

    def __post_init__(self):
        if (type(self.min_mass) not in (int,float) or not math.isfinite(self.min_mass)
                or not .5 <= self.min_mass <= 1):
            raise ValueError("Phase mass threshold must be between .5 and 1")


@dataclass(frozen=True)
class WheelPhaseEvidence:
    status: str
    reason: str
    candidate: int | None = None               # settled optical suggestion only
    adjacent: tuple[int,int] | None = None    # visible transition, unresolved
    phase_tenth: int | None = None            # 0..99 for qualified evidence
    raw_phase_tenth: int | None = None        # raw top bin, even low mass
    group_mass: float | None = None
    missing_mass: float | None = None
    masses: tuple[float, ...] | None = None   # exact finite masses, never renormalized
    experimental_candidate: int | None = None
    experimental_adjacent: tuple[int,int] | None = None
    experimental_phase_tenth: int | None = None


def _percentile(values: list[int], fraction: float) -> int:
    values=sorted(values)
    return values[max(0,min(len(values)-1,math.ceil(len(values)*fraction)-1))]


def _quality(cell: Image.Image) -> str | None:
    # Preserve colored wheel artwork using the darkest channel. The optical
    # quality test is separate from network confidence and never "fixes" digit.
    small=cell.resize((32,48),Image.Resampling.BILINEAR)
    pixels=[min(rgb) for rgb in small.get_flattened_data()]
    lo,hi=_percentile(pixels,.05),_percentile(pixels,.95)
    span=hi-lo
    if span<25:
        return "insufficient_contrast"
    center=[pixels[y*32+x] for y in range(12,36) for x in range(8,24)]
    if _percentile(center,.95)-_percentile(center,.05)<12:
        return "occlusion_or_unreadable"
    # Bound a bright saturated stripe that fills almost all rows against a
    # substantially darker neighboring column; obvious glare, not a phase.
    glare=[]
    for x in range(4,28):
        column=[pixels[y*32+x] for y in range(48)]
        glare.append(sum(v>=250 for v in column)>=46)
    for start in range(len(glare)-3):
        if all(glare[start:start+4]):
            x=4+start
            neighbors=[pixels[y*32+k] for y in range(48) for k in (x-2,x+5)]
            if _percentile(neighbors,.5)<220:
                return "glare_or_occlusion"
    # Use raw spatial detail so contrast normalization cannot amplify a
    # nearly featureless blurred crop into apparent sharpness.
    second=[abs(4*pixels[i]-pixels[i-1]-pixels[i+1]
                -pixels[i-32]-pixels[i+32])
            for i in (y*32+x for y in range(3,45) for x in range(3,29))]
    if sum(second)/len(second)<3.0:
        return "blur_or_low_detail"
    return None


def recognize_wheel_phase(
    cell: Image.Image,
    context: Image.Image,
    engine: WheelPhaseEngine,
    policy: PhasePolicy,
    *,
    alignment_valid: bool,
) -> WheelPhaseEvidence:
    """Observed optical evidence from a confirmed aligned cell and actual context.

    Center of context must be the same cell; never fabricate the neighboring
    pixels from prior readings or by padding guessed digits. The caller must
    also confirm both crops belong to the same aligned observation and real
    source footprint. A missing neighbor/context is unknown.
    """
    if (alignment_valid is not True or not isinstance(cell,Image.Image)
            or not isinstance(context,Image.Image) or cell.mode!="RGB" or context.mode!="RGB"
            or not 24<=cell.width<=512 or not 32<=cell.height<=512
            or not .4<=cell.width/cell.height<=.9
            or context.size!=(cell.width*2,cell.height)):
        return WheelPhaseEvidence("unreadable","geometry_invalid")
    left=cell.width//2
    if context.crop((left,0,left+cell.width,cell.height)).tobytes()!=cell.tobytes():
        return WheelPhaseEvidence("unreadable","context_mismatch")
    rejected=_quality(cell)
    if rejected:
        return WheelPhaseEvidence("unreadable",rejected)
    try:
        log_mass=engine.infer(cell,context)
    except PhaseEngineUnavailable:
        return WheelPhaseEvidence("unreadable","phase_engine_unavailable")
    if (not isinstance(log_mass,tuple) or len(log_mass)!=100
            or any(type(v) not in (float,int) or not math.isfinite(v) or v>0
                   for v in log_mass)):
        return WheelPhaseEvidence("unreadable","invalid_phase_distribution")
    masses=tuple(math.exp(v) for v in log_mass)
    total=math.fsum(masses)
    # Paired-network scores need not sum to one. Preserve missing mass and
    # never inflate a weak optical guess by softmax or division by total.
    if not 0<=total<=1.000001:
        return WheelPhaseEvidence("unreadable","invalid_phase_distribution")
    if total==0:
        return WheelPhaseEvidence("uncertain","low_phase_mass",group_mass=0.,
                                  missing_mass=1.,masses=masses)
    missing=max(0.,1-total)
    top=max(range(100),key=masses.__getitem__)
    classes=[]
    for d in range(10):
        classes.append(("settled",d,math.fsum(masses[i] for i in ((d*10-1)%100,d*10,(d*10+1)%100))))
        classes.append(("transition",d,math.fsum(masses[i] for i in range(d*10+2,d*10+9))))
    kind,d,mass=max(classes,key=lambda entry:entry[2])
    if mass>1:
        return WheelPhaseEvidence("unreadable","invalid_phase_distribution")
    if sum(value==masses[top] for value in masses)!=1:
        return WheelPhaseEvidence("uncertain","phase_peak_disagrees",group_mass=mass,
                                  missing_mass=missing,masses=masses)
    # Fixed experimental .8 options alongside strict evidence. Only when
    # actual peak and grouped mass agree. Never promote these to candidate.
    exp_candidate=exp_adjacent=exp_phase=None
    if mass>=.8:
        if kind=="settled" and top==d*10:
            exp_candidate=d
            exp_phase=top
        elif kind=="transition" and d*10+2<=top<=d*10+8:
            exp_adjacent=(d,(d+1)%10)
            exp_phase=top
    raw=dict(raw_phase_tenth=top,group_mass=mass,missing_mass=missing,masses=masses,
             experimental_candidate=exp_candidate,experimental_adjacent=exp_adjacent,
             experimental_phase_tenth=exp_phase)
    if mass<policy.min_mass:
        return WheelPhaseEvidence("uncertain","low_phase_mass",**raw)
    if kind=="settled":
        # A near-boundary peak is not an observed wholly settled wheel.
        if top!=d*10:
            return WheelPhaseEvidence("uncertain","near_transition_boundary",**raw)
        return WheelPhaseEvidence("settled_candidate","observed_settled",candidate=d,
                                  phase_tenth=top,**raw)
    if not d*10+2<=top<=d*10+8:
        return WheelPhaseEvidence("uncertain","phase_peak_disagrees",**raw)
    return WheelPhaseEvidence("transition_candidate","observed_adjacent_transition",
                              adjacent=(d,(d+1)%10),phase_tenth=top,**raw)
