"""Bounded acquisition orchestration for #9. Not a running service or publisher.

The application owns the lifecycle, persisted enable flag and refreshes after
configuration/source mutation. Only a qualified external clock and recognition
policy may authorize a complete frame. Default local optical evidence is
inspectable but not qualified to accept physical readings. No HA/MQTT calls.
"""
from __future__ import annotations

import asyncio
import io
import json
import math
import time
import threading
import logging
from dataclasses import dataclass, replace
from contextlib import nullcontext, contextmanager, ExitStack
from typing import Callable

from PIL import Image, ImageDraw

from .attempt_timing import AttemptStageTimer, attempt_profile, profile_stage
from .camera import CameraError, CameraPolicy, fetch_jpeg
from .consensus import Attempt, Decision, Frame, Policy, Provisional, Reason, RegionEvidence, Status, evaluate_burst
from .dial_calibration import recognize_calibrated_dials
from .digit_calibration import recognize_calibrated_digits
from .images import ImageError, VerifiedJpeg, verify_jpeg, likely_camera_row_discontinuity
from .reading_store import AttemptFence, DiagnosticPair, OpticalDiagnosticHint, ReadingConflict, ReadingStore, MAX_ATTEMPT_DURATION_MS
from .roller import EngineUnavailable, RollerPolicy
from .scheduler import AttemptContext, AttemptFailure, AttemptOutcome, CapturedFrame, Clock, Evaluation, GuardedLease, MeterPlan, MonotonicClock, PreparedAttempt, Scheduler, SchedulerLimits
from .vision import align_observation
from .phase_runtime import PhaseVision, align_window_observation
from .window_model import WindowDiagnosticObservation
from .digit_evidence import (CapturedDigitEvidence, PendingDigitEvidence,
                             MAX_PENDING_ALIGNED_BYTES, capture_digit_evidence,capture_aligned_sheet)
from .window_operational import operational_model_supported, operational_regions,observed_digits,last_center_observations,LastCenterObservation,roller_observations,RollerObservation,roller_bounds
from .physics_context import Context as PhysicsContext,Capture as ContextCapture,Digit as ContextDigit,operational_limits,native_attempt,context_proof
from .last_center import LastCenterContext,Capture as LastCenterCapture,last_center_proof,native_attempt as last_center_attempt
from .manual_bootstrap import BootstrapContext,bootstrap_proof
from .roller_corroboration import RollerContext,Capture as RollerCapture,roller_proof,native_attempt as roller_attempt
from .operational_identity import OperationalIdentity, V2_OPERATIONAL_POLICY,V2_CONTEXT_POLICY,V2_LAST_CENTER_POLICY,V2_ROLLER_POLICY,V2_BOOTSTRAP_POLICY, operational_layout_supported
from .host_clock import HostClockSampler, HOST_CLOCK_POLICY_ID
from .wheel_phase import WheelPhaseEvidence
from .store import MAX_ENABLED_METERS
from .volume import parse_m3, MAX_VOLUME_ML
from .learning_store import LearningStore
from .r3_primary import R3PrimaryVision,R3Pending,make_burst,direct_decision,pair_decision,digests_of,policy_for,CONFIRM_DELAY_SECONDS
from .operational_identity import R3_SINGLE_POLICY_ID


@dataclass(frozen=True)
class ClockSample:
    utc_ms: int
    monotonic: float
    verified: bool = False

    def __post_init__(self):
        if (type(self.utc_ms) is not int or not 0 <= self.utc_ms <= MAX_VOLUME_ML
                or type(self.monotonic) not in (int, float) or not math.isfinite(self.monotonic)
                or type(self.verified) is not bool):
            raise ValueError("Invalid clock sample")


def system_sample() -> ClockSample:
    # A wall-clock value alone is not evidence that the clock is trustworthy.
    return ClockSample(time.time_ns() // 1_000_000, time.monotonic())


@dataclass(frozen=True)
class FrameEvidence:
    regions: tuple[RegionEvidence, ...]
    alignment_ppm: int | None
    carry_coherent: bool
    wrap_side: str | None = None
    overlay: VerifiedJpeg | None = None
    registration_gate: bool = False


@dataclass(frozen=True)
class WindowDiagnosticEvidence(FrameEvidence):
    """Display metadata separate from native raw/registration evidence."""
    optical_hint: OpticalDiagnosticHint | None = None
    digit_evidence: PendingDigitEvidence | None = None
    context_digits: tuple[ContextDigit,...] | None = None
    last_center_evidence: LastCenterObservation | None = None
    roller_evidence: RollerObservation | None = None


@dataclass(frozen=True)
class _Prepared:
    fence: AttemptFence
    config_json: str
    policy: Policy
    started: ClockSample
    timings: AttemptStageTimer
    clock_provider: object = None
    clock_epoch: int = 0
    clock_lease: Callable[[],bool] | None = None
    learning_token: int | None = None

    @property
    def config(self):
        return json.loads(self.config_json)


@dataclass(frozen=True)
class _Observation:
    image: VerifiedJpeg
    sample: ClockSample
    sequence: int


class _CompositeLease:
    """Fixed-order gate collection; optional ungated checks share held gates."""
    def __init__(self,*leases,checks=()):
        self.leases,self.checks=leases,checks

    def __call__(self):
        return all(check() for check in (*self.leases,*self.checks))

    @contextmanager
    def guard(self):
        with ExitStack() as stack:
            for lease in self.leases:
                guard=getattr(lease,"guard",None)
                if callable(guard):stack.enter_context(guard())
            yield


@dataclass(frozen=True)
class _BoundProvisional:
    evidence: Provisional
    lease: Callable[[],bool]
    digests: tuple[str,...]


@dataclass(frozen=True)
class _Evaluated:
    decision: Decision
    completed: ClockSample
    diagnostic: DiagnosticPair | None
    adapter_lease: Callable[[],bool] | None = None
    provenance: OperationalIdentity | None = None
    accepted_digests: tuple[str,...] = ()
    digit_pending: tuple[PendingDigitEvidence,...] = ()
    physics_context: PhysicsContext | None = None
    clock_monotonic_ms: int | None = None
    last_center_context: LastCenterContext | None = None
    roller_context: RollerContext | None = None
    bootstrap_context: BootstrapContext | None = None
    learning_clock_qualified: bool | None = None
    learning_policy: Policy | None = None
    pilot_frames: tuple[Frame,...] = ()
    pilot_lease: Callable[[],bool] | None = None
    r3_proof: dict | None = None
    r3_frames: tuple = ()
    r3_spec: object = None
    r3_crop_inputs: tuple = ()
    r3_pipeline_inputs: tuple = ()


async def _blocking(fn, *args, **kwargs):
    """Never detach a SQLite/image worker after cancellation or timeout."""
    task=asyncio.create_task(asyncio.to_thread(fn,*args,**kwargs))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        while not task.done():
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                continue
            except Exception:
                break
        if not task.cancelled():task.exception()
        raise


def _diagnostic_overlay(observation: VerifiedJpeg, aligned: Image.Image | None, config: dict, reason: str,
                        *, raw_digits: dict[str, int | None] | None = None, v2_observation: bool = False) -> VerifiedJpeg:
    # The original always remains a separate retained image. A failed
    # alignment must never be displayed in the recognition view as raw pixels.
    if aligned is None:
        preview=Image.new("RGB",(640,360),(28,33,36))
        draw=ImageDraw.Draw(preview)
        draw.text((22,144),"No aligned recognition image",fill="white")
        draw.text((22,170),"Ausrichtung nicht verfuegbar. Originalbild separat ansehen.",fill="white")
    else:
        preview=aligned.copy()
    preview.thumbnail((1024,1024),Image.Resampling.LANCZOS)
    draw=ImageDraw.Draw(preview)
    if aligned is not None:
        for region in config["digits"]+config["dials"]:
            r=region["rect"]; w,h=preview.size
            coords=(r["x"]*w//1_000_000,r["y"]*h//1_000_000,(r["x"]+r["width"])*w//1_000_000,(r["y"]+r["height"])*h//1_000_000)
            draw.rectangle(coords,outline=(255,200,40),width=2)
            if raw_digits is not None and region["id"] in raw_digits:
                digit=raw_digits[region["id"]]
                draw.text((coords[0]+3,max(20,coords[1]+3)),"?" if digit is None else str(digit),
                          fill="white",stroke_width=2,stroke_fill="black")
    draw.rectangle((0,0,preview.width,18),fill=(28,33,36))
    heading="V2 observation: " if v2_observation else ("Diagnostic only: " if raw_digits is None else "Raw digit diagnostic only: ")
    draw.text((4,3),heading+reason[:48],fill="white")
    output=io.BytesIO();preview.save(output,"JPEG",quality=80,exif=b"")
    return verify_jpeg(output.getvalue())


class _DeadlineEngine:
    def __init__(self, engine, deadline):
        self.engine,self.deadline=engine,deadline
    def recognize(self,image):
        if time.monotonic()>=self.deadline:raise EngineUnavailable("Scheduled recognition deadline")
        return self.engine.recognize(image)


class LocalVision:
    """Run actual #5/#6/#7 optical seams; abstain without qualified resolver.

    Resolver is an explicit in-process policy, not HTTP input, and may only
    qualify contributions already produced by the actual component recognizers.
    Carry evidence must be explicitly proved by that resolver. Raw OCR score,
    alignment correlation and angle quality are not assumed probabilities.
    """
    def __init__(self, digit_engine, resolver=None):
        self.engine=digit_engine;self.resolver=resolver

    def __call__(self, reference, observation, config, *, deadline=None):
        deadline=time.monotonic()+15 if deadline is None else deadline
        with profile_stage("preparation"):
            alignment,aligned=align_observation(reference,observation,config)
        with profile_stage("recognition"):
            digits=recognize_calibrated_digits(aligned,config,_DeadlineEngine(self.engine,deadline),RollerPolicy())
            dials=recognize_calibrated_dials(aligned,config)
        items=digits.regions+dials.regions
        observed={i.region_id:i.contribution_ml for i in items}
        evidence=FrameEvidence(tuple(RegionEvidence(i.region_id,i.contribution_ml,None,"unknown") for i in items),None,False)
        if alignment.accepted and self.resolver is not None:
            proposed=self.resolver(alignment,digits,dials)
            # Never allow the resolver to fill a missing region or substitute
            # a different digit/amount from prior baseline or expected flow.
            if (isinstance(proposed,FrameEvidence) and len(proposed.regions)==len(items)
                    and len({r.region_id for r in proposed.regions})==len(items)
                    and all(r.region_id in observed and observed[r.region_id] is not None and r.contribution_ml==observed[r.region_id]
                            for r in proposed.regions)):
                evidence=proposed
        reason=alignment.reason if aligned is None else "local_recognition"
        overlay=_diagnostic_overlay(observation,aligned,config,reason)
        return FrameEvidence(evidence.regions,evidence.alignment_ppm,evidence.carry_coherent,evidence.wrap_side,overlay)


class WindowDiagnosticVision:
    """Opt-in observed-window diagnostics; no resolver or qualified output seam.

    The already prepared fence and bounded optical registration must be valid
    before model inference. Raw classifier output can annotate the retained
    diagnostic overlay, but all consensus contributions stay unknown.
    """
    def __init__(self,model):
        self.model=model

    def __call__(self,reference,observation,config,*,fence,deadline,make_overlay=True,sequence=None):
        return self._observe(reference,observation,config,fence=fence,deadline=deadline,
                             make_overlay=make_overlay,sequence=sequence,operational=False)

    def _observe(self,reference,observation,config,*,fence,deadline,make_overlay,sequence,operational):
        if time.monotonic()>=deadline:
            raise AttemptFailure("evaluation_timeout")
        with profile_stage("preparation"):
            PhaseVision._check_fence(reference,config,fence)
            if verify_jpeg(observation.data)!=observation:
                raise AttemptFailure("image_invalid")
            alignment,aligned,_=align_window_observation(reference,observation,config)
        if time.monotonic()>=deadline:
            raise AttemptFailure("evaluation_timeout")
        expected={region["id"]:region["exponent"] for region in config["digits"]}
        raw_digits={region_id:None for region_id in expected}
        reason=alignment.reason;complete=False;observed=()
        if alignment.accepted is not True:aligned=None
        if aligned is not None:
            with profile_stage("recognition"):
                observed=self.model.recognize_reference(aligned,config,deadline)
            if time.monotonic()>=deadline:
                raise AttemptFailure("evaluation_timeout")
            seen=set();valid=isinstance(observed,tuple)
            for item in observed if valid else ():
                if (not isinstance(item,WindowDiagnosticObservation)
                        or not isinstance(item.region_id,str) or item.region_id not in expected):
                    valid=False
                    continue
                if item.region_id in seen:
                    raw_digits[item.region_id]=None;valid=False
                    continue
                seen.add(item.region_id)
                if (type(item.exponent) is not int or item.exponent!=expected[item.region_id]
                        or not isinstance(item.evidence,WheelPhaseEvidence)
                        or item.evidence.status not in {"settled_candidate","transition_candidate","uncertain"}
                        or type(item.raw_candidate) is not int or not 0<=item.raw_candidate<=9
                        or type(item.raw_confidence) not in (int,float)
                        or not math.isfinite(item.raw_confidence) or not 0<item.raw_confidence<=1):
                    valid=False
                    continue
                raw_digits[item.region_id]=item.raw_candidate
            complete=(valid and bool(expected) and seen==set(expected)
                      and all(value is not None for value in raw_digits.values()) and not config["dials"])
            reason="unqualified window model"
            if all(value is None for value in raw_digits.values()):
                reason="window evidence unavailable"
        resolved=(operational_regions(observed,config,fence.layout) if operational and aligned is not None
                  and type(sequence) is int and fence.first_sequence<=sequence<=fence.last_sequence else None)
        raw_context=(observed_digits(observed,config,fence.layout) if operational and aligned is not None
                     and type(sequence) is int and fence.first_sequence<=sequence<=fence.last_sequence else None)
        last_center=(last_center_observations(observed,config,fence.layout)
                     if operational and aligned is not None and type(sequence) is int
                     and fence.last_sequence-fence.first_sequence+1==2
                     and fence.first_sequence<=sequence<=fence.last_sequence else None)
        if resolved is not None:
            # Use only the verified complete raw observations for the overlay.
            # The unqualified diagnostic phase head cannot hide or invent a
            # digit in this policy's observed candidate image.
            raw_digits={item.region_id:item.raw_candidate for item in observed}
            complete=True
            reason="raw visible digits"
        elif operational and aligned is not None:
            reason="V2 evidence incomplete or uncertain"
        if make_overlay:
            if resolved is not None:
                overlay=_diagnostic_overlay(observation,aligned,config,reason,raw_digits=raw_digits,v2_observation=True)
            else:
                overlay=_diagnostic_overlay(observation,aligned,config,reason,raw_digits=raw_digits)
        else:overlay=None
        if time.monotonic()>=deadline:
            raise AttemptFailure("evaluation_timeout")
        hint=None
        # Store only a complete raw optical summary of the actual retained
        # last frame. Do not mix frames, infer dials, or pass digits to consensus.
        if complete and overlay is not None and type(sequence) is int and sequence==fence.last_sequence:
            hint=OpticalDiagnosticHint(fence.capture_id(sequence),sequence,fence.snapshot.calibration_revision,
                fence.snapshot.acquisition_revision,observation.digest,overlay.digest,tuple(raw_digits.items()))
        regions=resolved if resolved is not None else tuple(RegionEvidence(region["id"],None,None,"unknown")
                                                           for region in config["digits"]+config["dials"])
        # Only retain the actual observation reference now; crop rendering,
        # JPEG encoding and metadata validation run after mandatory inference
        # and consensus, under the separately bounded recording path.
        detail=None
        if operational and type(sequence) is int:
            detail=PendingDigitEvidence(observation.digest,sequence,aligned is not None,
                                        alignment.reason,aligned,observed,resolved is not None)
        return WindowDiagnosticEvidence(regions,None,False,overlay=overlay,optical_hint=hint,
                                        registration_gate=operational and aligned is not None,digit_evidence=detail,context_digits=raw_context,last_center_evidence=last_center,
                                        roller_evidence=roller_observations(observed,config,fence.layout) if operational and aligned is not None else None)


class WindowOperationalVision(WindowDiagnosticVision):
    """Explicit pinned V2 only; unsupported layouts remain diagnostic-only.

    Optical contribution is gated on one actual raw class per registered
    region. The native consensus policy separately proves static burst
    agreement, trusted clock, physical flow, fresh capture identity and CAS.
    """
    def __init__(self,model,identity=V2_OPERATIONAL_POLICY):
        if identity!=V2_OPERATIONAL_POLICY or not operational_model_supported(model):
            raise ValueError("Unapproved operational window model")
        self._operational_model,self._identity=model,identity

    @property
    def model(self):return self._operational_model

    @property
    def identity(self):return self._identity

    def is_supported(self,config):
        return self.identity==V2_OPERATIONAL_POLICY and operational_model_supported(self.model) and operational_layout_supported(config)

    def qualification_lease(self):
        model,identity=self.model,self.identity
        return GuardedLease(lambda:self.model is model and self.identity==identity and operational_model_supported(model),
                            model.qualification_guard)

    def __call__(self,reference,observation,config,*,fence,deadline,make_overlay=True,sequence=None):
        return self._observe(reference,observation,config,fence=fence,deadline=deadline,
                             make_overlay=make_overlay,sequence=sequence,operational=self.is_supported(config))


def safe_camera(policy: CameraPolicy):
    """The existing private-network, redirect-free, bounded camera adapter."""
    async def capture(source):
        return await fetch_jpeg(source,policy)
    return capture


def _policy(config,fence):
    operation=config["operation"]
    return Policy(parse_m3(operation["max_rate_m3_per_hour"]),operation["frames_per_attempt"],900_000,900_000,
                  1000,120_000,120_000,86_400_000,min(MAX_VOLUME_ML,max(1,fence.layout.resolution_ml*10)),300_000,
                  min(MAX_VOLUME_ML,max(1,fence.layout.resolution_ml*2)))


def _clock_continuous(samples):
    start=samples[0]
    if not all(s.verified for s in samples):return False
    return all(b.utc_ms>=a.utc_ms and b.monotonic>=a.monotonic and
               abs((b.utc_ms-start.utc_ms)-(b.monotonic-start.monotonic)*1000)<=250
               for a,b in zip(samples,samples[1:]))


# Shared process-wide reserve: at most one optional worker and no queue,
# even across runtime replacement. It cannot consume mandatory image slots
# or the scheduler's default executor/record timeout.
_DIGIT_DETAIL_RESERVE=threading.Lock()
_DIGIT_DETAIL_BUDGET_SECONDS=1.0
_LEARNING_RESERVE=threading.Lock()
_LEARNING_BUDGET_SECONDS=1.0
_V3_SHADOW_RESERVE=threading.Lock()


class AcquisitionRuntime:
    def __init__(self,store,readings:ReadingStore,*,capture,recognize,clock:Clock|None=None,sample=system_sample,
                 image_slots:asyncio.Semaphore|None=None,vision_slots:asyncio.Semaphore|None=None,
                 limits:SchedulerLimits|None=None,grid_wall_ns:Callable[[],int]|None=time.time_ns,v3_shadow_digest=None,v3_shadow_threshold_env=None,v3_shadow_model_env=None,v3_shadow_profile_env=None,r3_fallback_pilot_env=None):
        self.store,self.readings,self.capture_adapter=store,readings,capture
        self._recognize_lock=threading.RLock()
        self._recognize,self._recognize_epoch=recognize,0
        self.clock=clock or MonotonicClock();self._sample,self._sample_epoch=sample,0
        self.image_slots=image_slots;self.vision_slots=vision_slots
        self.refresh_lock=asyncio.Lock()
        self._digit_detail_idle=threading.Event();self._digit_detail_idle.set()
        self._digit_detail_stop=threading.Event()
        self.learning=LearningStore(store)
        self._learning_stop=threading.Event()
        self._learning_idle=threading.Event();self._learning_idle.set()
        from .v3_shadow import configured_threshold_ppm,configured_model,configured_profile
        self._v3_shadow_threshold_ppm=configured_threshold_ppm(v3_shadow_threshold_env)
        self._v3_shadow_model=configured_model(v3_shadow_model_env)
        self._v3_shadow_profile=configured_profile(v3_shadow_profile_env,self._v3_shadow_model,self._v3_shadow_threshold_ppm)
        self._v3_shadow_digest=v3_shadow_digest if (self._v3_shadow_threshold_ppm is not None and self._v3_shadow_model is not None and self._v3_shadow_profile is not None) else None
        from .fallback_pilot import enabled as pilot_enabled
        self._pilot_enabled=bool(self._v3_shadow_digest and pilot_enabled(r3_fallback_pilot_env,self._v3_shadow_model,self._v3_shadow_threshold_ppm,self._v3_shadow_profile))
        self._pilot_previous={}
        self._v3_shadow_r3_spec=None
        self._v3_shadow_stop=threading.Event()
        self._v3_shadow_idle=threading.Event();self._v3_shadow_idle.set()
        self._v3_shadow_worker=None
        self._v3_shadow_failed=False
        self.limits=limits or SchedulerLimits()
        self.scheduler=Scheduler(prepare=self.prepare,capture=self.capture,evaluate=self.evaluate,record=self.record,
                                 clock=self.clock,limits=self.limits,grid_wall_ns=grid_wall_ns)

    @property
    def recognize(self):
        with self._recognize_lock:return self._recognize

    @recognize.setter
    def recognize(self,value):
        with self._recognize_lock:
            self._recognize=value
            self._recognize_epoch+=1

    @property
    def sample(self):
        with self._recognize_lock:return self._sample

    @sample.setter
    def sample(self,value):
        with self._recognize_lock:
            self._sample=value
            self._sample_epoch+=1

    def _plan(self,config):
        overview=self.readings.overview(config["id"])
        op=config["operation"]
        return MeterPlan(config["id"],config["revision"],op["interval_seconds"],op["frames_per_attempt"],op["retry_count"],
                         enabled=op.get("enabled") is True,calibrated=config["calibration_status"]=="confirmed" and
                         config["confirmed_geometry_revision"]==config["geometry_revision"] and config["reference"] is not None,
                         baseline_confirmed=op["baseline_confirmed"] is True,
                         capture_allowed=config["source_id"] is not None and type(config["source_revision"]) is int and
                         op["max_rate_m3_per_hour"] is not None and overview is not None and overview.get("resume_required") is False)

    async def refresh(self):
        """Re-read persisted plans, replace the bounded scheduler registry."""
        def load():
            plans=[]
            # Store order is stable (oldest meter row first). Count only
            # runnable configured meters, never the many disabled records.
            # Legacy excess remains safely unadmitted without stopping peers.
            for meter in self.store.meters():
                config=self.store.get_configuration(meter["id"])
                if config is None or config["operation"].get("enabled") is not True:continue
                plan=self._plan(config)
                if not plan.eligible:continue
                if len(plans)>=min(self.limits.max_meters,MAX_ENABLED_METERS):
                    logging.getLogger(__name__).warning("Scheduled acquisition capacity reached; excess meters not admitted")
                    break
                plans.append(plan)
            return plans
        async with self.refresh_lock:
            try:
                self.scheduler.configure(await _blocking(load))
            except Exception:
                # Never keep a stale eligible registry when refreshing fails.
                self.scheduler.configure(())
                raise

    def _check(self,prepared,*,read_source=True):
        fence=prepared.fence;config=self.store.get_configuration(fence.snapshot.meter_id)
        if (config is None or not self._plan(config).eligible or config["revision"]!=fence.generation
                or config["source_revision"]!=fence.source_revision or config["geometry_revision"]!=fence.geometry_revision
                or config["reference"]["digest"]!=fence.reference_digest or
                config["source_id"]!=prepared.config["source_id"]):
            raise AttemptFailure("snapshot_stale",retryable=False)
        if not read_source:return None
        source=self.store.private_source(config["source_id"])
        if source is None or source["revision"]!=fence.source_revision:
            raise AttemptFailure("snapshot_stale",retryable=False)
        return source

    async def prepare(self,context:AttemptContext):
        with self._recognize_lock:
            sample_provider,sample_epoch=self._sample,self._sample_epoch
        started=sample_provider()
        clock_lease=(sample_provider.qualification_lease() if type(sample_provider) is HostClockSampler else None)
        clock_session=sample_provider.continuity_token() if type(sample_provider) is HostClockSampler else None
        def reserve():
            config=self.store.get_configuration(context.plan.meter_id)
            if config is None or not self._plan(config).eligible or self._plan(config)!=context.plan:
                raise AttemptFailure("snapshot_stale",retryable=False)
            capacity=config["operation"].get("rollover_capacity_m3")
            try:
                fence=self.readings.prepare(context.plan.meter_id,context.plan.generation,context.plan.frames_per_attempt,
                                            capacity_ml=None if capacity is None else parse_m3(capacity),
                                            **({"clock_session":clock_session,"bootstrap_start":(started.utc_ms,math.floor(started.monotonic*1000))} if clock_session is not None else {}))
            except ReadingConflict:
                raise AttemptFailure("configuration_review_required",retryable=False) from None
            if (fence.reference_digest!=config["reference"]["digest"] or fence.geometry_revision!=config["geometry_revision"]
                    or fence.source_revision!=config["source_revision"]):
                raise AttemptFailure("snapshot_stale",retryable=False)
            return _Prepared(fence,json.dumps(config,sort_keys=True,separators=(",",":")),_policy(config,fence),started,
                             AttemptStageTimer(self.clock.now),sample_provider,sample_epoch,clock_lease,
                             self.learning.opt_in(context.plan.meter_id,started.utc_ms))
        value=await _blocking(reserve)
        return PreparedAttempt(context.plan.generation,value)

    @staticmethod
    def _prepared(context):
        if context.prepared is None or not isinstance(context.prepared.snapshot,_Prepared):raise AttemptFailure("snapshot_stale",retryable=False)
        return context.prepared.snapshot

    async def capture(self,context,index):
        prepared=self._prepared(context)
        if index:
            # OS timers can return early (notably coarse Windows timers).
            # Wait through the monotonic deadline plus a small resolution
            # margin; consensus still checks actual unmodified UTC samples.
            deadline=self.clock.now()+prepared.policy.min_spacing_ms/1000+.02
            while (remaining:=deadline-self.clock.now())>0:
                await self.clock.sleep(max(.01,remaining))
        # Never retain private credentials in the persisted or prepared snapshot.
        try:
            async with self.image_slots if self.image_slots is not None else nullcontext():
                # A decoded JPEG may contain a sensor-row fault. Make at most
                # one replacement request within the existing per-slot deadline;
                # no damaged image gets a capture sequence or enters consensus.
                for capture_try in range(2):
                    with prepared.timings.measure("preparation"):
                        source=await _blocking(self._check,prepared)
                    with prepared.timings.measure("camera"):
                        received=await self.capture_adapter(source)
                    sample=self.sample()
                    with prepared.timings.measure("preparation"):
                        if not isinstance(received,VerifiedJpeg):raise AttemptFailure("image_invalid")
                        verified=await _blocking(verify_jpeg,received.data)
                        if verified!=received:raise AttemptFailure("image_invalid")
                        with self._recognize_lock:
                            window_mode=isinstance(self._recognize,(WindowDiagnosticVision,R3PrimaryVision))
                        defective=False
                        if window_mode:
                            fence=prepared.fence
                            snapshot=await _blocking(self.store.proposal_snapshot,
                                context.plan.meter_id,fence.generation,fence.reference_digest)
                            if snapshot is None or snapshot[1]!=fence.geometry_revision:
                                raise AttemptFailure("snapshot_stale",retryable=False)
                            defective=await _blocking(likely_camera_row_discontinuity,snapshot[0],verified)
                    if not defective:break
                    logging.getLogger(__name__).warning("Suspected camera sensor-row discontinuity; discarded capture")
                    if capture_try:raise AttemptFailure("image_invalid")
                    await self.clock.sleep(.25)
        except (CameraError,ImageError) as error:
            code=error.code if isinstance(error.code,str) and error.code.isascii() and error.code.replace('_','').isalnum() and len(error.code)<=64 else "capture_error"
            raise AttemptFailure(code) from None
        sequence=prepared.fence.first_sequence+index
        return CapturedFrame(_Observation(verified,sample,sequence),len(verified.data))

    async def evaluate(self,context,frames,provisional):
        prepared=self._prepared(context);fence=prepared.fence;config=prepared.config
        observations=tuple(f.payload for f in frames)
        with self._recognize_lock:
            adapter,adapter_epoch=self._recognize,self._recognize_epoch
        runtime_lease=GuardedLease(lambda:self._recognize is adapter and self._recognize_epoch==adapter_epoch,
                                   self._recognize_lock)
        if type(adapter) is R3PrimaryVision:
            return await self._evaluate_r3(context,observations,provisional,adapter,runtime_lease)
        phase_mode=isinstance(adapter,PhaseVision)
        window_mode=isinstance(adapter,WindowDiagnosticVision)
        operational_mode=type(adapter) is WindowOperationalVision and adapter.is_supported(config)
        operational_lease=adapter.qualification_lease() if operational_mode else None
        policy=(replace(prepared.policy,adapter_policy_id=V2_OPERATIONAL_POLICY.policy_id)
                if operational_mode else prepared.policy)
        window_identity_valid=(window_mode and len(observations)==fence.last_sequence-fence.first_sequence+1
                               and all(isinstance(item,_Observation) and type(item.sequence) is int
                                       and item.sequence==fence.first_sequence+i
                                       for i,item in enumerate(observations)))
        def process():
            with prepared.timings.measure("preparation"):
                self._check(prepared,read_source=False)
                deadline=time.monotonic()+self.limits.evaluation_timeout_seconds
                snapshot=self.store.proposal_snapshot(context.plan.meter_id,fence.generation,fence.reference_digest)
                if snapshot is None or snapshot[1]!=fence.geometry_revision:raise AttemptFailure("snapshot_stale",retryable=False)
                reference=snapshot[0]
            converted=[];diagnostic=None;digit_evidence=[];aligned_bytes=0;context_digits=[];last_center_evidence=[];roller_evidence=[]
            for index,observation in enumerate(observations):
                if time.monotonic()>=deadline:raise AttemptFailure("evaluation_timeout")
                if phase_mode:
                    # No fractional contributions or guessed settled digits.
                    # The complete independent burst is resolved by phase_carry.
                    evidence=adapter.observe(reference,observation.image,config,fence,
                        sequence=observation.sequence,observed_at_ms=observation.sample.utc_ms,
                        deadline=deadline,make_overlay=index==len(observations)-1)
                    converted.append(evidence)
                else:
                    if window_mode:
                        evidence=adapter(reference,observation.image,config,fence=fence,deadline=deadline,
                                         make_overlay=index==len(observations)-1,
                                         sequence=observation.sequence if window_identity_valid else None)
                    else:
                        evidence=(adapter(reference,observation.image,config,deadline=deadline)
                                  if isinstance(adapter,LocalVision) else adapter(reference,observation.image,config))
                    if not isinstance(evidence,FrameEvidence):raise AttemptFailure("invalid_evidence",retryable=False)
                    converted.append(Frame(fence.snapshot.meter_id,fence.snapshot.calibration_revision,fence.snapshot.acquisition_revision,
                        fence.capture_id(observation.sequence),observation.sequence,observation.sample.utc_ms,evidence.regions,
                        evidence.alignment_ppm,evidence.carry_coherent,evidence.wrap_side,evidence.registration_gate))
                if operational_mode and window_identity_valid and isinstance(evidence,WindowDiagnosticEvidence):
                    detail=evidence.digit_evidence
                    if type(detail) is PendingDigitEvidence and detail.aligned_image is not None:
                        # Keep at most a small bounded set of existing aligned
                        # RGB references, never copy full frames. Larger input
                        # still has actual digit metadata, without its sheet.
                        # Pillow RGB storage can use four bytes per pixel.
                        size=detail.aligned_image.width*detail.aligned_image.height*4
                        if aligned_bytes+size>MAX_PENDING_ALIGNED_BYTES:detail=replace(detail,aligned_image=None)
                        else:aligned_bytes+=size
                    digit_evidence.append(detail)
                    context_digits.append(evidence.context_digits)
                    last_center_evidence.append(evidence.last_center_evidence)
                    roller_evidence.append(evidence.roller_evidence)
                if evidence.overlay is not None:
                    hint=evidence.optical_hint if window_identity_valid and isinstance(evidence,WindowDiagnosticEvidence) else None
                    diagnostic=DiagnosticPair(observation.image,evidence.overlay,hint)
            if time.monotonic()>=deadline:raise AttemptFailure("evaluation_timeout")
            pending=tuple(digit_evidence) if all(type(item) is PendingDigitEvidence for item in digit_evidence) else ()
            return tuple(converted),diagnostic,pending,tuple(context_digits),tuple(last_center_evidence),tuple(roller_evidence)
        def profiled_process():
            with attempt_profile(prepared.timings):
                return process()
        async with self.vision_slots if self.vision_slots is not None else nullcontext():
            async with self.image_slots if self.image_slots is not None else nullcontext():
                converted,diagnostic,digit_pending,context_digits,last_center_evidence,roller_evidence=await _blocking(profiled_process)
        completed=self.sample()
        commit_lease=None;provenance=None;physics_context=None;last_center_context=None;roller_context=None;bootstrap_context=None
        digests=tuple(o.image.digest for o in observations)
        previous=provisional if isinstance(provisional,_BoundProvisional) else None
        prior=previous.evidence if previous is not None and previous.lease() else None
        clock_ok=None # Replay or failed evaluation never runs clock qualification.
        if (len(set(digests))!=len(digests)
                or (previous is not None and set(previous.digests).intersection(digests))
                or (operational_mode and set(fence.accepted_digests).intersection(digests))):
            # New persistent capture IDs cannot make previously observed bytes
            # independent corroboration, even after qualification changes.
            # The prior accepted V2 tuple is durable, not tied to runtime
            # lifetime or the bounded retained diagnostic image files.
            decision=Decision(Status.REJECTED,Reason.REPLAY,fence.snapshot.watermark)
        else:
            clock_ok=_clock_continuous((prepared.started,*(o.sample for o in observations),completed))
            if phase_mode:
                resolution=adapter.resolve(fence,converted,prepared.policy,
                    started_at_ms=prepared.started.utc_ms,completed_at_ms=completed.utc_ms,
                    clock_verified=clock_ok,provisional=prior)
                decision=resolution.decision
                if decision.status in (Status.ACCEPTED,Status.CORROBORATION_REQUIRED):
                    phase_lease=adapter.qualification_lease(fence,converted)
                    commit_lease=_CompositeLease(runtime_lease,phase_lease)
            elif operational_mode:
                # Host qualification is bound to the provider and readiness
                # epoch captured at prepare; an injected verified ClockSample
                # cannot qualify the pinned policy. No clock sampling under
                # the durable commit lock.
                clock_current=lambda:self._sample is prepared.clock_provider and self._sample_epoch==prepared.clock_epoch
                clock_ok=(clock_ok and HOST_CLOCK_POLICY_ID==V2_OPERATIONAL_POLICY.clock_policy
                          and type(prepared.clock_provider) is HostClockSampler and prepared.clock_lease is not None
                          and clock_current() and prepared.clock_lease())
                if not operational_lease():
                    decision=Decision(Status.REJECTED,Reason.CONFIGURATION_CHANGED,fence.snapshot.watermark)
                else:
                    attempt=Attempt(converted,prepared.started.utc_ms,completed.utc_ms,clock_ok)
                    decision=evaluate_burst(fence.snapshot,fence.layout,attempt,policy,prior)
                    # Normal v1 remains preferred and creates an independent anchor.
                    # Only a complete actual majority-class burst can propose a
                    # context exception; never repair or discard one conflicting frame.
                    if (decision.status==Status.REJECTED and window_identity_valid and clock_ok
                            and fence.context_latest is not None and fence.context_anchor is not None
                            and len(context_digits)==len(observations)
                            and all(d is not None for d in context_digits)):
                        identity=fence.context_latest.identity
                        candidate=PhysicsContext(identity,fence.context_latest,fence.context_anchor,
                            fence.snapshot.watermark.sequence,fence.snapshot.watermark.observed_at_ms,
                            operational_limits(fence.layout,prepared.policy.frame_count,prepared.policy.max_ml_per_hour),
                            clock_ok,prepared.started.utc_ms,completed.utc_ms,
                            tuple(ContextCapture(identity,fence.capture_id(o.sequence),o.sequence,o.sample.utc_ms,
                                o.image.digest,actual.registration_gate,digits,math.floor(o.sample.monotonic*1000))
                                for o,actual,digits in zip(observations,converted,context_digits)),fence.clock_session)
                        if context_proof(candidate) is not None:
                            proposed=evaluate_burst(fence.snapshot,fence.layout,native_attempt(candidate,fence.layout),
                                replace(policy,adapter_policy_id=V2_CONTEXT_POLICY.policy_id),physics_context=candidate)
                            if proposed.status==Status.ACCEPTED:
                                decision=proposed;physics_context=candidate
                    # A second, separate exception: one actual complete high-score
                    # image + seven matching detected leading rollers in the other.
                    # Never use an assisted reading as the independent prior or
                    # treat the partial image as a second whole-reading candidate.
                    if (decision.status==Status.REJECTED and decision.reason==Reason.REGION_UNRESOLVED
                            and previous is None and window_identity_valid and clock_ok
                            and prepared.policy.frame_count==2 and len(last_center_evidence)==2
                            and fence.context_latest is not None and fence.context_latest==fence.context_anchor
                            and fence.context_latest.policy_id==V2_OPERATIONAL_POLICY.policy_id
                            and all(d is not None for d in last_center_evidence)):
                        identity=fence.context_latest.identity
                        candidate=LastCenterContext(identity,fence.context_latest,fence.snapshot.watermark.sequence,
                            fence.snapshot.watermark.observed_at_ms,
                            operational_limits(fence.layout,prepared.policy.frame_count,prepared.policy.max_ml_per_hour),
                            clock_ok,prepared.started.utc_ms,completed.utc_ms,
                            tuple(LastCenterCapture(identity,fence.capture_id(o.sequence),o.sequence,o.sample.utc_ms,o.image.digest,
                                actual.registration_gate,digits.digits,math.floor(o.sample.monotonic*1000),
                                digits.center_count,digits.absent_last_center,digits.absence_reason)
                                for o,actual,digits in zip(observations,converted,last_center_evidence)),fence.clock_session)
                        if last_center_proof(candidate) is not None:
                            proposed=evaluate_burst(fence.snapshot,fence.layout,last_center_attempt(candidate,fence.layout),
                                replace(policy,adapter_policy_id=V2_LAST_CENTER_POLICY.policy_id),last_center_context=candidate)
                            if proposed.status==Status.ACCEPTED:
                                decision=proposed;last_center_context=candidate
                    if (decision.status==Status.REJECTED and decision.reason==Reason.REGION_UNRESOLVED
                            and previous is None and window_identity_valid and clock_ok
                            and prepared.policy.frame_count==2 and len(roller_evidence)==2
                            and fence.context_latest is not None and fence.context_latest==fence.context_anchor
                            and fence.context_latest.policy_id==V2_OPERATIONAL_POLICY.policy_id
                            and all(d is not None for d in roller_evidence)):
                        identity=fence.context_latest.identity
                        candidate=RollerContext(identity,fence.context_latest,fence.snapshot.watermark.sequence,
                            fence.snapshot.watermark.observed_at_ms,
                            operational_limits(fence.layout,prepared.policy.frame_count,prepared.policy.max_ml_per_hour),
                            clock_ok,prepared.started.utc_ms,completed.utc_ms,
                            tuple(RollerCapture(identity,fence.capture_id(o.sequence),o.sequence,o.sample.utc_ms,o.image.digest,
                                actual.registration_gate,d.wheels,math.floor(o.sample.monotonic*1000),d.center_count)
                                for o,actual,d in zip(observations,converted,roller_evidence)),fence.clock_session,
                            roller_bounds(prepared.config))
                        if roller_proof(candidate) is not None:
                            proposed=evaluate_burst(fence.snapshot,fence.layout,roller_attempt(candidate,fence.layout),
                                replace(policy,adapter_policy_id=V2_ROLLER_POLICY.policy_id),roller_context=candidate)
                            if proposed.status==Status.ACCEPTED:
                                decision=proposed;roller_context=candidate
                    if (decision.status==Status.REJECTED and decision.reason==Reason.REGION_UNRESOLVED
                            and previous is None and window_identity_valid and clock_ok and fence.bootstrap_identity is not None
                            and prepared.policy.frame_count==2 and len(roller_evidence)==2 and all(d is not None for d in roller_evidence)):
                        identity=fence.bootstrap_identity
                        baseline=fence.snapshot.confirmed
                        candidate=BootstrapContext(identity,baseline.raw_ml,baseline.observed_at_ms,
                            fence.snapshot.watermark.sequence,fence.snapshot.watermark.observed_at_ms,
                            operational_limits(fence.layout,prepared.policy.frame_count,prepared.policy.max_ml_per_hour),
                            clock_ok,prepared.started.utc_ms,math.floor(prepared.started.monotonic*1000),completed.utc_ms,
                            tuple(RollerCapture(identity,fence.capture_id(o.sequence),o.sequence,o.sample.utc_ms,o.image.digest,
                                actual.registration_gate,d.wheels,math.floor(o.sample.monotonic*1000),d.center_count)
                                for o,actual,d in zip(observations,converted,roller_evidence)),fence.clock_session,roller_bounds(prepared.config))
                        if bootstrap_proof(candidate) is not None:
                            proposed=evaluate_burst(fence.snapshot,fence.layout,roller_attempt(candidate,fence.layout),
                                replace(policy,adapter_policy_id=V2_BOOTSTRAP_POLICY.policy_id),bootstrap_context=candidate)
                            if proposed.status==Status.ACCEPTED:
                                decision=proposed;bootstrap_context=candidate
                    if decision.candidates or roller_context is not None or bootstrap_context is not None:
                        # Complete raw candidates are understood only under
                        # this provenance, including rejected/provisional
                        # prefixes; durable accepted provenance is store-owned.
                        provenance=(V2_BOOTSTRAP_POLICY if bootstrap_context is not None else
                                    V2_ROLLER_POLICY if roller_context is not None else
                                    V2_LAST_CENTER_POLICY if last_center_context is not None else
                                    V2_CONTEXT_POLICY if physics_context is not None else V2_OPERATIONAL_POLICY)
                        commit_lease=_CompositeLease(runtime_lease,operational_lease,prepared.clock_lease,
                                                     checks=(clock_current,))
            else:
                attempt=Attempt(converted,prepared.started.utc_ms,completed.utc_ms,clock_ok)
                decision=evaluate_burst(fence.snapshot,fence.layout,attempt,prepared.policy,prior)
                if decision.status in (Status.ACCEPTED,Status.CORROBORATION_REQUIRED):
                    commit_lease=runtime_lease
            # A prior result used to corroborate must remain qualified through
            # commit as well. A new provisional replaces old evidence instead
            # of growing an unbounded chain of prior leases. Current guards
            # already hold the same runtime/phase locks if prior is still valid.
            if decision.status==Status.ACCEPTED and prior is not None and commit_lease is not None:
                commit_lease=_CompositeLease(commit_lease,checks=(previous.lease,))
        if diagnostic is not None and diagnostic.optical_hint is not None:
            if (window_identity_valid and decision.status==Status.REJECTED
                    and decision.reason in (Reason.CLOCK_UNVERIFIED,Reason.ALIGNMENT) and not decision.candidates):
                commit_lease=runtime_lease
            else:
                diagnostic=DiagnosticPair(diagnostic.original,diagnostic.overlay,digit_evidence=diagnostic.digit_evidence)
        # Approved V2 keeps the exact last observation/overlay even on
        # acceptance, never the independent diagnostic hint. Old generic
        # acceptance behavior deliberately remains unchanged.
        retained=diagnostic if decision.status!=Status.ACCEPTED or provenance is not None else None
        accepted_digests=digests if decision.status==Status.ACCEPTED and provenance is not None else ()
        pilot_lease=None
        if (self._pilot_enabled and operational_mode and clock_ok is True
                and decision.status==Status.REJECTED and decision.reason==Reason.REGION_UNRESOLVED):
            pilot_lease=_CompositeLease(runtime_lease,operational_lease,prepared.clock_lease,checks=(clock_current,))
        result=_Evaluated(decision,completed,retained,commit_lease,provenance,accepted_digests,digit_pending,
                          physics_context,math.floor(observations[decision.accepted.capture_sequence-fence.first_sequence].sample.monotonic*1000)
                          if observations and accepted_digests else None,last_center_context,roller_context,bootstrap_context,
                          clock_ok,replace(policy,adapter_policy_id=provenance.policy_id) if provenance is not None else policy,
                          converted if pilot_lease is not None else (),pilot_lease)
        if decision.status==Status.ACCEPTED:return Evaluation("accepted",decision.reason.value,result)
        if decision.status==Status.CORROBORATION_REQUIRED:
            if commit_lease is None or decision.provisional is None:raise AttemptFailure("invalid_provisional",retryable=False)
            bound=_BoundProvisional(decision.provisional,commit_lease,digests)
            return Evaluation("provisional",decision.reason.value,result,bound)
        return Evaluation("rejected",decision.reason.value,result,retryable=True)
    async def _evaluate_r3(self,context,observations,previous,adapter,runtime_lease):
        """R3 primary on the same captured originals and mandatory record path."""
        prepared=self._prepared(context);fence=prepared.fence;config=prepared.config
        policy=policy_for(fence.layout,prepared.policy.max_ml_per_hour,prepared.policy.frame_count,adapter.identity.policy_id)
        if (not adapter.is_supported(config) or len(observations)!=2
                or any(type(o) is not _Observation or o.sequence!=fence.first_sequence+i
                       for i,o in enumerate(observations))):
            raise AttemptFailure("configuration_review_required",retryable=False)
        model_lease=adapter.qualification_lease()
        def process():
            with attempt_profile(prepared.timings):
                with prepared.timings.measure("preparation"):
                    self._check(prepared,read_source=False)
                    deadline=time.monotonic()+self.limits.evaluation_timeout_seconds
                    snapshot=self.store.proposal_snapshot(context.plan.meter_id,fence.generation,fence.reference_digest)
                    if snapshot is None or snapshot[1]!=fence.geometry_revision:
                        raise AttemptFailure("snapshot_stale",retryable=False)
                    reference=snapshot[0]
                from .r3_pipeline import PipelineInput
                frames=[];diagnostic=None;crop_inputs=[];pipeline_inputs=[];retained_bytes=0
                for index,o in enumerate(observations):
                    stage={}
                    evidence,aligned,reason=adapter.observe(reference,o.image,config,fence,deadline,o.sequence,pipeline_input=stage)
                    frames.append(evidence)
                    # Capture references only, no rendering/hash/extra model
                    # preprocessing here. Prioritize both aligned frames for
                    # the existing crop diagnostics within their shared cap.
                    oriented=stage.get('oriented');kept_aligned=None;kept_oriented=None
                    if aligned is not None and evidence['reason'] in ('complete','incomplete'):
                        size=aligned.width*aligned.height*4
                        if retained_bytes+size<=MAX_PENDING_ALIGNED_BYTES:
                            crop_inputs.append((index,evidence['capture_digest'],aligned));retained_bytes+=size;kept_aligned=aligned
                    if oriented is kept_aligned:kept_oriented=kept_aligned
                    elif oriented is not None:
                        size=oriented.width*oriented.height*4
                        reserve=size*(len(observations)-index-1)
                        if retained_bytes+size+reserve<=MAX_PENDING_ALIGNED_BYTES:
                            kept_oriented=oriented;retained_bytes+=size
                    rgb=stage.get('rgb') if kept_aligned is not None else None
                    # Original JPEGs already belong to this exact captured
                    # burst; only bounded actual RGB tensors are retained.
                    if rgb is not None:
                        reserve=kept_aligned.width*kept_aligned.height*4*(len(observations)-index-1)
                        if retained_bytes+len(rgb)+reserve<=MAX_PENDING_ALIGNED_BYTES:retained_bytes+=len(rgb)
                        else:rgb=None
                    pipeline_inputs.append(PipelineInput(index,o.sequence,o.image,kept_oriented,kept_aligned,rgb))
                    if index==len(observations)-1:
                        raw={r["id"]:w["raw_class"] if type(w["raw_class"]) is int and 0<=w["raw_class"]<=9 else None
                             for r,w in zip(config["digits"],evidence["wheels"])}
                        diagnostic=DiagnosticPair(o.image,_diagnostic_overlay(o.image,aligned,config,
                              "R3 "+reason,raw_digits=raw))
                if time.monotonic()>=deadline:raise AttemptFailure("evaluation_timeout")
                return frames,diagnostic,tuple(crop_inputs),tuple(pipeline_inputs)
        async with self.vision_slots if self.vision_slots is not None else nullcontext():
            async with self.image_slots if self.image_slots is not None else nullcontext():
                frames,diagnostic,crop_inputs,pipeline_inputs=await _blocking(process)
        completed=self.sample()
        clock_current=lambda:self._sample is prepared.clock_provider and self._sample_epoch==prepared.clock_epoch
        clock_ok=(_clock_continuous((prepared.started,*(o.sample for o in observations),completed))
                  and type(prepared.clock_provider) is HostClockSampler and prepared.clock_lease is not None
                  and prepared.fence.clock_session is not None and clock_current() and prepared.clock_lease())
        provenance=None;proof=None;commit=None;bound=None;accepted_digests=();clock_mono=None
        digests=tuple(o.image.digest for o in observations)
        if len(set(digests))!=len(digests) or set(fence.accepted_digests).intersection(digests):
            decision=Decision(Status.REJECTED,Reason.REPLAY,fence.snapshot.watermark)
        elif not clock_ok or not model_lease() or not runtime_lease():
            decision=Decision(Status.REJECTED,Reason.CLOCK_UNVERIFIED,fence.snapshot.watermark)
        else:
            burst=make_burst(fence,adapter.identity,adapter.spec.geometry_fingerprint,prepared.started,
                             completed,observations,frames)
            direct=adapter.identity.policy_id==R3_SINGLE_POLICY_ID
            seed=None if direct else previous.burst if type(previous) is R3Pending and previous.lease() else None
            if direct:
                decision=direct_decision(burst,fence.layout,policy,adapter.identity);used=False
            else:
                decision,used=pair_decision(burst,seed,fence.layout,policy,adapter.identity)
            if decision is None:
                decision=Decision(Status.REJECTED,Reason.INVALID_ATTEMPT,fence.snapshot.watermark)
            if decision.status in (Status.ACCEPTED,Status.CORROBORATION_REQUIRED):
                provenance=adapter.identity
                proof={"current":burst} if direct else {"current":burst,"previous":seed if used else None}
                commit=_CompositeLease(runtime_lease,model_lease,prepared.clock_lease,checks=(clock_current,))
                if decision.status==Status.ACCEPTED:
                    if used:commit=_CompositeLease(commit,checks=(previous.lease,))
                    accepted_digests=digests
                    clock_mono=math.floor(observations[-1].sample.monotonic*1000)
                else:bound=R3Pending(burst,commit)
        result=_Evaluated(decision,completed,diagnostic,adapter_lease=commit,provenance=provenance,
                        accepted_digests=accepted_digests,clock_monotonic_ms=clock_mono,
                        learning_clock_qualified=clock_ok,learning_policy=policy,
                        r3_proof=proof,r3_frames=tuple(frames),r3_spec=adapter.spec,r3_crop_inputs=crop_inputs,
                        r3_pipeline_inputs=pipeline_inputs)
        if decision.status==Status.ACCEPTED:return Evaluation("accepted",decision.reason.value,result)
        if decision.status==Status.CORROBORATION_REQUIRED:
            return Evaluation("provisional",decision.reason.value,result,bound,
                              corroboration_delay_seconds=CONFIRM_DELAY_SECONDS)
        return Evaluation("rejected",decision.reason.value,result,retryable=True)

    def stop_digit_evidence(self):
        """Disallow pending optional appends without waiting for any renderer."""
        self._digit_detail_stop.set()

    def _schedule_digit_evidence(self,prepared,diagnostic,digit_pending,accepted_digests,completed_at_ms):
        if self._digit_detail_stop.is_set() or not _DIGIT_DETAIL_RESERVE.acquire(blocking=False):
            return
        self._digit_detail_idle.clear()
        deadline=time.monotonic()+_DIGIT_DETAIL_BUDGET_SECONDS
        def current():
            return not self._digit_detail_stop.is_set() and time.monotonic()<deadline
        def work():
            try:
                config=prepared.config;values=[]
                for item in digit_pending:
                    if not current():return
                    rendered=capture_digit_evidence(prepared.fence,config,item,deadline)
                    if type(rendered) is not CapturedDigitEvidence:return
                    values.append(rendered)
                if current():
                    self.readings.append_digit_evidence(prepared.fence,replace(diagnostic,digit_evidence=tuple(values)),
                        accepted_digests,completed_at_ms=completed_at_ms,deadline=deadline,allowed=current)
            except Exception:
                pass
            finally:
                _DIGIT_DETAIL_RESERVE.release()
                self._digit_detail_idle.set()
        try:
            # Single bounded daemon: if an optional native renderer stalls,
            # retain only this reserve and skip future optional details.
            threading.Thread(target=work,name="wmr-digit-details",daemon=True).start()
        except Exception:
            _DIGIT_DETAIL_RESERVE.release()
            self._digit_detail_idle.set()

    def _schedule_r3_sheets(self,prepared,diagnostic,crop_inputs,completed_at_ms,pipeline_inputs=()):
        if (not (crop_inputs or pipeline_inputs) or self._digit_detail_stop.is_set()
                or not _DIGIT_DETAIL_RESERVE.acquire(blocking=False)):return
        self._digit_detail_idle.clear()
        deadline=time.monotonic()+_DIGIT_DETAIL_BUDGET_SECONDS
        def current():return not self._digit_detail_stop.is_set() and time.monotonic()<deadline
        def work():
            try:
                config=prepared.config;values=[]
                for index,digest,aligned in crop_inputs:
                    if not current():break
                    sheet=capture_aligned_sheet(aligned,config,deadline)
                    if sheet is not None:values.append((index,digest,sheet))
                if values:
                    # A concurrent mandatory transaction/overview may briefly
                    # hold SQLite's writer/read lock. Retry only from this
                    # optional worker, never the acquisition coroutine.
                    for retry in range(3):
                        if not current():break
                        if self.readings.append_r3_sheets(prepared.fence,diagnostic,tuple(values),completed_at_ms=completed_at_ms,
                            deadline=deadline,allowed=current):break
                        if retry<2:time.sleep(.035)
                # Preserve the already committed crop evidence first. The
                # pipeline montage receives its own short bounded budget in
                # the SAME optional worker; it is never on the readout path.
                if pipeline_inputs and not self._digit_detail_stop.is_set():
                    from .r3_pipeline import build_pipeline,BUDGET_SECONDS
                    pipe_deadline=time.monotonic()+BUDGET_SECONDS
                    permitted=lambda:not self._digit_detail_stop.is_set() and time.monotonic()<pipe_deadline
                    sheets={index:sheet for index,_,sheet in values};montages=[]
                    for item in pipeline_inputs:
                        if not permitted():break
                        # Fair per-frame time slice so an oversized first
                        # image cannot monopolize the two-frame budget.
                        frame_deadline=min(pipe_deadline,time.monotonic()+.8)
                        montage=build_pipeline(item,sheets.get(item.index),frame_deadline)
                        if montage is not None:montages.append(montage)
                    if montages:
                        for retry in range(3):
                            if not permitted():break
                            if self.readings.append_r3_pipeline(prepared.fence,diagnostic,tuple(montages),completed_at_ms=completed_at_ms,
                                deadline=pipe_deadline,allowed=permitted):break
                            if retry<2:time.sleep(.035)
            except Exception:pass
            finally:
                _DIGIT_DETAIL_RESERVE.release();self._digit_detail_idle.set()
        try:threading.Thread(target=work,name="wmr-r3-crop-sheets",daemon=True).start()
        except Exception:
            _DIGIT_DETAIL_RESERVE.release();self._digit_detail_idle.set()

    def stop_learning(self):
        self._learning_stop.set()

    def _schedule_learning(self,prepared,diagnostic,outcome,completed,digit_pending=(),*,clock_qualified=None,policy=None):
        if (prepared.learning_token is None or self._learning_stop.is_set() or not outcome.frames):return
        observations=tuple(f.payload for f in outcome.frames)
        last=observations[-1]
        if (not all(type(o) is _Observation and o.sequence==prepared.fence.first_sequence+i for i,o in enumerate(observations))
                or last.image!=diagnostic.original):return
        # All original JPEGs already belong to this bounded scheduler burst.
        # Reuse existing aligned references only within the evaluator's 32MiB
        # cap; the optional worker computes tiny ordered signatures, no copies.
        from .learning_store import MAX_VISUAL_SOURCE_BYTES
        compact=[];aligned_bytes=0
        for item in digit_pending:
            if type(item) is not PendingDigitEvidence:continue
            if type(item.sequence) is not int or not prepared.fence.first_sequence<=item.sequence<=last.sequence:continue
            obs=observations[item.sequence-prepared.fence.first_sequence]
            if item.capture_digest!=obs.image.digest:continue
            image=item.aligned_image
            if image is not None:
                size=image.width*image.height*4 if isinstance(image,Image.Image) else MAX_PENDING_ALIGNED_BYTES+1
                if size>MAX_VISUAL_SOURCE_BYTES or aligned_bytes+size>MAX_PENDING_ALIGNED_BYTES:
                    item=replace(item,aligned_image=None)
                else:aligned_bytes+=size
            compact.append(item)
        pending=tuple(compact)
        if not _LEARNING_RESERVE.acquire(blocking=False):return
        self._learning_idle.clear();deadline=time.monotonic()+_LEARNING_BUDGET_SECONDS
        def current():return not self._learning_stop.is_set() and time.monotonic()<deadline
        def work():
            try:
                # Optional evidence/overview writes may briefly race with the
                # learning transaction. Retry only inside the original one-second
                # detached budget; validation/dedup/slot fences are rechecked.
                for retry in range(3):
                    if not current():break
                    if self.learning.collect_burst(prepared.fence,prepared.config,prepared.learning_token,observations,
                        started=prepared.started,completed=completed,policy=policy if policy is not None else prepared.policy,
                        clock_qualified=clock_qualified,deadline=deadline,allowed=current,pending=pending):break
                    if retry<2 and current():time.sleep(.035)
            except Exception:pass
            finally:
                _LEARNING_RESERVE.release();self._learning_idle.set()
        try:threading.Thread(target=work,name="wmr-learning",daemon=True).start()
        except Exception:
            _LEARNING_RESERVE.release();self._learning_idle.set()

    def stop_v3_shadow(self):
        self._v3_shadow_stop.set()
        if self._v3_shadow_worker is not None:self._v3_shadow_worker.close()

    def _schedule_v3_shadow(self,prepared,diagnostic,digit_pending,completed_at_ms,*,pilot=None):
        if (not self._v3_shadow_digest or self._v3_shadow_stop.is_set() or self._v3_shadow_failed
                or not digit_pending):return
        from .v3_shadow import SHADOW_BUDGET_SECONDS, SHADOW_WRITE_BUDGET_SECONDS, PACKAGE_DIR, ShadowWorker, load_package, frame_evidence,input_pixels
        if not _V3_SHADOW_RESERVE.acquire(blocking=False):return
        self._v3_shadow_idle.clear()
        deadline=time.monotonic()+SHADOW_BUDGET_SECONDS
        def current():return not self._v3_shadow_stop.is_set() and time.monotonic()<deadline
        def work():
            try:
                if not current():return
                config=prepared.config
                if not operational_layout_supported(config):return
                spec=None;pixel_builder=input_pixels
                if self._v3_shadow_model=='r3':
                    from . import v3_shadow_r3 as r3
                    if self._v3_shadow_r3_spec is None:
                        self._v3_shadow_r3_spec=r3.load_spec(PACKAGE_DIR,self._v3_shadow_digest)
                    spec=self._v3_shadow_r3_spec
                    # Check every attempt against the exact frozen target before
                    # loading either ONNX artifact or consuming an aligned image.
                    if not spec.matches(config,prepared.fence.reference_digest) or not current():return
                    pixel_builder=r3.input_pixels
                    if self._v3_shadow_worker is None:
                        artifacts=r3.load_artifacts(PACKAGE_DIR,spec)
                        if not current():return
                        self._v3_shadow_worker=r3.R3Worker(spec,artifacts,threshold_ppm=self._v3_shadow_threshold_ppm,profile=self._v3_shadow_profile)
                elif self._v3_shadow_model=='legacy' and self._v3_shadow_worker is None:
                    artifact=load_package(PACKAGE_DIR,self._v3_shadow_digest)
                    if not current():return
                    self._v3_shadow_worker=ShadowWorker(artifact,threshold_ppm=self._v3_shadow_threshold_ppm)
                if not current() or self._v3_shadow_worker is None:return
                frames=[]
                for item in digit_pending:
                    if not current():return
                    frames.append(frame_evidence(item,config,self._v3_shadow_worker,deadline,pixel_builder=pixel_builder))
                appended=current() and self.readings.append_v3_shadow(prepared.fence,diagnostic,frames,
                    completed_at_ms=completed_at_ms,deadline=min(deadline,time.monotonic()+SHADOW_WRITE_BUDGET_SECONDS),allowed=current,
                    threshold_ppm=self._v3_shadow_threshold_ppm,r3_spec=spec,profile=self._v3_shadow_profile)
                if appended and pilot is not None and current():
                    # Pilot failure must not disable the independent V3 comparison.
                    try:
                        from .fallback_pilot import inspect_burst
                        evaluation,observations=pilot
                        fence=prepared.fence;meter=fence.snapshot.meter_id
                        # Keep only live optical metadata and revoke old seeds on
                        # clock/adapter lease loss, even if identity returns (ABA).
                        for old_meter,(old_seed,old_lease) in tuple(self._pilot_previous.items()):
                            if (not old_lease() or (old_meter!=meter and observations[0].sample.monotonic*1000-old_seed.captures[-1]['monotonic_ms']>300_001)):
                                self._pilot_previous.pop(old_meter,None)
                        previous_entry=self._pilot_previous.pop(meter,None)
                        previous=previous_entry[0] if previous_entry is not None else None
                        cross=None
                        if fence.context_anchor is None or fence.context_latest!=fence.context_anchor:
                            cross=self.readings.cross_session_pilot_prior(fence,deadline=min(deadline,time.monotonic()+SHADOW_WRITE_BUDGET_SECONDS),allowed=current)
                        reason,burst=inspect_burst(prepared,evaluation,observations,frames,spec,config,deadline=deadline,cross_session_anchor=cross)
                        next_seed=self.readings.append_fallback_pilot(fence,burst,previous,reason,
                            decision=evaluation.decision,completed_at_ms=completed_at_ms,
                            deadline=min(deadline,time.monotonic()+SHADOW_WRITE_BUDGET_SECONDS),allowed=current,
                            lease=evaluation.pilot_lease)
                        if next_seed is not None and len(self._pilot_previous)<MAX_ENABLED_METERS:
                            self._pilot_previous[meter]=(next_seed,evaluation.pilot_lease)
                    except Exception:pass
            except Exception:
                self._v3_shadow_failed=True
                if self._v3_shadow_worker is not None:self._v3_shadow_worker.close()
            finally:
                try:
                    if self._v3_shadow_stop.is_set() and self._v3_shadow_worker is not None:self._v3_shadow_worker.close()
                finally:
                    _V3_SHADOW_RESERVE.release();self._v3_shadow_idle.set()
        try:threading.Thread(target=work,name='wmr-v3-shadow',daemon=True).start()
        except Exception:
            _V3_SHADOW_RESERVE.release();self._v3_shadow_idle.set()

    async def record(self,outcome:AttemptOutcome,lease_check):
        if outcome.context.prepared is None:return False
        prepared=self._prepared(outcome.context)
        evaluation=outcome.evaluation.decision if outcome.evaluation is not None else None
        effective_lease=lease_check;provenance=None;accepted_digests=();digit_pending=();physics_context=None;clock_monotonic_ms=None;last_center_context=None;roller_context=None;bootstrap_context=None
        if isinstance(evaluation,_Evaluated):
            completed=evaluation.completed;decision=evaluation.decision;diagnostic=evaluation.diagnostic;failed=None;provenance=evaluation.provenance
            accepted_digests=evaluation.accepted_digests;digit_pending=evaluation.digit_pending
            physics_context=evaluation.physics_context;clock_monotonic_ms=evaluation.clock_monotonic_ms
            last_center_context=evaluation.last_center_context
            roller_context=evaluation.roller_context
            bootstrap_context=evaluation.bootstrap_context
            if evaluation.adapter_lease is not None:
                # Lock order is scheduler lifetime -> runtime adapter -> phase
                # qualification. ReadingStore holds these only for final SQLite
                # lease check and commit; no optical/network work under them.
                effective_lease=_CompositeLease(lease_check,evaluation.adapter_lease)
        else:
            completed=self.sample();decision=None;diagnostic=None;failed=outcome.reason
            if outcome.frames:
                latest=outcome.frames[-1].payload
                if isinstance(latest,_Observation):
                    async with self.image_slots if self.image_slots is not None else nullcontext():
                        overlay=await _blocking(_diagnostic_overlay,latest.image,None,prepared.config,failed)
                    diagnostic=DiagnosticPair(latest.image,overlay)
        # A backwards wall clock cannot be stored as a new verified timestamp.
        prior=prepared.fence.snapshot
        if completed.utc_ms<max(prior.confirmed.observed_at_ms,prior.watermark.observed_at_ms):return False
        # Both endpoints are from the scheduler's monotonic clock, never
        # derived from UTC samples or an estimate based on frame count.
        elapsed_ms=(outcome.finished_at-outcome.context.started_at)*1000
        duration_ms=round(elapsed_ms) if math.isfinite(elapsed_ms) and 0<=elapsed_ms<=MAX_ATTEMPT_DURATION_MS else None
        # Stage spans end before outcome.finished_at. The original duration
        # does not include SQLite commit or later diagnostic workers.
        stage_timings_ms=prepared.timings.measured_ms(duration_ms)
        async with self.image_slots if diagnostic is not None and self.image_slots is not None else nullcontext():
            recorded=await _blocking(self.readings.record,prepared.fence,decision,completed_at_ms=completed.utc_ms,
                                   duration_ms=duration_ms,stage_timings_ms=stage_timings_ms,
                                   failed_reason=failed,lease_check=effective_lease,diagnostic=diagnostic,
                                   **({"provenance":provenance} if provenance is not None else {}),
                                   **({"accepted_digests":accepted_digests} if accepted_digests else {}),
                                   **({"physics_context":physics_context} if physics_context is not None else {}),
                                   **({"last_center_context":last_center_context} if last_center_context is not None else {}),
                                   **({"roller_context":roller_context} if roller_context is not None else {}),
                                   **({"bootstrap_context":bootstrap_context} if bootstrap_context is not None else {}),
                                   **({"r3_proof":evaluation.r3_proof} if isinstance(evaluation,_Evaluated) and evaluation.r3_proof is not None else {}),
                                   **({"clock_session":prepared.fence.clock_session,"clock_monotonic_ms":clock_monotonic_ms} if prepared.fence.clock_session is not None
                                      and provenance is not None and decision.status==Status.ACCEPTED else {}))
        # The mandatory attempt/reading/proof has already committed. No
        # rendering or optional insert can change the outcome or delay next
        # scheduling; one nonwaiting process-wide optional reserve only.
        if recorded is True and diagnostic is not None:
            if isinstance(evaluation,_Evaluated) and evaluation.r3_frames and evaluation.r3_spec is not None:
                from .v3_shadow import TARGET_6_7_PROFILE
                try:
                    appended=await _blocking(self.readings.append_v3_shadow,prepared.fence,diagnostic,list(evaluation.r3_frames),
                        completed_at_ms=completed.utc_ms,deadline=time.monotonic()+1,allowed=lambda:True,
                        threshold_ppm=850000,r3_spec=evaluation.r3_spec,profile=TARGET_6_7_PROFILE)
                    if appended:self._schedule_r3_sheets(prepared,diagnostic,evaluation.r3_crop_inputs,completed.utc_ms,evaluation.r3_pipeline_inputs)
                except Exception:pass
            if digit_pending:
                self._schedule_digit_evidence(prepared,diagnostic,digit_pending,accepted_digests,completed.utc_ms)
                # Match every shadow input to the actual captured frame before enqueueing.
                if self._v3_shadow_digest:
                    try:
                        if len(digit_pending)==len(outcome.frames) and all(
                                type(frame.payload) is _Observation and item.sequence==frame.payload.sequence
                                and item.capture_digest==frame.payload.image.digest
                                for item,frame in zip(digit_pending,outcome.frames)):
                            kwargs={}
                            if (self._pilot_enabled and isinstance(evaluation,_Evaluated)
                                    and evaluation.decision.status==Status.REJECTED and evaluation.decision.reason==Reason.REGION_UNRESOLVED):
                                from .fallback_pilot import CaptureBinding
                                kwargs['pilot']=(evaluation,tuple(CaptureBinding(frame.payload.sequence,frame.payload.image.digest,frame.payload.sample)
                                    for frame in outcome.frames))
                            self._schedule_v3_shadow(prepared,diagnostic,digit_pending,completed.utc_ms,**kwargs)
                    except Exception:pass
            try:self._schedule_learning(prepared,diagnostic,outcome,completed,digit_pending,
                clock_qualified=evaluation.learning_clock_qualified if isinstance(evaluation,_Evaluated) else None,
                policy=evaluation.learning_policy if isinstance(evaluation,_Evaluated) else None)
            except Exception:pass
        return recorded
