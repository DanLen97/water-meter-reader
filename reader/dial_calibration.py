"""Pure configured analog dial adapter; no storage or reading acceptance."""
from __future__ import annotations

from dataclasses import dataclass
import math
from PIL import Image

from .calibration import confirmed_resolution_ml
from .dials import AngleEvidence,DialCalibration,PointerAngleEngine,detect_angle,recognize_dial
from .region_crop import confirmed_geometry,crop_region,pixel_point

@dataclass(frozen=True)
class CalibratedDialEvidence:
    region_id: str
    exponent: int
    multiplier_ml: int
    candidate: int | None             # one decimal place only, not a reading
    contribution_ml: int | None
    status: str
    reason: str
    angle_deg: float | None
    zero_angle_deg: float | None
    uncertainty_deg: float | None
    phase_deg: float | None
    clockwise: bool
    angle: AngleEvidence | None       # structural evidence, not probability

@dataclass(frozen=True)
class CalibratedDialBatch:
    regions: tuple[CalibratedDialEvidence,...]
    contributions_ml: tuple[int,...] | None
    resolution_ml: int                # least configured display place, whole geometry
    reason: str

def recognize_calibrated_dials(aligned: Image.Image | None,configuration:dict, *,
                               angle_engine: PointerAngleEngine = detect_angle) -> CalibratedDialBatch:
    """Candidate evidence for each confirmed dial on a canonical RGB image.

    The caller MUST supply either a verified, oriented saved reference for
    explicit diagnostics or an observation accepted/resampled by #5 alignment.
    None means no reliable alignment; never fall back to reference/last value.
    The returned values are independently quantized to each configured decimal
    place; any configured unreadable region makes complete dial evidence absent.
    """
    frame,geometry=confirmed_geometry(configuration)
    resolution=confirmed_resolution_ml(geometry,frame)
    image_ok=isinstance(aligned,Image.Image) and aligned.mode=="RGB" and aligned.size==(frame.width,frame.height)
    items=[]
    for region in geometry["dials"]:
        exponent=region["exponent"]
        multiplier=10**(exponent+6)
        cw=region["direction"]=="cw"
        cx,cy=pixel_point(region["center"],frame,0,0)
        zx,zy=pixel_point(region["zero"],frame,0,0)
        zero_angle=math.degrees(math.atan2(zx-cx,cy-zy))%360
        reason="alignment_unavailable" if aligned is None else "alignment_canvas_mismatch"
        observation=None
        if image_ok:
            crop,left,top=crop_region(aligned,frame,region["rect"])
            center=pixel_point(region["center"],frame,left,top)
            zero=pixel_point(region["zero"],frame,left,top)
            # Isotropic bounded sampling: use one scale for both axes and
            # positive pixel-edge transform; at most <1px padded output edge.
            if max(crop.size)>512:
                scale=512/max(crop.size)
                crop=crop.transform((math.ceil(crop.width*scale),math.ceil(crop.height*scale)),
                                    Image.Transform.AFFINE,(1/scale,0,0,0,1/scale,0),
                                    resample=Image.Resampling.BICUBIC)
                center=tuple((v+.5)*scale-.5 for v in center)
                zero=tuple((v+.5)*scale-.5 for v in zero)
            try:
                observation=recognize_dial(crop,DialCalibration(center,zero,cw,multiplier,multiplier),
                                           angle_engine=angle_engine)
                reason=observation.reason
            except ValueError:
                # Geometrically valid calibration may still be too small for
                # optical evidence: never invent a candidate.
                reason="unsupported_crop"
        if observation is None:
            items.append(CalibratedDialEvidence(region["id"],exponent,multiplier,None,None,
                         "unreadable",reason,None,zero_angle,None,None,cw,None))
        else:
            contribution=observation.contribution_ml
            candidate=contribution//multiplier if contribution is not None else None
            if candidate is not None and (not 0<=candidate<=9 or contribution!=candidate*multiplier):
                candidate=None;contribution=None;reason="invalid_dial_value"
            status=("candidate" if candidate is not None else
                    ("unreadable" if reason=="needle_missing_or_low_contrast" or observation.angle.detected_angle_deg is None else "uncertain"))
            items.append(CalibratedDialEvidence(region["id"],exponent,multiplier,candidate,contribution,
                         status,reason,observation.angle.detected_angle_deg,observation.zero_angle_deg,
                         observation.angle.uncertainty_deg,observation.relative_phase_deg,cw,observation.angle))
    values=[]
    for item in items:
        if item.contribution_ml is None:
            return CalibratedDialBatch(tuple(items),None,resolution,"dial_unreadable")
        values.append(item.contribution_ml)
    return CalibratedDialBatch(tuple(items),tuple(values),resolution,"candidate" if items else "omitted")
