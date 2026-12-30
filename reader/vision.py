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
    CalibrationError, OrientationFrame, orientation_frame, validate_orientation, validate_geometry,
)
from .images import VerifiedJpeg, ImageError, MAX_IMAGE_BYTES, MAX_IMAGE_DIMENSION, MAX_IMAGE_PIXELS
from .proposals import ProposalReference, propose_regions, upright_digest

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


def build_proposal(image: VerifiedJpeg, orientation: dict, revision: int | None,
                   geometry_revision: int | None) -> dict:
    orientation = validate_orientation(orientation)
    frame = _frame(image, orientation)
    upright = oriented_image(image, orientation)
    # The pure core uses integer revisions; transient local proposals have no
    # stored revision. Never expose the internal placeholder as persisted state.
    reference = ProposalReference(upright_digest(upright),
                                  (orientation["quarter_turns"],orientation["fine_millidegrees"]),
                                  revision if revision is not None else 0, image.digest,
                                  geometry_revision if geometry_revision is not None else 0)
    batch = propose_regions(upright, reference)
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
                         "orientation":orientation,"revision":revision,"geometry_revision":geometry_revision},
            "regions":regions,"status":status,"reasons":reasons}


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
        upright_ref = oriented_image(reference,orientation)
        upright_obs = oriented_image(observation,orientation)
    except (CalibrationError,ImageError,KeyError,TypeError):
        return AlignmentResult(False,"invalid_reference"),None
    result = align_reference(upright_ref,upright_obs,variable_rects=boxes,
                             source_contains=lambda x,y,margin:_inside(frame,x,y,margin))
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
