"""Canonical local image preparation, provisional proposals and alignment.

Never captures, changes persisted calibration or returns an accepted reading.
The raw JPEG is retained separately; all transformed pixels are transient.
"""
from __future__ import annotations

import hashlib
import io
import math

from PIL import Image, ImageOps

from .alignment import AlignmentResult, align_reference
from .calibration import (
    CalibrationError, OrientationFrame, orientation_frame, validate_orientation, validate_geometry, validate_static_anchors,
)
from .images import VerifiedJpeg, ImageError, MAX_IMAGE_BYTES, MAX_IMAGE_DIMENSION, MAX_IMAGE_PIXELS
from .proposals import ProposalReference, ProposalBatch, RegionProposal, propose_regions, upright_digest

MAX_UPRIGHT_PIXELS = 8_000_000
MAX_UPRIGHT_SIDE = 5800
_NORMAL = 1_000_000


def _frame(image: VerifiedJpeg, orientation: dict) -> OrientationFrame:
    frame = orientation_frame({"width": image.width, "height": image.height}, orientation)
    if max(frame.width, frame.height) > MAX_UPRIGHT_SIDE or frame.width * frame.height > MAX_UPRIGHT_PIXELS:
        raise CalibrationError("Expanded upright image exceeds local image processing limits")
    return frame


def oriented_image(image: VerifiedJpeg, orientation: dict) -> Image.Image:
    """Decode EXIF then apply exact shared expanded pixel-edge affine.

    Reject before expanded allocation when limits exceed the proposal and
    alignment budgets. Positive angles are clockwise, as in calibration.
    """
    frame = _frame(image, orientation)
    if len(image.data) > MAX_IMAGE_BYTES or hashlib.sha256(image.data).hexdigest() != image.digest:
        raise ImageError("image_invalid", "Reference image identity mismatch", 422)
    try:
        with Image.open(io.BytesIO(image.data), formats=["JPEG"]) as raw:
            if (max(raw.size) > MAX_IMAGE_DIMENSION or raw.width * raw.height > MAX_IMAGE_PIXELS
                    or type(raw.getexif().get(274, 1)) is not int
                    or not 1 <= raw.getexif().get(274, 1) <= 8):
                raise ImageError("image_invalid", "Invalid reference image dimensions or orientation", 422)
            decoded = ImageOps.exif_transpose(raw).convert("RGB")
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        raise ImageError("image_invalid", "Reference image could not be decoded", 422) from None
    if decoded.size != (image.width, image.height):
        raise ImageError("image_invalid", "Reference image dimensions changed", 422)
    c, s = frame.cosine, frame.sine
    if orientation["fine_millidegrees"] == 0:
        q = orientation["quarter_turns"]
        return decoded if q == 0 else decoded.transpose({
            1:Image.Transpose.ROTATE_270,2:Image.Transpose.ROTATE_180,3:Image.Transpose.ROTATE_90
        }[q])
    # Pillow affine maps target pixel edges into source pixel edges.
    ox, oy = frame.to_raw(0, 0)
    return decoded.transform((frame.width, frame.height), Image.Transform.AFFINE,
                             (c, s, ox, -s, c, oy), resample=Image.Resampling.BICUBIC,
                             fillcolor=(0, 0, 0))


def _inside(frame: OrientationFrame, x: float, y: float, margin: float = 0) -> bool:
    raw_x, raw_y = frame.to_raw(x, y)
    return margin <= raw_x <= frame.raw_width-margin and margin <= raw_y <= frame.raw_height-margin


def _corners(rect):
    x,y,w,h = rect
    return ((x,y),(x+w,y),(x,y+h),(x+w,y+h))


def _digit_strip_proposal(upright,frame,reference,roi,count):
    """User-selected horizontal digit strip, with explicitly supplied count.
    Try observed cells only in this ROI. Otherwise give an editable equally
    spaced grid, never pretend inferred boundaries are measured detections."""
    import numpy as np
    from .calibration import _rect
    if type(count) is not int or not 1<=count<=19:
        raise CalibrationError("Expected wheel count must be between one and nineteen")
    rect=_rect(roi,frame)
    box=tuple(rect[k] for k in ("x","y","width","height"))
    if not all(_inside(frame,x*frame.width/_NORMAL,y*frame.height/_NORMAL) for x,y in _corners(box)):
        raise CalibrationError("Digit strip must lie inside the rotated source image")
    x,y,w,h=box
    left=math.ceil(x*frame.width/_NORMAL);right=math.floor((x+w)*frame.width/_NORMAL)
    top=math.ceil(y*frame.height/_NORMAL);bottom=math.floor((y+h)*frame.height/_NORMAL)
    width,height=right-left,bottom-top
    if width<count*12 or height<12:
        raise CalibrationError("Digit strip is too small for the selected count")
    crop=upright.crop((left,top,right,bottom))
    crop_ref=ProposalReference(upright_digest(crop),reference.orientation,reference.revision,reference.raw_digest,reference.geometry_revision)
    detected=propose_regions(crop,crop_ref)
    digits=[r for r in detected.regions if r.kind=="digit"]
    if len(digits)==count and all(a.rect[0]+a.rect[2]<=b.rect[0] for a,b in zip(digits,digits[1:])):
        regions=[]
        for r in digits:
            a,b,c,d=r.rect
            xx=round((left+a*width/_NORMAL)*_NORMAL/frame.width); yy=round((top+b*height/_NORMAL)*_NORMAL/frame.height)
            rr=round((left+(a+c)*width/_NORMAL)*_NORMAL/frame.width);bb=round((top+(b+d)*height/_NORMAL)*_NORMAL/frame.height)
            regions.append(RegionProposal("digit",(xx,yy,rr-xx,bb-yy),None,r.structure_score))
        return ProposalBatch(reference,tuple(regions),"partial_or_unknown",("layout_not_verified","digit_strip_observed"))
    # The spacing hint is deliberately weak evidence. Fall back to the exact
    # user count and evenly spaced boxes when periodic repetition is unclear.
    # Bound the autocorrelation vector to 960 pixels, preserving aspect ratio.
    sample_width=min(width,960)
    luminance=np.asarray(crop.resize((sample_width,min(height,160)),Image.Resampling.BILINEAR).convert("L"),dtype=np.float64)
    signal=luminance.mean(axis=0);signal-=signal.mean()
    nominal=sample_width/count;pitch=width/count;periodic=False
    if count>=3:
        corr=np.correlate(signal,signal,"full")[sample_width-1:]
        if corr[0]>25*sample_width:
            low=max(2,round(.85*nominal));high=min(sample_width-1,round(1.15*nominal))
            if low<=high:
                peak=max(range(low,high+1),key=lambda d:corr[d]);score=float(corr[peak]/corr[0])
                candidate=peak*width/sample_width
                if score>=.45 and candidate*(count-1)+.7*candidate<=width:
                    pitch=candidate;periodic=True
    cell_width=min(.70*pitch,width-(count-1)*pitch)
    regions=[]
    for i in range(count):
        center=(left+right)/2+(i-(count-1)/2)*pitch
        xx=round((center-cell_width/2)*_NORMAL/frame.width);rr=round((center+cell_width/2)*_NORMAL/frame.width)
        yy=round(top*_NORMAL/frame.height);bb=round(bottom*_NORMAL/frame.height)
        regions.append(RegionProposal("digit",(xx,yy,rr-xx,bb-yy),None,0))
    return ProposalBatch(reference,tuple(regions),"partial_or_unknown",("layout_not_verified","assisted_equal_grid",*(('periodic_pitch_hint',) if periodic else ())))


def build_proposal(image: VerifiedJpeg, orientation: dict, revision: int | None,
                   geometry_revision: int | None, *, digit_roi=None, wheel_count=None) -> dict:
    orientation = validate_orientation(orientation)
    frame = _frame(image, orientation)
    upright = oriented_image(image, orientation)
    # The pure core uses integer revisions; transient local proposals have no
    # stored revision. Never expose the internal placeholder as persisted state.
    reference = ProposalReference(upright_digest(upright),
                                  (orientation["quarter_turns"],orientation["fine_millidegrees"]),
                                  revision if revision is not None else 0, image.digest,
                                  geometry_revision if geometry_revision is not None else 0)
    if (digit_roi is None)!=(wheel_count is None):
        raise CalibrationError("Digit strip and expected wheel count must be specified together")
    batch = (_digit_strip_proposal(upright,frame,reference,digit_roi,wheel_count)
             if digit_roi is not None else propose_regions(upright, reference))
    regions = []
    reasons = list(batch.reasons)
    for region in batch.regions:
        if not all(_inside(frame,x*frame.width/_NORMAL,y*frame.height/_NORMAL)
                   for x,y in _corners(region.rect)):
            if "outside_source_footprint" not in reasons:
                reasons.append("outside_source_footprint")
            continue
        x,y,w,h=region.rect
        regions.append({"kind":region.kind,"rect":{"x":x,"y":y,"width":w,"height":h},
                        "center":None if region.center is None else {"x":region.center[0],"y":region.center[1]},
                        "structure_score":region.structure_score,"confirmed":False})
    status = "manual" if not regions else ("partial_or_unknown" if len(regions)!=len(batch.regions) else batch.status)
    return {"reference":{"raw_digest":image.digest,"upright_digest":reference.upright_digest,
                         "orientation":orientation,"revision":revision,"geometry_revision":geometry_revision,
                         **({"digit_roi":digit_roi,"wheel_count":wheel_count} if digit_roi is not None else {})},
            "regions":regions,"status":status,"reasons":reasons}


def static_anchor_tuples(value,frame):
    return tuple(tuple(r[k] for k in ("x","y","width","height")) for r in validate_static_anchors(value,frame))


def static_anchor_preview(reference,orientation,digits,dials,static_anchors,*,probe=False):
    """Reference-only preflight, not a live alignment qualification."""
    from .phase_runtime import _window_plan,_mask,_inside as source_inside
    from .alignment import _prepare_alignment_reference
    orientation=validate_orientation(orientation)
    frame=_frame(reference,orientation)
    geometry=validate_geometry(digits,dials,frame,complete=True)
    anchors=static_anchor_tuples(static_anchors,frame)
    if not anchors:
        return {"ready":True,"static_samples":0,"reason":"automatic"}
    plan,reason=_window_plan(frame,geometry)
    if plan is None:
        return {"ready":False,"static_samples":0,"reason":reason}
    masks=tuple(_mask(frame,p.context) for p in plan)
    upright=oriented_image(reference,orientation)
    prepared=_prepare_alignment_reference(upright,masks,lambda x,y,m:source_inside(frame,x,y,m),static_anchors=anchors)
    if isinstance(prepared,AlignmentResult):
        return {"ready":False,"static_samples":prepared.static_samples,"reason":prepared.reason}
    # Optional UI probe must reject ambiguous self/known shifted imagery. This
    # is only a static-reference check; it never promises future live results.
    if probe:
        shift=max(3,round(min(upright.size)*.008))
        shifted=upright.transform(upright.size,Image.Transform.AFFINE,(1,0,-shift,0,1,0),resample=Image.Resampling.BICUBIC)
        result=align_reference(prepared,shifted,variable_rects=masks,static_anchors=anchors)
        error=math.hypot((result.dx or 0)-shift,result.dy or 0)
        if not result.accepted or error>max(3,min(upright.size)*.006) or abs(result.clockwise_degrees or 0)>.5:
            return {"ready":False,"static_samples":len(prepared.samples),"reason":"ambiguous_anchor_probe"}
    return {"ready":True,"static_samples":len(prepared.samples),"reason":"reference_texture_supported"}


def require_static_anchor_coverage(reference,orientation,geometry,anchors):
    if anchors and not static_anchor_preview(reference,orientation,geometry["digits"],geometry["dials"],anchors,probe=True)["ready"]:
        raise CalibrationError("Choose sufficiently distributed static reference texture for alignment anchors")


def align_observation(reference: VerifiedJpeg, observation: VerifiedJpeg,
                      configuration: dict) -> tuple[AlignmentResult, Image.Image | None]:
    """Align a new observation to exactly confirmed reference geometry.

    The retained reference is never changed. Caller must independently check
    configuration revision before using an accepted aligned image. Returned
    image is canonical reference space, never a measurement or new reference.
    """
    try:
        if (configuration["calibration_status"] != "confirmed"
                or type(configuration["geometry_revision"]) is not int
                or type(configuration["confirmed_geometry_revision"]) is not int
                or configuration["confirmed_geometry_revision"] != configuration["geometry_revision"]
                or configuration["reference"] != {"digest":reference.digest,"width":reference.width,"height":reference.height}):
            return AlignmentResult(False,"unconfirmed_reference"),None
        if (reference.width,reference.height) != (observation.width,observation.height):
            return AlignmentResult(False,"unsupported_canvas"),None
        orientation = validate_orientation(configuration["orientation"])
        frame = _frame(reference,orientation)
        geometry = validate_geometry(configuration["digits"],configuration["dials"],frame,complete=True)
        boxes = tuple(tuple(region["rect"][key] for key in ("x","y","width","height"))
                      for region in geometry["digits"]+geometry["dials"])
        anchors=static_anchor_tuples(configuration.get("static_anchors",[]),frame)
        upright_ref = oriented_image(reference,orientation)
        upright_obs = oriented_image(observation,orientation)
    except (CalibrationError,ImageError,KeyError,TypeError):
        return AlignmentResult(False,"invalid_reference"),None
    result = align_reference(upright_ref,upright_obs,variable_rects=boxes,
                             source_contains=lambda x,y,margin:_inside(frame,x,y,margin),**({"static_anchors":anchors} if anchors else {}))
    if not result.accepted:
        return result,None
    c,s = math.cos(math.radians(result.clockwise_degrees)),math.sin(math.radians(result.clockwise_degrees))
    cx,cy=frame.width/2,frame.height/2
    dx,dy=result.dx,result.dy
    ox,oy=cx-c*cx+s*cy+dx,cy-s*cx-c*cy+dy
    # Never accept a variable patch if its transformed corner would sample
    # expanded rotation padding rather than actual observation pixels.
    for box in boxes:
        for x,y in _corners(box):
            xx, yy=x*frame.width/_NORMAL,y*frame.height/_NORMAL
            if not _inside(frame,c*xx-s*yy+ox,s*xx+c*yy+oy,2):
                return AlignmentResult(False,"region_outside_overlap"),None
    aligned = upright_obs.transform(upright_ref.size,Image.Transform.AFFINE,
                                   (c,-s,ox,s,c,oy),resample=Image.Resampling.BICUBIC,
                                   fillcolor=(0,0,0))
    return result,aligned
