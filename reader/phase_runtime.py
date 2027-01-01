"""Explicitly qualified phase acquisition adapter for the scheduler vision seam.

No camera, scheduler lifecycle, persistence or publishing here. The default
adapter is diagnostic-only; a caller must inject a qualification bound to
the exact engine instance and persisted fence before even candidate quality
is populated. No built-in physical qualification is asserted.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
import io
import hashlib
import json
import math
import re
from threading import RLock
import time
from typing import Callable

from PIL import Image, ImageDraw, ImageOps

from .alignment import AlignmentResult, align_reference, _prepare_alignment_reference, _PreparedAlignmentReference
from .attempt_timing import profile_stage
from .calibration import CalibrationError, NORMALIZED, OrientationFrame
from .consensus import Decision, Policy, Provisional, Reason, RegionEvidence, Status
from .dial_calibration import CalibratedDialEvidence, recognize_calibrated_dials
from .images import ImageError, VerifiedJpeg, verify_jpeg, MAX_IMAGE_BYTES
from .phase_carry import PhaseAttempt, PhaseFrame, PhaseResolution, WheelObservation, resolve_phase_burst
from .reading_store import AttemptFence
from .region_crop import confirmed_geometry
from .vision import oriented_image, static_anchor_tuples
from .volume import MAX_VOLUME_ML
from .wheel_phase import PhaseEngineUnavailable, PhasePolicy, WheelPhaseEngine, WheelPhaseEvidence, recognize_wheel_phase


class PhaseAdapterConflict(ValueError):
    """The supplied configuration/reference is not the prepared fence."""


@dataclass(frozen=True)
class PhaseQualification:
    """External, explicitly reviewed physical/model qualification.

    Scores are supplied by reviewed domain policy, not cast from raw
    correlation or heuristic dial contrast. Binding is exact and deliberately
    expires on any relevant configuration/acquisition change. No built-in
    policy asserts real hardware accuracy.
    """
    engine: WheelPhaseEngine
    calibration_revision: str
    acquisition_revision: str
    alignment_score: Callable[[AlignmentResult], int | None]
    dial_score: Callable[[CalibratedDialEvidence], int | None]


@dataclass(frozen=True)
class _Crop:
    id: str
    cell: tuple[int,int,int,int]       # left,top,right,bottom pixel edges
    context: tuple[int,int,int,int]    # full real doubled wheel or exact dial
    wheel: bool


@dataclass(frozen=True)
class PhaseObservedFrame:
    frame: PhaseFrame
    image_digest: str
    overlay: VerifiedJpeg | None
    reason: str
    _owner: object = field(repr=False,compare=False)
    _qualification: PhaseQualification | None = field(repr=False,compare=False)
    _epoch: int = field(repr=False,compare=False)


def _deadline(value):
    if time.monotonic()>=value:
        raise TimeoutError("Phase vision deadline expired")


def _corners(box):
    left,top,right,bottom=box
    return ((left,top),(right,top),(left,bottom),(right,bottom))


def _inside(frame:OrientationFrame,x,y,margin):
    if not margin<=x<=frame.width-margin or not margin<=y<=frame.height-margin:
        return False
    rx,ry=frame.to_raw(x,y)
    return margin<=rx<=frame.raw_width-margin and margin<=ry<=frame.raw_height-margin


def _pixel_box(frame,rect):
    x,y,w,h=(rect[k] for k in ("x","y","width","height"))
    return (x*frame.width//NORMALIZED,y*frame.height//NORMALIZED,
            ((x+w)*frame.width+NORMALIZED-1)//NORMALIZED,
            ((y+h)*frame.height+NORMALIZED-1)//NORMALIZED)


def _plan(frame,geometry):
    items=[]
    for kind,regions in (("wheel",geometry["digits"]),("dial",geometry["dials"])):
        for region in regions:
            cell=_pixel_box(frame,region["rect"])
            left,top,right,bottom=cell
            if kind=="wheel":
                width=right-left
                height=bottom-top
                if not 24<=width<=512 or not 32<=height<=512 or not .4<=width/height<=.9:
                    return None,"unsupported_phase_crop"
                near=left-width//2
                context=(near,top,near+2*width,bottom)
            else:
                context=cell
            # Actual source, not expanded canvas padding; account for the
            # configured orientation resampling support at reference edges.
            if not all(_inside(frame,x,y,2) for x,y in _corners(context)):
                return None,"context_outside_reference" if kind=="wheel" else "dial_outside_reference"
            items.append(_Crop(region["id"],cell,context,kind=="wheel"))
    return tuple(items),"ok"


def _window_plan(frame,geometry):
    # The window model consumes the bounding strip, including gaps between
    # calibrated wheel cells. Mask and verify the whole strip, not just cells.
    boxes=[_pixel_box(frame,region["rect"]) for region in geometry["digits"]]
    if not boxes:
        return None,"window_geometry_invalid"
    strip=(min(b[0] for b in boxes),min(b[1] for b in boxes),
           max(b[2] for b in boxes),max(b[3] for b in boxes))
    if not all(_inside(frame,x,y,2) for x,y in _corners(strip)):
        return None,"context_outside_reference"
    parts=[_Crop("window",strip,strip,True)]
    for region in geometry["dials"]:
        cell=_pixel_box(frame,region["rect"])
        if not all(_inside(frame,x,y,2) for x,y in _corners(cell)):
            return None,"dial_outside_reference"
        parts.append(_Crop(region["id"],cell,cell,False))
    return tuple(parts),"ok"


def _mask(frame,box):
    left,top,right,bottom=box
    x=left*NORMALIZED//frame.width
    y=top*NORMALIZED//frame.height
    r=(right*NORMALIZED+frame.width-1)//frame.width
    b=(bottom*NORMALIZED+frame.height-1)//frame.height
    return x,y,r-x,b-y


class _ReferenceAlignmentCache:
    """Single process-local entry of immutable static samples, not image pixels.

    Only used after exact current configuration/geometry validation and JPEG
    digest verification. A changing reference, orientation, geometry, meter,
    generation, source or context plan cannot hit an earlier entry. The lock
    covers only lookup/replacement, not expensive image preparation; two
    concurrent misses may independently prepare bounded samples.
    """
    def __init__(self):
        self._lock=RLock()
        self._entry=None

    def get(self,key):
        with self._lock:
            if self._entry is not None and self._entry[0]==key:
                return self._entry[1]
            self._entry=None
            return None

    def put(self,key,value):
        if type(value) is not _PreparedAlignmentReference:
            return
        with self._lock:
            self._entry=(key,value)


_REFERENCE_ALIGNMENT_CACHE=_ReferenceAlignmentCache()


def _reference_alignment_key(reference,configuration,frame,geometry,plan_builder,masks,anchors=()):
    # Confirmed geometry is normalized by confirmed_geometry, including IDs,
    # exponents and dial centers/direction. Include revisions, meter and source
    # identity as well, even when the effective static mask stays the same.
    # Only ordinary bounded scalar identity fields enter the cache.
    meter,source=configuration.get("id"),configuration.get("source_id")
    revisions=tuple(configuration.get(k) for k in (
        "revision","source_revision","geometry_revision","confirmed_geometry_revision"))
    if (any(v is not None and (type(v) is not str or len(v)>64) for v in (meter,source))
            or any(v is not None and (type(v) is not int or not 0<=v<=2**63-1) for v in revisions)):
        return None
    orientation=configuration["orientation"]
    return (meter,source,revisions,reference.digest,reference.width,reference.height,
            orientation["quarter_turns"],orientation["fine_millidegrees"],frame,
            json.dumps(geometry,sort_keys=True,separators=(",",":")),plan_builder,masks,anchors)


def _cached_reference_alignment(reference,configuration,frame,geometry,plan_builder,masks,anchors=()):
    # Unlike a SHA-keyed lookup alone, every hit still validates the supplied
    # immutable JPEG bytes against their declared identity. A forged digest
    # never turns into a previously verified reference.
    if (len(reference.data)>MAX_IMAGE_BYTES or hashlib.sha256(reference.data).hexdigest()!=reference.digest):
        raise ImageError("image_invalid","Reference image identity mismatch",422)
    key=(_reference_alignment_key(reference,configuration,frame,geometry,plan_builder,masks,anchors)
         if type(reference) is VerifiedJpeg and type(reference.data) is bytes
         and type(reference.digest) is str and type(reference.width) is int and type(reference.height) is int else None)
    prepared=_REFERENCE_ALIGNMENT_CACHE.get(key) if key is not None else None
    if prepared is None:
        upright_ref=oriented_image(reference,configuration["orientation"])
        prepared=_prepare_alignment_reference(upright_ref,masks,
            lambda x,y,margin:_inside(frame,x,y,margin),**({"static_anchors":anchors} if anchors else {}))
        if key is not None:
            _REFERENCE_ALIGNMENT_CACHE.put(key,prepared)
    return prepared


def _resample_aligned(upright_obs,c,s,ox,oy):
    # Pillow's RGB bicubic affine identity samples every exact original pixel.
    # Avoid a redundant full-canvas resample only for the literal identity;
    # every nonzero displacement/rotation uses the original implementation.
    if c==1 and s==0 and ox==0 and oy==0:
        return upright_obs
    return upright_obs.transform(upright_obs.size,Image.Transform.AFFINE,
                                (c,-s,ox,s,c,oy),resample=Image.Resampling.BICUBIC,
                                fillcolor=(0,0,0))


def align_phase_observation(reference:VerifiedJpeg,observation:VerifiedJpeg,configuration:dict):
    """Align actual doubled wheel contexts and dials, never canvas padding."""
    return _align_context_observation(reference,observation,configuration,_plan)


def align_window_observation(reference:VerifiedJpeg,observation:VerifiedJpeg,configuration:dict,*,on_oriented=None):
    """Align the full real window strip; optional diagnostic observes exact upright pixels."""
    return _align_context_observation(reference,observation,configuration,_window_plan,on_oriented=on_oriented)


def _align_context_observation(reference,observation,configuration,plan_builder,*,on_oriented=None):
    """Mask and verify every sampled changing context, with common transform bounds."""

    try:
        frame,geometry=confirmed_geometry(configuration)
        if configuration["reference"]!={"digest":reference.digest,"width":reference.width,"height":reference.height}:
            return AlignmentResult(False,"unconfirmed_reference"),None,None
        if (reference.width,reference.height)!=(observation.width,observation.height):
            return AlignmentResult(False,"unsupported_canvas"),None,None
        plan,reason=plan_builder(frame,geometry)
        if plan is None:
            return AlignmentResult(False,reason),None,None
        masks=tuple(_mask(frame,p.context) for p in plan)
        anchors=static_anchor_tuples(configuration.get("static_anchors",[]),frame)
        prepared=(_cached_reference_alignment(reference,configuration,frame,geometry,plan_builder,masks,anchors)
                  if anchors else _cached_reference_alignment(reference,configuration,frame,geometry,plan_builder,masks))
        upright_obs=oriented_image(observation,configuration["orientation"])
        if on_oriented is not None:
            # Capture only the actual immutable live image reference. An
            # optional diagnostic callback cannot change alignment policy.
            try:on_oriented(upright_obs)
            except Exception:pass
    except (CalibrationError,ImageError,KeyError,AttributeError,TypeError):
        return AlignmentResult(False,"invalid_reference"),None,None
    if isinstance(prepared,AlignmentResult):
        return prepared,None,None
    result=align_reference(prepared,upright_obs,variable_rects=masks,
                           source_contains=lambda x,y,margin:_inside(frame,x,y,margin),**({"static_anchors":anchors} if anchors else {}))
    if not result.accepted:
        return result,None,None
    if (any(type(v) not in (int,float) or not math.isfinite(v) for v in (result.dx,result.dy,result.clockwise_degrees))
            or abs(result.clockwise_degrees)>2 or math.hypot(result.dx,result.dy)>.025*min(frame.width,frame.height)):
        return AlignmentResult(False,"invalid_alignment_transform"),None,None
    c,s=math.cos(math.radians(result.clockwise_degrees)),math.sin(math.radians(result.clockwise_degrees))
    cx,cy=frame.width/2,frame.height/2
    ox,oy=cx-c*cx+s*cy+result.dx,cy-s*cx-c*cy+result.dy
    # Pixel-edge transform from reference into observation canvas. Both
    # orientation and registration can resample; reserve six
    # source pixels conservatively for combined rotated bicubic support,
    # prohibit clipping/padding on any crop.
    for item in plan:
        if not all(_inside(frame,c*x-s*y+ox,s*x+c*y+oy,6) for x,y in _corners(item.context)):
            return AlignmentResult(False,"context_outside_observation" if item.wheel else "dial_outside_observation"),None,None
    aligned=_resample_aligned(upright_obs,c,s,ox,oy)
    return result,aligned,plan


class _DeadlineWheelEngine:
    def __init__(self,engine,deadline):
        self.engine,self.deadline=engine,deadline

    def infer(self,cell,context):
        if time.monotonic()>=self.deadline:
            raise PhaseEngineUnavailable("Phase vision deadline expired")
        result=self.engine.infer(cell,context)
        if time.monotonic()>=self.deadline:
            raise PhaseEngineUnavailable("Phase vision deadline expired")
        return result


def _overlay(observation,aligned,plan,reason):
    if aligned is None:
        with Image.open(io.BytesIO(observation.data),formats=["JPEG"]) as raw:
            preview=ImageOps.exif_transpose(raw).convert("RGB")
    else:
        preview=aligned.copy()
    original_size=preview.size
    preview.thumbnail((1024,1024),Image.Resampling.LANCZOS)
    draw=ImageDraw.Draw(preview)
    if aligned is not None and plan:
        sx,sy=preview.width/original_size[0],preview.height/original_size[1]
        def coordinates(box):
            return tuple(round(v*(sx if i%2==0 else sy)) for i,v in enumerate(box))
        for item in plan:
            if item.wheel:
                draw.rectangle(coordinates(item.context),outline=(40,212,220),width=2)
            draw.rectangle(coordinates(item.cell),outline=(255,200,40),width=2)
    draw.rectangle((0,0,preview.width,18),fill=(28,33,36))
    draw.text((4,3),"Phase diagnostic only: "+reason[:48],fill="white")
    data=io.BytesIO()
    preview.save(data,"JPEG",quality=80,exif=b"")
    return verify_jpeg(data.getvalue())


def _quality(value):
    return value if type(value) is int and 0<=value<=1_000_000 else None


class _PhaseLease:
    """Callable qualification lease with a synchronous durable-commit guard."""
    def __init__(self,lock,check):
        self._lock,self._check=lock,check

    def __call__(self):
        with self._lock:
            return self._check()

    def guard(self):
        return self._lock

class PhaseVision:
    """Two-stage per-frame optical evidence then complete-burst carry resolver.

    Constructor defaults to unqualified. A reviewed code caller must provide
    a matching PhaseQualification; no HTTP/config field turns this on.
    """
    def __init__(self,engine:WheelPhaseEngine,qualification:PhaseQualification|None=None):
        self._commit_lock=RLock()
        self._engine,self._qualification=engine,qualification
        self._epoch=0
        self._owner=object()

    @property
    def engine(self):
        with self._commit_lock:
            return self._engine

    @engine.setter
    def engine(self,value):
        with self._commit_lock:
            self._engine=value
            self._epoch+=1

    @property
    def qualification(self):
        with self._commit_lock:
            return self._qualification

    @qualification.setter
    def qualification(self,value):
        with self._commit_lock:
            self._qualification=value
            self._epoch+=1

    def _qualification_snapshot(self):
        with self._commit_lock:
            return self._qualification,self._engine,self._epoch

    def _qualification_matches(self,qualification,engine,epoch):
        with self._commit_lock:
            return self._qualification is qualification and self._engine is engine and self._epoch==epoch

    @staticmethod
    def _qualified(fence,q,engine):
        return (isinstance(q,PhaseQualification) and q.engine is engine
                and q.calibration_revision==fence.snapshot.calibration_revision
                and q.acquisition_revision==fence.snapshot.acquisition_revision
                and callable(q.alignment_score) and callable(q.dial_score))

    @staticmethod
    def _check_fence(reference,config,fence):
        try:
            frame,geometry=confirmed_geometry(config)
            regions=tuple((item["id"],10**(item["exponent"]+6),kind)
                          for kind,items in (("roller",geometry["digits"]),("dial",geometry["dials"])) for item in items)
            configured=tuple((r.id,r.weight_ml,r.kind) for r in fence.layout.regions)
            if (not isinstance(fence,AttemptFence) or config["id"]!=fence.snapshot.meter_id
                    or config["revision"]!=fence.generation or config["source_revision"]!=fence.source_revision
                    or config["geometry_revision"]!=fence.geometry_revision
                    or config["reference"]!={"digest":reference.digest,"width":reference.width,"height":reference.height}
                    or reference.digest!=fence.reference_digest or regions!=configured
                    or fence.layout.calibration_revision!=fence.snapshot.calibration_revision
                    or config["operation"]["enabled"] is not True):
                raise PhaseAdapterConflict("Prepared phase reference or configuration changed")
        except (KeyError,AttributeError,CalibrationError,TypeError):
            raise PhaseAdapterConflict("Prepared phase reference or configuration changed") from None

    def observe(self,reference:VerifiedJpeg,observation:VerifiedJpeg,config:dict,fence:AttemptFence,
                *,sequence:int,observed_at_ms:int,deadline:float|None=None,make_overlay:bool=True)->PhaseObservedFrame:
        deadline=time.monotonic()+15 if deadline is None else deadline
        _deadline(deadline)
        with profile_stage("preparation"):
            self._check_fence(reference,config,fence)
            capture_id=fence.capture_id(sequence)
            if type(observed_at_ms) is not int or not 0<=observed_at_ms<=MAX_VOLUME_ML:
                raise PhaseAdapterConflict("Invalid capture timestamp")
            if verify_jpeg(observation.data)!=observation:
                raise PhaseAdapterConflict("Observation identity changed")
            alignment,aligned,plan=align_phase_observation(reference,observation,config)
        _deadline(deadline)
        qualification,phase_engine,epoch=self._qualification_snapshot()
        qualified=self._qualified(fence,qualification,phase_engine)
        score=_quality(qualification.alignment_score(alignment)) if qualified and alignment.accepted else None
        wheels=[]
        if aligned is not None:
            engine=_DeadlineWheelEngine(phase_engine,deadline)
            for item in plan:
                if not item.wheel:
                    continue
                _deadline(deadline)
                with profile_stage("recognition"):
                    cell=aligned.crop(item.cell)
                    context=aligned.crop(item.context)
                    evidence=recognize_wheel_phase(cell,context,engine,PhasePolicy(),alignment_valid=True)
                wheels.append(WheelObservation(item.id,evidence))
        else:
            wheels.extend(WheelObservation(r["id"],WheelPhaseEvidence("unreadable",alignment.reason))
                          for r in config["digits"])
        _deadline(deadline)
        with profile_stage("recognition"):
            dials=recognize_calibrated_dials(aligned,config)
        settled=[]
        for dial in dials.regions:
            known=dial.status=="candidate" and dial.contribution_ml is not None
            quality=_quality(qualification.dial_score(dial)) if qualified and alignment.accepted and known else None
            settled.append(RegionEvidence(dial.region_id,dial.contribution_ml,quality,
                                          "resolved" if known and quality is not None else "unknown"))
        # Never combine evidence scored under two qualification objects or
        # two engine instances during the same expensive observation.
        qualified=qualified and self._qualification_matches(qualification,phase_engine,epoch)
        if not qualified:
            score=None
            settled=[replace(item,confidence_ppm=None,status="unknown") for item in settled]
        reason=alignment.reason if aligned is None else ("phase_candidates" if qualified else "phase_unqualified")
        overlay=_overlay(observation,aligned,plan,reason) if make_overlay else None
        _deadline(deadline)
        frame=PhaseFrame(fence.snapshot.meter_id,fence.snapshot.calibration_revision,fence.snapshot.acquisition_revision,
                         capture_id,sequence,observed_at_ms,tuple(wheels),tuple(settled),score)
        return PhaseObservedFrame(frame,observation.digest,overlay,reason,self._owner,
                                  qualification if qualified else None,epoch)

    def qualification_lease(self,fence:AttemptFence,observed:tuple[PhaseObservedFrame,...])->Callable[[],bool]:
        """Capture a small revocation fence for acceptance/provisional commit.

        The caller combines it with the scheduler lifetime lease inside the
        existing durable record transaction. The closure holds no images or
        observed frames. Rejected diagnostics need only the ordinary lease.
        """
        qualification,engine,epoch=self._qualification_snapshot()
        valid=(self._qualified(fence,qualification,engine)
               and isinstance(observed,tuple)
               and len(observed)==fence.last_sequence-fence.first_sequence+1
               and all(isinstance(o,PhaseObservedFrame) and o._owner is self._owner
                       and o._qualification is qualification and o._epoch==epoch
                       and o.frame.meter_id==fence.snapshot.meter_id
                       and o.frame.calibration_revision==fence.snapshot.calibration_revision
                       and o.frame.acquisition_revision==fence.snapshot.acquisition_revision
                       and o.frame.capture_sequence==fence.first_sequence+i
                       and o.frame.capture_id==fence.capture_id(fence.first_sequence+i)
                       for i,o in enumerate(observed)))
        return _PhaseLease(self._commit_lock,lambda: valid and self._qualification_matches(qualification,engine,epoch))

    def resolve(self,fence:AttemptFence,observed:tuple[PhaseObservedFrame,...],policy:Policy,
                *,started_at_ms:int,completed_at_ms:int,clock_verified:bool,
                provisional:Provisional|None=None)->PhaseResolution:
        """Check reservation/capture independence, then resolve complete burst."""
        def reject(reason):
            return PhaseResolution(Decision(Status.REJECTED,reason,fence.snapshot.watermark),reason.value)
        if (not isinstance(observed,tuple) or len(observed)!=policy.frame_count
                or len(observed)!=fence.last_sequence-fence.first_sequence+1):
            return reject(Reason.INCOMPLETE_BURST)
        for index,o in enumerate(observed):
            if (not isinstance(o,PhaseObservedFrame) or o._owner is not self._owner
                    or not isinstance(o.image_digest,str) or not re.fullmatch(r"[a-f0-9]{64}",o.image_digest)
                    or o.frame.capture_sequence!=fence.first_sequence+index
                    or o.frame.capture_id!=fence.capture_id(fence.first_sequence+index)
                    or o.frame.meter_id!=fence.snapshot.meter_id
                    or o.frame.calibration_revision!=fence.snapshot.calibration_revision
                    or o.frame.acquisition_revision!=fence.snapshot.acquisition_revision):
                return reject(Reason.CAPTURE_IDENTITY)
        if len({o.image_digest for o in observed})!=len(observed):
            return reject(Reason.REPLAY)
        # Re-evaluate the exact qualification at the burst boundary. Even
        # a frame produced under an earlier qualification is not acceptable
        # if that qualification has since changed or disappeared.
        qualification,phase_engine,epoch=self._qualification_snapshot()
        qualified=self._qualified(fence,qualification,phase_engine) and all(o._qualification is qualification and o._epoch==epoch for o in observed)
        if not qualified:
            frames=tuple(replace(o.frame,alignment_ppm=None) for o in observed)
        else:
            frames=tuple(o.frame for o in observed)
        result=resolve_phase_burst(fence.snapshot,fence.layout,
                   PhaseAttempt(frames,started_at_ms,completed_at_ms,clock_verified),policy,provisional)
        if qualified and not self._qualification_matches(qualification,phase_engine,epoch):
            # A revocation racing burst resolution also fails closed; the
            # caller must re-evaluate under an entirely fresh qualification.
            return reject(Reason.CARRY)
        return result
