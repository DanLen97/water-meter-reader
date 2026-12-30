"""Shared pure crop geometry on the validated reference-coordinate RGB frame.

The caller supplies the canonical oriented reference image for explicit
diagnostics, or an observation resampled by verified alignment. Matching image
dimensions alone are not evidence of alignment or reference identity.
"""
from __future__ import annotations

import re
from PIL import Image

from .calibration import (
    CalibrationError, NORMALIZED, OrientationFrame, orientation_frame,
    validate_geometry, confirmed_resolution_ml,
)

def confirmed_geometry(configuration: dict) -> tuple[OrientationFrame, dict]:
    """Get exact complete confirmed geometry; never infer missing regions."""
    if not isinstance(configuration,dict):
        raise CalibrationError("Invalid calibration configuration")
    rev=configuration.get("geometry_revision")
    confirmed=configuration.get("confirmed_geometry_revision")
    if (configuration.get("calibration_status")!="confirmed" or type(rev) is not int or
        rev<0 or type(confirmed) is not int or rev!=confirmed):
        raise CalibrationError("Confirmed current geometry is required")
    reference=configuration.get("reference")
    if (not isinstance(reference,dict) or not isinstance(reference.get("digest"),str) or
        re.fullmatch(r"[a-f0-9]{64}",reference["digest"]) is None):
        raise CalibrationError("Confirmed reference identity is required")
    frame=orientation_frame({"width":reference.get("width"),"height":reference.get("height")},
                            configuration.get("orientation"))
    geometry=validate_geometry(configuration.get("digits"),configuration.get("dials"),
                               frame,complete=True)
    if "resolution_ml" in configuration:
        if configuration["resolution_ml"]!=str(confirmed_resolution_ml(geometry,frame)):
            raise CalibrationError("Configured display resolution is inconsistent")
    return frame,geometry

def crop_region(image: Image.Image, frame: OrientationFrame, rect: dict) -> tuple[Image.Image,int,int]:
    """Return covering pixel crop and its integer top-left pixel-edge origin.

    floor start / ceil end includes all pixels touched by the calibrated box;
    the possible one-pixel fringe is never silently clipped or synthesized.
    """
    if not isinstance(image,Image.Image) or image.mode!="RGB" or image.size!=(frame.width,frame.height):
        raise CalibrationError("Image is not in the calibrated reference frame")
    if not isinstance(rect,dict) or set(rect)!={"x","y","width","height"}:
        raise CalibrationError("Invalid region rectangle")
    x,y,w,h=(rect[k] for k in ("x","y","width","height"))
    if (any(type(v) is not int for v in (x,y,w,h)) or
        not 0<=x<x+w<=NORMALIZED or not 0<=y<y+h<=NORMALIZED or
        w*frame.width<NORMALIZED or h*frame.height<NORMALIZED):
        raise CalibrationError("Region leaves reference frame or is smaller than one pixel")
    left=x*frame.width//NORMALIZED
    top=y*frame.height//NORMALIZED
    right=((x+w)*frame.width+NORMALIZED-1)//NORMALIZED
    bottom=((y+h)*frame.height+NORMALIZED-1)//NORMALIZED
    return image.crop((left,top,right,bottom)),left,top

def pixel_point(point:dict,frame:OrientationFrame,left:int,top:int) -> tuple[float,float]:
    """Convert global normalized pixel-edge geometry to local pixel indices.

    Pixel index 0 is the first pixel center, so edge coordinate 0 maps to -0.5.
    Angle vectors must be computed AFTER applying the independent W/H scales.
    """
    if (not isinstance(point,dict) or set(point)!={"x","y"} or
        any(type(v) is not int or not 0<=v<=NORMALIZED for v in point.values())):
        raise CalibrationError("Invalid region point")
    return point["x"]*frame.width/NORMALIZED-left-.5,point["y"]*frame.height/NORMALIZED-top-.5
