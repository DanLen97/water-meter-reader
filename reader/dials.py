"""Conservative local pointer candidate recognition.

Synthetic-only optical evidence; a coherent radial stain may resemble a
needle. Never use these candidates alone as accepted cumulative readings.
All geometry must come from the confirmed, upright, aligned ROI.
"""
from __future__ import annotations

from dataclasses import dataclass
import math
from statistics import median
from typing import Protocol

from PIL import Image

MAX_DIALS = 4
MAX_VOLUME_ML = 2**63 - 1
_RADII = tuple(.28 + i * .46 / 34 for i in range(35))
_RAYS = tuple((math.sin(math.radians(i)), -math.cos(math.radians(i))) for i in range(360))
_BANDS = (slice(0,12),slice(12,24),slice(24,35))

@dataclass(frozen=True)
class DialCalibration:
    center: tuple[float,float]
    zero: tuple[float,float]
    clockwise: bool
    multiplier_ml_per_division: int
    resolution_ml: int

@dataclass(frozen=True)
class AngleEvidence:
    detected_angle_deg: float | None
    uncertainty_deg: float | None
    reason: str
    peak_contrast: float
    competing_peak: float
    band_support: tuple[float,...]
    peak_width_deg: float
    glare_fraction: float

class PointerAngleEngine(Protocol):
    def __call__(self, image: Image.Image, center: tuple[float,float]) -> AngleEvidence:
        """Provide angle evidence only, never a meter value or history-based guess."""

@dataclass(frozen=True)
class DialObservation:
    angle: AngleEvidence
    zero_angle_deg: float
    clockwise: bool
    relative_phase_deg: float | None
    contribution_ml: int | None
    reason: str

def _point(point: tuple[float,float]) -> tuple[float,float]:
    if len(point)!=2 or not all(type(v) in (float,int) and math.isfinite(v) for v in point):
        raise ValueError("Invalid pixel point")
    return point

def _angle(dx: float,dy: float) -> float:
    return math.degrees(math.atan2(dx,-dy)) % 360.0

def detect_angle(image: Image.Image, center: tuple[float,float]) -> AngleEvidence:
    """Find radial contrast evidence independently of the quantized value.

    Input is decoded, already aligned RGB crop, maximum 512px per side.
    Optical score and angle interval are heuristic, not confidence probability.
    """
    if not isinstance(image,Image.Image) or image.mode!="RGB":
        raise ValueError("RGB dial crop required")
    cx,cy=_point(center)
    w,h=image.size
    radius=min(cx,cy,w-1-cx,h-1-cy)
    if radius<32 or max(w,h)>512:
        raise ValueError("Unsupported dial crop or center")
    gray=image.convert("L")
    px=gray.load()
    rays=[]
    for dx,dy in _RAYS:
        ray=[]
        for ratio in _RADII:
            x=cx+dx*radius*ratio
            y=cy+dy*radius*ratio
            a,b=int(x),int(y)
            fx,fy=x-a,y-b
            ray.append((1-fx)*(1-fy)*px[a,b]+fx*(1-fy)*px[a+1,b]+
                       (1-fx)*fy*px[a,b+1]+fx*fy*px[a+1,b+1])
        rays.append(ray)
    background=median(v for ray in rays for v in ray)
    glare=sum(v>=249 and v-background>=19 for ray in rays for v in ray)/(360*len(_RADII))
    scores=[]; supports=[]; contrasts=[]
    for i,ray in enumerate(rays):
        neighbors=[rays[(i+d)%360] for d in (-17,-11,11,17)]
        contrast=[median(around)-v for around,v in zip(zip(*neighbors),ray)]
        bands=[contrast[s] for s in _BANDS]
        med=[median(b) for b in bands]
        supports.append(tuple(sum(v>=12 for v in b)/len(b) for b in bands))
        contrasts.append(min(med))
        scores.append(min(med)+.18*sum(med)/3)
    scores=[(scores[(i-1)%360]+v+scores[(i+1)%360])/3 for i,v in enumerate(scores)]
    best=max(range(360),key=scores.__getitem__)
    peak=scores[best]
    second=max(v for i,v in enumerate(scores) if min((i-best)%360,(best-i)%360)>=20)
    offsets=[0]
    for sign in (-1,1):
        for d in range(1,22):
            if scores[(best+sign*d)%360]<peak*.72:
                break
            offsets.append(sign*d)
    weights=[max(scores[(best+d)%360]-max(peak*.72,0),0) for d in offsets]
    angle=(best+(sum(o*v for o,v in zip(offsets,weights))/sum(weights) if sum(weights)>0 else 0))%360
    width=max(offsets)-min(offsets)+1
    uncertainty=max(3.0,width/2+1.0)
    reason="ok"
    if glare>.02:
        reason="possible_glare"
    elif peak<23:
        reason="needle_missing_or_low_contrast"
    elif min(supports[best])<.68 or contrasts[best]<14:
        reason="weak_or_occluded_radial_support"
    elif second>=35 or peak-second<14 or (second>0 and second/peak>.72):
        reason="competing_radial_peaks"
    elif width>15:
        reason="broad_angle_peak"
    return AngleEvidence(angle if peak>0 else None,uncertainty if peak>0 else None,reason,
                         peak,second,supports[best],float(width),glare)

def map_angle(angle: AngleEvidence, calibration: DialCalibration) -> DialObservation:
    """Map ten divisions/revolution, floor to explicit exact resolution.

    No dial-history inference; reject uncertainty across the bin edge/wrap.
    """
    cx,cy=_point(calibration.center)
    zx,zy=_point(calibration.zero)
    if math.hypot(zx-cx,zy-cy)<12 or type(calibration.clockwise) is not bool:
        raise ValueError("Invalid dial zero/direction")
    multiplier=calibration.multiplier_ml_per_division
    resolution=calibration.resolution_ml
    if (type(multiplier) is not int or type(resolution) is not int or
        not 0<multiplier<=MAX_VOLUME_ML//10 or not 0<resolution<=10*multiplier or
        (10*multiplier)%resolution):
        raise ValueError("Invalid exact dial multiplier/resolution")
    zero=_angle(zx-cx,zy-cy)
    if angle.reason!="ok":
        return DialObservation(angle,zero,calibration.clockwise,None,None,angle.reason)
    if (angle.detected_angle_deg is None or angle.uncertainty_deg is None or not math.isfinite(angle.uncertainty_deg) or
        not 0<=angle.uncertainty_deg<=180 or not math.isfinite(angle.detected_angle_deg) or
        not 0<=angle.detected_angle_deg<360):
        return DialObservation(angle,zero,calibration.clockwise,None,None,"invalid_angle_evidence")
    phase=((angle.detected_angle_deg-zero)*(1 if calibration.clockwise else -1))%360
    bins=10*multiplier//resolution
    cell=360/bins
    within=phase%cell
    if min(within,cell-within)<=angle.uncertainty_deg+.75:
        return DialObservation(angle,zero,calibration.clockwise,phase,None,"boundary_ambiguous")
    value=min(bins-1,math.floor(phase/cell))*resolution
    return DialObservation(angle,zero,calibration.clockwise,phase,value,"candidate")

def recognize_dial(image: Image.Image, calibration: DialCalibration, *,
                   angle_engine: PointerAngleEngine = detect_angle) -> DialObservation:
    """Read candidate from a confirmed oriented crop without I/O or history."""
    if not isinstance(image,Image.Image) or image.mode!="RGB":
        raise ValueError("RGB dial crop required")
    zx,zy=_point(calibration.zero)
    if not -.5<=zx<=image.width-.5 or not -.5<=zy<=image.height-.5:
        raise ValueError("Zero outside dial crop")
    cx,cy=_point(calibration.center)
    if min(cx,cy,image.width-1-cx,image.height-1-cy)<32 or max(image.size)>512:
        raise ValueError("Unsupported dial crop or center")
    angle=angle_engine(image,calibration.center)
    if not isinstance(angle, AngleEvidence):
        raise ValueError("Invalid pointer angle evidence")
    numeric=(angle.peak_contrast,angle.competing_peak,angle.peak_width_deg,angle.glare_fraction)
    if (any(type(v) not in (int,float) or not math.isfinite(v) for v in numeric)
            or not isinstance(angle.band_support,tuple) or len(angle.band_support)!=3
            or any(type(v) not in (int,float) or not math.isfinite(v) or not 0<=v<=1 for v in angle.band_support)
            or not isinstance(angle.reason,str) or not 1<=len(angle.reason)<=80
            or not 0<=angle.glare_fraction<=1 or not 0<=angle.peak_width_deg<=360
            or (angle.detected_angle_deg is not None and
                (type(angle.detected_angle_deg) not in (int,float) or not math.isfinite(angle.detected_angle_deg)
                 or not 0<=angle.detected_angle_deg<360))
            or (angle.uncertainty_deg is not None and
                (type(angle.uncertainty_deg) not in (int,float) or not math.isfinite(angle.uncertainty_deg)
                 or not 0<=angle.uncertainty_deg<=180))):
        raise ValueError("Invalid pointer angle evidence")
    return map_angle(angle,calibration)

@dataclass(frozen=True)
class DialBatch:
    observations: tuple[DialObservation,...]
    contributions_ml: tuple[int,...] | None

def recognize_dials(regions: list[tuple[Image.Image,DialCalibration]]) -> DialBatch:
    """Zero omitted dials are valid; every configured dial must give a candidate.

    No summation or carry logic here; retain each component's diagnostic evidence.
    Invalid configuration raises before any downstream acceptance.
    """
    if len(regions)>MAX_DIALS:
        raise ValueError("At most four configured dials")
    observations=tuple(recognize_dial(image,cal) for image,cal in regions)
    values: list[int]=[]
    for item in observations:
        if item.contribution_ml is None:
            return DialBatch(observations,None)
        values.append(item.contribution_ml)
    return DialBatch(observations,tuple(values))
