"""Diagnostic-only view of a verified saved reference and confirmed calibration."""
import base64
import io
import time
from dataclasses import asdict
from PIL import Image

from .digit_calibration import recognize_calibrated_digits
from .dial_calibration import recognize_calibrated_dials
from .images import VerifiedJpeg
from .region_crop import confirmed_geometry, crop_region
from .roller import DigitEngine, EngineUnavailable, RollerPolicy
from .wheel_phase import WheelPhaseEngine, PhaseEngineUnavailable, PhasePolicy
from .wheel_phase_calibration import recognize_reference_wheel_phases
from .window_model import WindowDiagnosticModel
from .phase_model import PackagedPhaseModel
from .vision import oriented_image
from .calibration import CalibrationError


class _DeadlineEngine:
    def __init__(self, engine: DigitEngine, deadline: float):
        self.engine, self.deadline = engine, deadline

    def recognize(self, image):
        if time.monotonic() >= self.deadline:
            raise EngineUnavailable("Diagnostic deadline")
        return self.engine.recognize(image)


class _DeadlinePhaseEngine:
    def __init__(self, engine: WheelPhaseEngine, deadline: float):
        self.engine, self.deadline = engine, deadline

    def infer(self, cell, context):
        if time.monotonic() >= self.deadline:
            raise PhaseEngineUnavailable("Diagnostic deadline")
        if isinstance(self.engine, PackagedPhaseModel):
            return self.engine.infer(cell, context, self.deadline)
        return self.engine.infer(cell, context)


def _preview(image: Image.Image) -> str | None:
    image.thumbnail((256,256), Image.Resampling.LANCZOS)
    output=io.BytesIO()
    # No EXIF or other reference metadata copied into a diagnostic crop.
    image.convert("RGB").save(output, "JPEG", quality=85, exif=b"")
    if output.tell() > 128*1024:
        return None
    return base64.b64encode(output.getvalue()).decode("ascii")


def build_recognition_diagnostic(reference: VerifiedJpeg, configuration: dict,
                                 engine: DigitEngine, timeout_seconds: float,
                                 phase_engine: WheelPhaseEngine, selected_engine: str,
                                 window_model: WindowDiagnosticModel | None = None) -> dict:
    frame, geometry = confirmed_geometry(configuration)
    if configuration["reference"] != {"digest":reference.digest,"width":reference.width,"height":reference.height}:
        raise CalibrationError("Confirmed reference mismatch")
    deadline=time.monotonic()+timeout_seconds
    aligned=oriented_image(reference,configuration["orientation"])
    regions=[]
    if selected_engine=="phase":
        phases=(window_model.recognize_reference(aligned,configuration,deadline)
                if window_model is not None else recognize_reference_wheel_phases(aligned,configuration,
                    _DeadlinePhaseEngine(phase_engine,deadline),PhasePolicy()))
        for observation, region in zip(phases,geometry["digits"]):
            crop,_,_=crop_region(aligned,frame,region["rect"])
            e=observation.evidence
            status=("candidate" if e.status=="settled_candidate" else
                    "unreadable" if e.status=="unreadable" else "uncertain")
            regions.append({
                "id":observation.region_id,"kind":"digit","status":status,
                "reason":e.reason,"candidate":e.candidate,"confidence":e.group_mass,
                "raw_candidate":observation.raw_candidate if window_model is not None else None,
                "raw_confidence":observation.raw_confidence if window_model is not None else None,
                "polarity":None,"phase":asdict(e),
                "crop_jpeg_base64":_preview(crop),
            })
    elif selected_engine=="stock":
        digits=recognize_calibrated_digits(aligned,configuration,
            _DeadlineEngine(engine,deadline),RollerPolicy(),diagnostic_raw=True)
        for observation, region in zip(digits.regions,geometry["digits"]):
            crop,_,_=crop_region(aligned,frame,region["rect"])
            regions.append({
                "id":observation.region_id,"kind":"digit","status":observation.status,
                "reason":observation.reason,"candidate":observation.candidate,
                "confidence":None if observation.confidence is None else observation.confidence/100,
                "raw_candidate":observation.raw_candidate,"raw_confidence":None,
                "polarity":observation.polarity,
                "phase":None,"crop_jpeg_base64":_preview(crop),
            })
    else:
        raise CalibrationError("Unknown recognition diagnostic engine")
    dials=recognize_calibrated_dials(aligned,configuration)
    for observation, region in zip(dials.regions,geometry["dials"]):
        crop,_,_=crop_region(aligned,frame,region["rect"])
        regions.append({
            "id":observation.region_id,"kind":"dial","status":observation.status,
            "reason":observation.reason,"candidate":observation.candidate,"confidence":None,
            "angle_deg":observation.angle_deg,"zero_angle_deg":observation.zero_angle_deg,
            "uncertainty_deg":observation.uncertainty_deg,"crop_jpeg_base64":_preview(crop),
        })
    return {"meter_id":configuration["id"],"revision":configuration["revision"],
            "reference_digest":reference.digest,"engine":selected_engine,
            "model_id":(window_model.model_id if window_model is not None else
                        phase_engine.model_id if isinstance(phase_engine, PackagedPhaseModel) else None)
                        if selected_engine=="phase" else None,
            "diagnostic_only":True,"regions":regions}
