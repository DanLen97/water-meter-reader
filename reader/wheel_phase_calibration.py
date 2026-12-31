"""Optional phase diagnostic adapter using only verified oriented reference.

Future live observations need the alignment transform's verified overlap for
the *larger context*, not merely the original calibrated cell. This helper is
intentionally not a live observation/acceptance pathway.
"""
from dataclasses import dataclass
from PIL import Image

from .region_crop import confirmed_geometry,crop_region
from .wheel_phase import WheelPhaseEngine,PhasePolicy,WheelPhaseEvidence,recognize_wheel_phase


@dataclass(frozen=True)
class CalibratedWheelPhase:
    region_id: str
    exponent: int                  # declared place, not fractional phase
    evidence: WheelPhaseEvidence


def recognize_reference_wheel_phases(
    oriented_reference: Image.Image|None,
    configuration:dict,
    engine:WheelPhaseEngine,
    policy:PhasePolicy,
)->tuple[CalibratedWheelPhase,...]:
    """The caller must first verify saved JPEG SHA and exact orientation.

    Adjacent context is real image pixels (one half-wheel on both sides),
    never a neighboring numeral generated from configuration or history.
    A region at the source edge where context is unavailable is unknown.
    """
    frame,geometry=confirmed_geometry(configuration)
    image_ok=(isinstance(oriented_reference,Image.Image)
              and oriented_reference.mode=="RGB"
              and oriented_reference.size==(frame.width,frame.height))
    result=[]
    for region in geometry["digits"]:
        if not image_ok:
            evidence=WheelPhaseEvidence("unreadable","reference_unavailable")
        else:
            cell,left,top=crop_region(oriented_reference,frame,region["rect"])
            width,height=cell.size
            near=left-width//2
            far=near+2*width
            bottom=top+height
            corners=((near,top),(far,top),(near,bottom),(far,bottom))
            inside=(0<=near<far<=frame.width and 0<=top<bottom<=frame.height
                    and all(-1e-8<=rx<=frame.raw_width+1e-8
                            and -1e-8<=ry<=frame.raw_height+1e-8
                            for rx,ry in (frame.to_raw(x,y) for x,y in corners)))
            if not inside:
                evidence=WheelPhaseEvidence("unreadable","context_outside_reference")
            elif max(cell.size)>512:
                evidence=WheelPhaseEvidence("unreadable","geometry_invalid")
            else:
                context=oriented_reference.crop((near,top,far,bottom))
                evidence=recognize_wheel_phase(cell,context,engine,policy,alignment_valid=True)
        result.append(CalibratedWheelPhase(region["id"],region["exponent"],evidence))
    return tuple(result)
