"""Full-window optical evidence adapter; no acceptance or mechanical inference here."""
from dataclasses import dataclass
import math
import os
import time
from threading import RLock
from typing import Callable

from PIL import Image, ImageChops

from .model_package import (INPUT_SHAPES, OUTPUT_SHAPES, MANIFEST_ENV,
                            PACKAGE_DIR, WindowModelSpec, load_package)
from .region_crop import confirmed_geometry, crop_region
from .wheel_phase import WheelPhaseEvidence, PhaseEngineUnavailable
from .window_worker import WindowWorker


@dataclass(frozen=True)
class WindowRegion:
    region_id: str
    exponent: int
    left: float
    right: float


@dataclass(frozen=True)
class InvalidPeak:
    """Actual invalid localization, never a matched optical digit."""
    index: int
    offset: float
    presence: float
    raw_class: int | None
    raw_score: float | None
    raw_reason: str | None


@dataclass(frozen=True)
class WindowDiagnosticObservation:
    """Optical observation, not a reading; raw digits never infer mechanical phase."""
    region_id: str
    exponent: int
    evidence: WheelPhaseEvidence
    raw_candidate: int | None = None
    raw_confidence: float | None = None
    # Raw localization metadata for a separate explicitly pinned policy.
    center_presence: float | None = None
    center_index: int | None = None
    center_count: int | None = None
    # Display-only raw winner/score, including a unique unknown class.
    # Neither field enters the existing operational acceptance gate.
    raw_top_score: float | None = None
    raw_reason: str | None = None
    invalid_peak: InvalidPeak | None = None
    center_offset: float | None = None


def _localized_invalid_peak(regions, index, offset):
    """Only slight overruns completely within one region's central band.

    Neither the nominal nor shifted coordinate is clamped. A wrong-cell
    prediction is not a matched center and cannot yield a digit.
    """
    if type(index) is not int or not 0 <= index < 96 or not math.isfinite(offset) or not .5 < abs(offset) <= .51:
        return None
    nominal=(index+.5)*4
    actual=(index+.5+offset)*4
    # Both points must belong to exactly the same distinct calibrated box.
    def containing(x):
        return [r for r in regions if r.left <= x < r.right]
    a,b=containing(nominal),containing(actual)
    if len(a)!=1 or a!=b:return None
    region=a[0]
    middle=(region.left+region.right)/2
    if max(abs(nominal-middle),abs(actual-middle)) > .35*(region.right-region.left):
        return None
    return region


def _unreadable(reason):
    return WheelPhaseEvidence("unreadable", reason)


def _strip(image, frame, digits):
    """One actual full strip, never concatenated independent wheel crops."""
    if (not isinstance(image, Image.Image) or image.mode != "RGB"
            or image.size != (frame.width, frame.height) or not digits):
        raise ValueError("Invalid window frame")
    boxes = []
    for region in digits:
        crop, x, y = crop_region(image, frame, region["rect"])
        boxes.append((x, y, x + crop.width, y + crop.height, region))
    left = min(b[0] for b in boxes)
    top = min(b[1] for b in boxes)
    right = max(b[2] for b in boxes)
    bottom = max(b[3] for b in boxes)
    width, height = right - left, bottom - top
    if width < 24 or height < 16 or not 1.5 <= width / height <= 12:
        raise ValueError("Unsupported full strip aspect")
    # The expanded oriented canvas may include rotation padding. All strip
    # corners, not only individual wheel boxes, must lie on real source pixels.
    if not all(-1e-8 <= x <= frame.raw_width + 1e-8 and -1e-8 <= y <= frame.raw_height + 1e-8
               for x, y in (frame.to_raw(x, y) for x, y in
                            ((left, top), (right, top), (left, bottom), (right, bottom)))):
        raise ValueError("Strip leaves source footprint")
    sorted_boxes = sorted(boxes, key=lambda b: b[0])
    for i, b in enumerate(sorted_boxes):
        if ((b[2] - b[0]) * 384 / width < 8 or b[3] - b[1] < height * .5
                or (i and sorted_boxes[i-1][2] > b[0])):
            raise ValueError("Regions do not describe nonoverlapping horizontal wheels")
    regions = tuple(WindowRegion(b[4]["id"], b[4]["exponent"],
                                 (b[0]-left)*384/width, (b[2]-left)*384/width) for b in boxes)
    return image.crop((left, top, right, bottom)), regions


def _session(raw):
    import onnxruntime as ort
    options = ort.SessionOptions()
    options.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
    options.intra_op_num_threads = 1
    options.inter_op_num_threads = 1
    options.log_severity_level = 3
    options.enable_cpu_mem_arena = False
    return ort.InferenceSession(raw, sess_options=options, providers=["CPUExecutionProvider"])


def _validate_nodes(nodes, expected, *, dynamic_output=False):
    if len(nodes) != len(expected) or {n.name for n in nodes} != set(expected):
        raise PhaseEngineUnavailable("Unexpected window model tensor names")
    for n in nodes:
        shape = expected[n.name]
        if (n.type != "tensor(float)" or not isinstance(n.shape, (tuple, list))
                or len(n.shape) != len(shape)
                or not (n.shape[0] is None or isinstance(n.shape[0], str) or n.shape[0] == 1)
                or any(not (type(a) is int and a == b) and not (dynamic_output and
                            index == len(shape)-1 and (a is None or isinstance(a,str)))
                       for index,(a,b) in enumerate(zip(n.shape[1:],shape[1:]),1))):
            raise PhaseEngineUnavailable("Unexpected window model tensor contract")


def _softmax(values):
    # Values already shape/finite-checked. Keep unknown class in denominator.
    high = max(values)
    mass = tuple(math.exp(float(v)-float(high)) for v in values)
    total = math.fsum(mass)
    return tuple(v/total for v in mass)


def _sigmoid(value):
    x = float(value)
    if x >= 0:
        return 1/(1+math.exp(-x))
    y = math.exp(x)
    return y/(1+y)


def _raw_class(digit_logits):
    """Raw top-class detail for diagnostics; unknown and tied remain unresolved."""
    digit = _softmax(digit_logits)
    highest = max(digit)
    winners = [index for index, probability in enumerate(digit) if probability == highest]
    if len(winners) != 1:
        return None, None, None, "tied_class"
    if winners[0] == 10:
        return None, None, highest, "unknown_class"
    return winners[0], highest, highest, "visible_digit"


def _raw_digit(digit_logits):
    """Standalone raw digit score, including unknown in the denominator.

    Unknown and tied top classes cannot contribute a visible digit. The first
    two fields preserve the original acceptance/evidence semantics exactly.
    """
    candidate,confidence,_,_=_raw_class(digit_logits)
    return candidate,confidence


def _phase_evidence(digit_logits, phase_logits):
    digit = _softmax(digit_logits)
    phase = _softmax(phase_logits)
    masses = phase[:100]
    top = max(range(100), key=masses.__getitem__)
    p_digit = max(range(11), key=digit.__getitem__)
    classes = []
    for d in range(10):
        classes.append(("settled", d, math.fsum(masses[i] for i in ((d*10-1)%100,d*10,(d*10+1)%100))))
        classes.append(("transition", d, math.fsum(masses[i] for i in range(d*10+2,d*10+9))))
    kind, d, group = max(classes, key=lambda c: c[2])
    raw = dict(raw_phase_tenth=top, group_mass=min(1.,group), missing_mass=phase[100], masses=masses)
    if p_digit == 10 or digit[p_digit] < .8:
        return WheelPhaseEvidence("uncertain", "window_digit_uncertain", **raw)
    if phase[100] >= masses[top] or group < .8 or sum(value==masses[top] for value in masses)!=1:
        return WheelPhaseEvidence("uncertain", "window_phase_uncertain", **raw)
    settled = kind == "settled" and top == d*10
    transition = kind == "transition" and d*10+2 <= top <= d*10+8
    if not settled and not transition:
        return WheelPhaseEvidence("uncertain", "near_transition_boundary", **raw)
    if (settled and p_digit != d) or (transition and p_digit not in (d,(d+1)%10)):
        return WheelPhaseEvidence("uncertain", "window_digit_phase_disagree", **raw)
    experimental = dict(experimental_candidate=d if settled else None,
                        experimental_adjacent=None if settled else (d,(d+1)%10),
                        experimental_phase_tenth=top)
    if group < .95 or digit[p_digit] < .9:
        return WheelPhaseEvidence("uncertain", "low_phase_mass", **raw, **experimental)
    if settled:
        return WheelPhaseEvidence("settled_candidate", "observed_settled", candidate=d,
                                  phase_tenth=top, **raw, **experimental)
    return WheelPhaseEvidence("transition_candidate", "observed_adjacent_transition", adjacent=(d,(d+1)%10),
                              phase_tenth=top, **raw, **experimental)


def _validated_outputs(raw):
    import numpy as np
    names = list(OUTPUT_SHAPES)
    if not isinstance(raw, (tuple, list)) or len(raw) != len(names):
        raise ValueError("Wrong output count")
    outputs = {}
    for name, value in zip(names, raw):
        if (not isinstance(value, np.ndarray) or value.dtype != np.float32
                or value.shape != (1,*OUTPUT_SHAPES[name][1:]) or not np.isfinite(value).all()):
            raise ValueError("Wrong model output")
        outputs[name] = value[0]
    return outputs


class WindowDiagnosticModel:
    """One bounded worker loaded once for saved-reference and aligned live diagnostics."""
    def __init__(self, spec: WindowModelSpec, artifact: bytes, *,
                 session_factory: Callable | None = None):
        self.model_id = spec.model_id
        self._identity_lock = RLock()
        self._verified_spec = None
        self._worker = None
        self.session = None
        try:
            if session_factory is None:
                self._worker = WindowWorker(artifact)
            else:
                # Explicit test injection remains in-process. Production never
                # calls this seam or passes unverified model bytes to native code.
                self.session = session_factory(artifact)
                if self.session.get_providers() != ["CPUExecutionProvider"]:
                    raise PhaseEngineUnavailable("Window model must use CPU only")
                _validate_nodes(self.session.get_inputs(), INPUT_SHAPES)
                _validate_nodes(self.session.get_outputs(), OUTPUT_SHAPES, dynamic_output=True)
                self.infer(Image.new("RGB", (384, 96), "white"))
        except Exception:
            self.close()
            raise PhaseEngineUnavailable("Local window model unavailable") from None

    @property
    def available(self):
        return self._worker.available if self._worker is not None else self.session is not None

    @property
    def verified_spec(self):
        # Only the trusted configured loader binds checked artifact + manifest
        # bytes. A constructor, synthetic session or claimed model ID cannot.
        with self._identity_lock:
            return self._verified_spec

    @property
    def qualification_guard(self):
        return self._identity_lock

    def close(self):
        with self._identity_lock:
            self._verified_spec = None
            if self._worker is not None:
                self._worker.close()
            self.session = None

    def infer(self, strip, deadline=None):
        try:
            red, green, blue = strip.split()
            gray = ImageChops.darker(ImageChops.darker(red, green), blue)
            pixels = gray.resize((384, 96), Image.Resampling.BILINEAR)
            if self._worker is not None:
                return self._worker.infer(pixels.tobytes(), deadline)
            import numpy as np
            tensor = np.asarray(pixels, dtype=np.float32)[None, None, :, :] / np.float32(255)
            return _validated_outputs(self.session.run(list(OUTPUT_SHAPES), {"window": tensor}))
        except Exception:
            raise PhaseEngineUnavailable("Window diagnostic inference unavailable") from None

    def recognize_reference(self, image, configuration, deadline):
        """Consume only a verified saved reference or aligned reference-space observation."""
        frame, geometry = confirmed_geometry(configuration)
        digits = geometry["digits"]
        def all_rejected(reason):
            return tuple(WindowDiagnosticObservation(r["id"],r["exponent"],_unreadable(reason)) for r in digits)
        try:
            strip, regions = _strip(image, frame, digits)
        except ValueError:
            return all_rejected("window_geometry_invalid")
        if time.monotonic() >= deadline:
            return all_rejected("phase_engine_unavailable")
        try:
            outputs = self.infer(strip, deadline)
        except PhaseEngineUnavailable:
            return all_rejected("phase_engine_unavailable")
        if time.monotonic() >= deadline:
            return all_rejected("phase_engine_unavailable")
        presence = outputs["presence"]
        centers = []
        invalid = []
        for i in range(96):
            # Equal neighboring maxima deliberately remain separate ambiguous
            # detections rather than silently selecting the strongest one.
            if (_sigmoid(presence[i]) < .75 or (i and presence[i] < presence[i-1])
                    or (i < 95 and presence[i] < presence[i+1])):
                continue
            offset = float(outputs["center_offset"][i])
            if not -.5 <= offset <= .5:
                region=_localized_invalid_peak(regions,i,offset)
                if region is None:return all_rejected("window_center_ambiguous")
                raw_candidate,raw_confidence,raw_top_score,raw_reason=_raw_class(outputs["digit"][:,i])
                invalid.append((region,InvalidPeak(i,offset,_sigmoid(presence[i]),raw_candidate,raw_top_score,raw_reason)))
            else:
                centers.append((i+.5+offset, i))
        # A local recovery is allowed only for eight rollers with exactly
        # eight accounted-for peaks, one per region, one invalid.
        invalid_by_id={}
        if invalid:
            if len(regions)!=8 or len(invalid)!=1 or len(centers)!=7:
                return all_rejected("window_center_ambiguous")
            region,peak=invalid[0]
            for r in regions:
                matches=[x for x,i in centers if r.left<=x*4<r.right]
                if r==region:
                    if matches:return all_rejected("window_center_ambiguous")
                elif len(matches)!=1 or abs(matches[0]*4-(r.left+r.right)/2)>.35*(r.right-r.left):
                    return all_rejected("window_center_ambiguous")
            invalid_by_id[region.region_id]=peak
        result = []
        for region in regions:
            span = region.right-region.left
            middle = (region.left+region.right)/2
            matching = [(center*4, i) for center,i in centers if region.left <= center*4 < region.right]
            raw_candidate = raw_confidence = center_presence = center_index = raw_top_score = raw_reason = None
            center_offset=None
            invalid_peak=invalid_by_id.get(region.region_id)
            if invalid_peak is not None:
                evidence=_unreadable("window_center_offset_invalid")
            elif len(matching) > 1:
                evidence = _unreadable("window_center_ambiguous")
            elif len(matching) != 1 or abs(matching[0][0]-middle) > .35*span:
                evidence = _unreadable("window_center_unmatched")
            else:
                i = matching[0][1]
                center_presence,center_index = _sigmoid(presence[i]),i
                center_offset=float(outputs["center_offset"][i])
                evidence = _phase_evidence(outputs["digit"][:,i],outputs["phase"][:,i])
                raw_candidate,raw_confidence,raw_top_score,raw_reason = _raw_class(outputs["digit"][:,i])
            result.append(WindowDiagnosticObservation(region.region_id,region.exponent,evidence,
                                                       raw_candidate,raw_confidence,center_presence,center_index,len(centers)+len(invalid),
                                                       raw_top_score,raw_reason,invalid_peak,center_offset))
        return tuple(result)


def configured_window_model():
    """Opt-in is a local trusted installer setting, never an API action."""
    digest = os.environ.get(MANIFEST_ENV)
    if not digest:
        return None
    try:
        spec, raw = load_package(PACKAGE_DIR, digest)
        model = WindowDiagnosticModel(spec, raw)
        with model.qualification_guard:
            model._verified_spec = spec
        return model
    except PhaseEngineUnavailable:
        # Never log operator paths, model metadata, or native exception text.
        return None
