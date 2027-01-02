"""Local HTTP entry point with explicitly enabled scheduled acquisition."""
from contextlib import asynccontextmanager
import asyncio
import logging
import os
import re
import time
import unicodedata
from uuid import uuid4
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from starlette.concurrency import run_in_threadpool

from .store import Store
from .portable_config import PORTABLE_FIELDS, PORTABLE_OPTIONAL_FIELDS, validate_portable, validate_local_credentials
from .learning_store import LearningStore, LearningConflict
from .reading_store import ReadingStore, ReadingConflict, Retention
from .volume import parse_m3
from .security import deployment_mode, check_request, configured_hosts, json_body, json_bytes, parse_calibration_json, read_bounded_body
from .camera import CameraError, CameraPolicy, credentials_from, fetch_jpeg, invalid_source
from .images import ImageError, MAX_IMAGE_BYTES, MAX_BASE64_JPEG_CHARS, decode_reference_base64, verify_jpeg
from .calibration import CalibrationError, validate_orientation
from .vision import build_proposal, static_anchor_preview
from .recognition_diagnostic import build_recognition_diagnostic
from .roller import DigitEngine
from .tesseract_roller import TesseractDigitEngine
from .wheel_phase import WheelPhaseEngine, UnavailableWheelPhaseEngine
from .window_model import WindowDiagnosticModel, configured_window_model
from .model_package import MANIFEST_ENV as WINDOW_MANIFEST_ENV
from .phase_model import PHASE_MANIFEST_ENV, configured_phase_model
from .operational_identity import approved_operational_identity, operational_layout_supported
from .configuration import ConfigurationConflict
from .scheduler_runtime import AcquisitionRuntime, WindowDiagnosticVision, system_sample
from .scheduler import ScheduleStatus
from .phase_runtime import PhaseVision
from .mqtt_settings import MqttSettingsStore, mqtt_settings_router
from .mqtt_runtime import MqttRuntime


# Match ECMAScript String.prototype.trim() exactly, not Python str.strip()
# (notably U+FEFF is trimmed by the browser). Raw control characters and
# lone surrogate code points are still rejected.
MAX_CALIBRATION_JSON_BYTES = MAX_BASE64_JPEG_CHARS + 65536

_BROWSER_TRIM = (
    "\u0009\u000a\u000b\u000c\u000d\u0020\u00a0\u1680"
    "\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a"
    "\u2028\u2029\u202f\u205f\u3000\ufeff"
)


def valid_id(value: object) -> bool:
    return isinstance(value, str) and bool(re.fullmatch(
        r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", value))


def check_meter_id(meter_id: str) -> None:
    if not valid_id(meter_id):
        raise HTTPException(404, "Meter not found")


def check_source_id(source_id: str) -> None:
    if not valid_id(source_id):
        raise HTTPException(404, "Camera source not found")


def normalize_name(name: object) -> str:
    if (not isinstance(name, str)
            or any(unicodedata.category(char) in {"Cc", "Cs"} for char in name)):
        raise HTTPException(422, "Name must contain 1–100 characters without control characters")
    name = name.strip(_BROWSER_TRIM)
    if not 1 <= len(name) <= 100:
        raise HTTPException(422, "Name must contain 1–100 characters without control characters")
    return name


def validate_changes(data: object, *, create: bool) -> dict:
    required = {"name", "baseline_m3"}
    allowed = required | {"source_id"}
    if (not isinstance(data, dict) or not data or data.keys() - allowed
            or (create and not required <= data.keys())):
        raise HTTPException(422, "Expected name and baseline_m3 fields")
    changes = {}
    if "name" in data:
        changes["name"] = normalize_name(data["name"])
    if "baseline_m3" in data:
        try:
            changes["baseline_ml"] = parse_m3(data["baseline_m3"])
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
    if "source_id" in data:
        if data["source_id"] is not None and not valid_id(data["source_id"]):
            raise invalid_source("Invalid camera source ID")
        changes["source_id"] = data["source_id"]
    return changes


def validate_source_changes(data: object, *, create: bool, policy: CameraPolicy) -> dict:
    allowed = {"name", "url", "username", "password"}
    if (not isinstance(data, dict) or not data or data.keys() - allowed
            or (create and not {"name", "url"} <= data.keys())):
        raise invalid_source("Expected camera name, URL and optional credential fields")
    changes = {}
    if "name" in data:
        changes["name"] = normalize_name(data["name"])
    if "url" in data:
        changes["url"] = policy.normalize_url(data["url"])
    changes.update(credentials_from(data))
    return changes


class HoldImageResponseSlots:
    # Pure ASGI middleware outside the HTTP middleware streaming bridge.
    # A route puts the release hook into its request scope; only the outer
    # application's completion or cancellation releases the slot.
    def __init__(self, app, send_timeout_seconds: float):
        self.app = app
        self.send_timeout_seconds = send_timeout_seconds

    async def __call__(self, scope, receive, send):
        deadline = None

        async def bounded_send(message):
            nonlocal deadline
            if "wmr_image_release" not in scope:
                await send(message)
                return
            if deadline is None:
                deadline = asyncio.get_running_loop().time() + self.send_timeout_seconds
            # A stalled reader must not retain an image slot forever. If a
            # response is already started, the ASGI server closes that
            # incomplete response when the deadline exception propagates.
            async with asyncio.timeout_at(deadline):
                await send(message)

        try:
            await self.app(scope, receive, bounded_send)
        finally:
            release = scope.pop("wmr_image_release", None)
            if release is not None:
                release()


def create_app(database: Path | str | None = None, *, web_dir: Path | None = None,
               camera_policy: CameraPolicy | None = None,
               camera_timeout_seconds: float = 8,
               image_send_timeout_seconds: float = 15,
               calibration_parse_timeout_seconds: float = 2,
               calibration_read_timeout_seconds: float = 10,
               proposal_timeout_seconds: float = 8,
               digit_engine: DigitEngine | None = None,
               phase_engine: WheelPhaseEngine | None = None,
               window_model: WindowDiagnosticModel | None = None,
               recognition_timeout_seconds: float = 10,
               start_scheduler: bool = True, scheduled_capture=None,
               scheduled_recognize=None, scheduled_sample=system_sample, scheduled_grid_wall_ns=time.time_ns) -> FastAPI:
    store = Store(Path(database if database is not None else
                       os.environ.get("WMR_DATABASE", "data/reader.sqlite3")))

    retention=Retention.from_environment(os.environ)
    readings = ReadingStore(store,retention)
    learning = LearningStore(store)
    mqtt_settings = MqttSettingsStore(store.path)
    web = web_dir if web_dir is not None else Path(__file__).resolve().parents[1] / 'web'
    camera_policy = camera_policy if camera_policy is not None else CameraPolicy()
    # Never include configured camera endpoints in normal client logs.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    image_slots = asyncio.Semaphore(2)
    configuration_parse_slots = asyncio.Semaphore(2)
    # Proposals and explicit OCR diagnostics share one bounded vision worker.
    proposal_slots = asyncio.Semaphore(1)
    recognition_engine = digit_engine if digit_engine is not None else TesseractDigitEngine(
        Path("/usr/bin/tesseract"),Path("/usr/share/tesseract-ocr/5/tessdata"))
    wheel_engine = phase_engine if phase_engine is not None else UnavailableWheelPhaseEngine()
    packaged_phase = None
    # Only the normal, loader-owned exact reviewed package may activate the
    # operational policy. Explicit injection remains a separate test seam;
    # other packages and manual diagnostics never authorize production output.
    owns_window_model = window_model is None and phase_engine is None
    normal_acquisition=(owns_window_model and start_scheduler and scheduled_capture is None
                        and scheduled_recognize is None and scheduled_sample is system_sample
                        and scheduled_grid_wall_ns is time.time_ns)

    async def claim_image_slot(request: Request):
        if "wmr_image_release" in request.scope:
            return
        if image_slots.locked():
            raise CameraError("camera_busy", "Image processing is busy; try again", 429)
        await image_slots.acquire()
        request.scope["wmr_image_release"] = image_slots.release

    haos_ingress = deployment_mode(os.environ.get("WMR_DEPLOYMENT", "standalone")) == "haos"
    explicit_hosts = configured_hosts(os.environ.get("WMR_ALLOWED_HOSTS", ""))
    runtime=None
    mqtt_runtime=None
    operational_identity=None
    host_sampler=None
    r3_primary=None

    async def scheduled_camera(source):
        return await fetch_jpeg(source,camera_policy,timeout_seconds=camera_timeout_seconds)

    async def refresh_runtime():
        if runtime is None:return
        try:
            await runtime.refresh()
        except Exception:
            # Persisted configuration has already committed. Do not turn a
            # successful save into an ambiguous failure or log private data.
            # Runtime.refresh clears stale plans on refresh failure.
            logging.getLogger(__name__).warning("Scheduled acquisition registry unavailable")

    async def reconcile_periodically():
        # A disconnected mutation request or a transient DB failure must not
        # strand this process with a stale plan registry. No catch-up queue.
        while True:
            await asyncio.sleep(30)
            await refresh_runtime()

    @asynccontextmanager
    async def lifespan(_app):
        nonlocal runtime, window_model, mqtt_runtime, readings, operational_identity, host_sampler
        nonlocal packaged_phase, wheel_engine, r3_primary
        # A restarted lifespan must not retain old authority if the package or
        # clock policy is unavailable this time.
        readings=ReadingStore(store,retention)
        operational_identity=None;host_sampler=None;r3_primary=None
        await run_in_threadpool(store.initialize)
        await run_in_threadpool(readings.apply_retention)
        await run_in_threadpool(mqtt_settings.initialize)
        task=None;reconcile_task=None
        mqtt_runtime=None;mqtt_task=None
        try:
            from .r3_primary import PRIMARY_ENV,configured_primary
            primary_setting=os.environ.get(PRIMARY_ENV,"0")
            if owns_window_model and primary_setting=="0":
                # The operator explicitly chooses exactly one local package.
                # A conflicting or invalid configuration never falls back to
                # another model, including the approved operational V2.
                if os.environ.get(PHASE_MANIFEST_ENV):
                    if not os.environ.get(WINDOW_MANIFEST_ENV):
                        packaged_phase = await run_in_threadpool(configured_phase_model)
                        if packaged_phase is not None:
                            wheel_engine = packaged_phase
                else:
                    window_model = await run_in_threadpool(configured_window_model)
            recognize=(scheduled_recognize if scheduled_recognize is not None else
                       (WindowDiagnosticVision(window_model) if window_model is not None else PhaseVision(UnavailableWheelPhaseEngine())))
            sample=scheduled_sample
            if normal_acquisition and primary_setting=="1":
                r3_primary=await run_in_threadpool(configured_primary)
                if r3_primary is not None:
                    from .host_clock import HostClockSampler
                    host_sampler=HostClockSampler(assume_synchronized=True)
                    operational_identity=r3_primary.identity
                    recognize=r3_primary;sample=host_sampler
                    readings=ReadingStore(store,retention,operational_identity=operational_identity,r3_spec=r3_primary.spec)
            if normal_acquisition and primary_setting=="0" and window_model is not None and window_model.available:
                identity=approved_operational_identity(getattr(window_model,"verified_spec",None))
                if identity is not None:
                    from .host_clock import HostClockSampler,HOST_CLOCK_POLICY_ID
                    from .scheduler_runtime import WindowOperationalVision
                    from .window_operational import operational_model_supported
                    if identity.clock_policy==HOST_CLOCK_POLICY_ID and operational_model_supported(window_model):
                        # Reviewed only for the exact local V2 package and a
                        # host whose UTC is externally maintained/synchronized.
                        # The sampler verifies bounded local continuity, never
                        # claims independent NTP accuracy or changes the clock.
                        host_sampler=HostClockSampler(assume_synchronized=True)
                        recognize=WindowOperationalVision(window_model,identity=identity)
                        sample=host_sampler
                        readings=ReadingStore(store,retention,operational_identity=identity)
                        operational_identity=identity
            if start_scheduler:
                runtime=AcquisitionRuntime(store,readings,
                    capture=scheduled_capture if scheduled_capture is not None else scheduled_camera,
                    recognize=recognize,sample=sample,image_slots=image_slots,vision_slots=proposal_slots,
                    grid_wall_ns=scheduled_grid_wall_ns,
                    v3_shadow_digest=os.environ.get("WMR_V3_SHADOW_MANIFEST_SHA256") if operational_identity is not None and r3_primary is None else None,
                    v3_shadow_threshold_env=os.environ.get("WMR_V3_SHADOW_THRESHOLD_PPM"),
                    v3_shadow_model_env=os.environ.get("WMR_V3_SHADOW_MODEL"),
                    v3_shadow_profile_env=os.environ.get("WMR_V3_SHADOW_PROFILE"),
                    r3_fallback_pilot_env=os.environ.get("WMR_R3_FALLBACK_PILOT"))
                await refresh_runtime()
                task=asyncio.create_task(runtime.scheduler.run())
                reconcile_task=asyncio.create_task(reconcile_periodically())
            if operational_identity is None:
                # No selected reviewed operational policy: authorized prior
                # cleanup may still run, never production measurement output.
                mqtt_runtime=MqttRuntime(mqtt_settings)
            else:
                model=window_model;identity=operational_identity;clock=host_sampler;primary=r3_primary
                def currently_qualified(config):
                    if primary is not None:return primary.is_supported(config) and primary.identity==identity and clock.ready is True
                    return (operational_model_supported(model) and approved_operational_identity(model.verified_spec)==identity
                            and clock.ready is True and operational_layout_supported(config))
                mqtt_runtime=MqttRuntime(mqtt_settings,qualified=currently_qualified,operational_identity=identity,
                                         qualification_lease=clock.qualification_lease,qualification_sample=clock)
            mqtt_task=asyncio.create_task(mqtt_runtime.run())
            yield
        finally:
            if mqtt_runtime is not None:
                mqtt_runtime.stop()
            try:
                if runtime is not None:
                    current=runtime;runtime=None
                    current.stop_digit_evidence()
                    current.stop_learning()
                    current.stop_v3_shadow()
                    if reconcile_task is not None:
                        reconcile_task.cancel()
                        await asyncio.gather(reconcile_task,return_exceptions=True)
                    # Drain the scheduler before closing its bounded model worker.
                    if not await current.scheduler.close():
                        await current.scheduler.wait_idle()
                    if task is not None:
                        await task
            finally:
                try:
                    if mqtt_task is not None:
                        await mqtt_task
                finally:
                    try:
                        if r3_primary is not None:
                            await run_in_threadpool(r3_primary.close)
                            r3_primary=None
                        if owns_window_model and window_model is not None:
                            await run_in_threadpool(window_model.close)
                            window_model=None
                    finally:
                        if packaged_phase is not None:
                            await run_in_threadpool(packaged_phase.close)
                            packaged_phase=None
                            wheel_engine=UnavailableWheelPhaseEngine()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None,
                  redirect_slashes=not haos_ingress)
    app.include_router(mqtt_settings_router(mqtt_settings,explicit_hosts=explicit_hosts))

    @app.exception_handler(CalibrationError)
    async def calibration_error(_request, exc: CalibrationError):
        conflict = isinstance(exc, ConfigurationConflict)
        return JSONResponse({"detail":str(exc), "code":"configuration_conflict" if conflict else "invalid_calibration"},
                            status_code=409 if conflict else 422)

    @app.exception_handler(ReadingConflict)
    async def reading_conflict(_request,exc):
        return JSONResponse({"detail":str(exc),"code":"configuration_conflict"},status_code=409)

    @app.exception_handler(CameraError)
    @app.exception_handler(ImageError)
    async def camera_error(_request, exc: CameraError):
        return JSONResponse({"detail": exc.detail, "code": exc.code}, status_code=exc.status)

    @app.middleware("http")
    async def private_network(request: Request, call_next):
        request.scope["wmr_haos_ingress"] = haos_ingress
        try:
            check_request(request, explicit_hosts)
        except HTTPException as exc:
            response = JSONResponse({"detail": exc.detail}, status_code=exc.status_code)
        else:
            response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Cross-Origin-Resource-Policy"] = "same-origin"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self'; style-src 'self'; "
            "img-src 'self' data:; connect-src 'self'; object-src 'none'; "
            + ("frame-ancestors 'self'; " if haos_ingress else "frame-ancestors 'none'; ")
            + "base-uri 'none'; form-action 'self'"
        )
        return response

    def asset(name: str, media_type: str):
        path = web / name
        if not path.is_file():
            raise HTTPException(503, "Workspace asset not installed")
        return FileResponse(path, media_type=media_type)

    @app.get("/")
    def workspace():
        return asset("index.html", "text/html")

    @app.get("/app.js")
    def javascript():
        return asset("app.js", "text/javascript")

    @app.get("/styles.css")
    def stylesheet():
        return asset("styles.css", "text/css")

    @app.get("/calibration-geometry.mjs")
    def calibration_javascript():
        return asset("calibration-geometry.mjs", "application/javascript")

    @app.get("/recognition-diagnostic.mjs")
    def diagnostic_javascript():
        return asset("recognition-diagnostic.mjs", "application/javascript")

    @app.get("/reading-history.mjs")
    def reading_history_javascript():
        return asset("reading-history.mjs","application/javascript")

    @app.get("/attempt-evidence.mjs")
    def attempt_evidence_javascript():
        return asset("attempt-evidence.mjs","application/javascript")

    @app.get("/reading-chart.mjs")
    def reading_chart_javascript():
        return asset("reading-chart.mjs","application/javascript")

    @app.get("/ui-icons.mjs")
    def ui_icons_javascript():
        return asset("ui-icons.mjs","application/javascript")

    @app.get("/learning.mjs")
    def learning_javascript():
        return asset("learning.mjs","application/javascript")

    @app.get("/healthz")
    def health():
        return {"status": "ok"}

    @app.get("/api/v1/recognition-engine")
    def recognition_engine_status():
        selected=window_model if window_model is not None else packaged_phase
        available=selected is not None and selected.available
        result={"phase":{"available":available,
                         "model_id":selected.model_id if available else None,
                         "diagnostic_only":True},
                "stock":{"available":True,"diagnostic_only":True}}
        # Explicit saved-reference tests remain diagnostic even when the
        # separate normal operational acquisition policy is selected.
        if operational_identity is not None:
            result["operational"]={"available":bool(r3_primary.available if r3_primary is not None else available and approved_operational_identity(
                getattr(window_model,"verified_spec",None))==operational_identity),
                "model_id":operational_identity.model_id,"policy_id":operational_identity.policy_id,
                "clock_policy":operational_identity.clock_policy,"clock_ready":bool(host_sampler is not None and host_sampler.ready),
                "scope":"eight_confirmed_rollers"}
        return result

    @app.get("/api/v1/meters")
    def meters():
        return {"meters": store.meters()}

    @app.get("/api/v1/meters/{meter_id}")
    def meter(meter_id: str):
        check_meter_id(meter_id)
        row = store.get(meter_id)
        if row is None:
            raise HTTPException(404, "Meter not found")
        return row

    @app.post("/api/v1/meters", status_code=201)
    async def create_meter(request: Request):
        changes = validate_changes(await json_body(request), create=True)
        try:
            row=await run_in_threadpool(store.create, str(uuid4()), **changes)
            await refresh_runtime()
            return row
        except OverflowError as exc:
            raise HTTPException(409, str(exc)) from exc

    @app.patch("/api/v1/meters/{meter_id}")
    async def update_meter(meter_id: str, request: Request):
        check_meter_id(meter_id)
        changes = validate_changes(await json_body(request), create=False)
        row = await run_in_threadpool(store.update, meter_id, changes)
        if row is None:
            raise HTTPException(404, "Meter not found")
        await refresh_runtime()
        return row

    @app.patch("/api/v1/meters/{meter_id}/acquisition")
    async def acquisition_state(meter_id:str,request:Request):
        check_meter_id(meter_id)
        data=await json_body(request)
        if not isinstance(data,dict) or data.keys()!={"expected_revision","enabled"} or type(data["enabled"]) is not bool:
            raise CalibrationError("Expected revision and explicit acquisition enabled flag are required")
        result=await run_in_threadpool(store.patch_configuration,meter_id,data["expected_revision"],"acquisition",{"enabled":data["enabled"]})
        if result is None:raise HTTPException(404,"Meter not found")
        await refresh_runtime()
        return result

    @app.delete("/api/v1/meters/{meter_id}",status_code=204)
    async def delete_meter(meter_id:str,request:Request):
        check_meter_id(meter_id)
        data=await json_body(request)
        if (not isinstance(data,dict) or data.keys()!={"expected_revision","confirm_delete"}
                or data["confirm_delete"] is not True or type(data["expected_revision"]) is not int or data["expected_revision"]<0):
            raise CalibrationError("Explicit meter deletion confirmation and expected revision are required")
        worker=mqtt_runtime
        if worker is None:raise HTTPException(503,"Home Assistant output state unavailable")
        def delete():
            with worker.idle_guard() as idle:
                if not idle:raise ConfigurationConflict("Home Assistant output busy; retry deletion later")
                return store.delete_meter(meter_id,data["expected_revision"])
        if not await run_in_threadpool(delete):raise HTTPException(404,"Meter not found")
        await refresh_runtime()
        return Response(status_code=204)

    @app.get("/api/v1/sources")
    def sources():
        return {"sources": store.sources()}

    @app.get("/api/v1/sources/{source_id}")
    def source(source_id: str):
        check_source_id(source_id)
        row = store.get_source(source_id)
        if row is None:
            raise HTTPException(404, "Camera source not found")
        return row

    @app.post("/api/v1/sources", status_code=201)
    async def create_source(request: Request):
        changes = validate_source_changes(await json_body(request), create=True, policy=camera_policy)
        try:
            return await run_in_threadpool(store.create_source, str(uuid4()), **changes)
        except OverflowError as exc:
            raise HTTPException(409, str(exc)) from exc

    @app.patch("/api/v1/sources/{source_id}")
    async def update_source(source_id: str, request: Request):
        check_source_id(source_id)
        changes = validate_source_changes(await json_body(request), create=False, policy=camera_policy)
        row = await run_in_threadpool(store.update_source, source_id, changes)
        if row is None:
            raise HTTPException(404, "Camera source not found")
        await refresh_runtime()
        return row

    @app.post("/api/v1/sources/{source_id}/capture")
    async def capture_source(source_id: str, request: Request):
        check_source_id(source_id)
        if await json_body(request) != {}:
            raise invalid_source("Capture request must be an empty JSON object")
        source = await run_in_threadpool(store.private_source, source_id)
        if source is None:
            raise HTTPException(404, "Camera source not found")
        await claim_image_slot(request)
        image = await fetch_jpeg(source, camera_policy, timeout_seconds=camera_timeout_seconds)
        if await run_in_threadpool(store.private_source, source_id) != source:
            raise CameraError("invalid_source", "Camera settings changed; capture again", 409)
        return Response(image.data, media_type="image/jpeg", headers=image.headers)

    @app.get("/api/v1/meters/{meter_id}/reference")
    async def get_reference(meter_id: str, request: Request):
        check_meter_id(meter_id)
        await claim_image_slot(request)
        image = await run_in_threadpool(store.get_reference, meter_id)
        if image is None:
            raise HTTPException(404, "Reference image not found")
        return Response(image.data, media_type="image/jpeg", headers=image.headers)

    @app.post("/api/v1/meters/{meter_id}/reference", status_code=204)
    async def upload_reference(meter_id: str, request: Request):
        check_meter_id(meter_id)
        # A browser cannot send this custom header cross-origin without a
        # preflight; the global Origin check independently rejects foreign origins.
        if request.headers.getlist("x-wmr-upload") != ["1"]:
            raise HTTPException(403, "Reference upload requires X-WMR-Upload: 1")
        types = request.headers.getlist("content-type")
        encodings = request.headers.getlist("content-encoding")
        if (len(types) != 1 or types[0].split(";", 1)[0].strip().lower() != "image/jpeg"
                or (encodings and [v.strip().lower() for v in encodings] != ["identity"])):
            raise ImageError("image_type", "Upload a raw image/jpeg reference", 415)
        if await run_in_threadpool(store.get, meter_id) is None:
            raise HTTPException(404, "Meter not found")
        await claim_image_slot(request)
        try:
            async with asyncio.timeout(10):
                data = await read_bounded_body(request, MAX_IMAGE_BYTES)
        except TimeoutError:
            raise ImageError("image_timeout", "Reference upload timed out", 408) from None
        except HTTPException as exc:
            if exc.status_code == 413:
                raise ImageError("image_size", "JPEG exceeds the 5 MiB limit", 413) from None
            raise
        image = await run_in_threadpool(verify_jpeg, data)
        if not await run_in_threadpool(store.put_reference, meter_id, image):
            raise HTTPException(404, "Meter not found")
        await refresh_runtime()
        return Response(status_code=204, headers=image.headers)

    @app.get("/api/v1/meters/{meter_id}/configuration")
    async def get_configuration(meter_id: str):
        check_meter_id(meter_id)
        result = await run_in_threadpool(store.get_configuration, meter_id)
        if result is None:
            raise HTTPException(404, "Meter not found")
        return result

    @app.get("/api/v1/meters/{meter_id}/reading")
    async def get_reading(meter_id: str):
        check_meter_id(meter_id)
        snapshot=await run_in_threadpool(readings.overview_context,meter_id)
        if snapshot is None:
            raise HTTPException(404,"Meter not found")
        result,revision,enabled=snapshot
        current=runtime
        if not enabled:status=ScheduleStatus("paused")
        elif current is None or result["resume_required"]:status=ScheduleStatus("unavailable")
        else:status=current.scheduler.schedule_status(meter_id,revision)
        try:
            wall_ns=(scheduled_grid_wall_ns if scheduled_grid_wall_ns is not None else time.time_ns)()
            host_utc_ms=wall_ns//1_000_000 if type(wall_ns) is int else None
        except Exception:host_utc_ms=None
        result["schedule"]=status.display(host_utc_ms)
        return result

    @app.post("/api/v1/meters/{meter_id}/reading/request-now",status_code=202)
    async def request_reading_now(meter_id:str,request:Request):
        check_meter_id(meter_id)
        data=await json_body(request)
        if (not isinstance(data,dict) or data.keys()!={"expected_revision"}
                or type(data["expected_revision"]) is not int or data["expected_revision"]<0):
            raise CalibrationError("Expected configuration revision is required")
        config=await run_in_threadpool(store.get_configuration,meter_id)
        if config is None:raise HTTPException(404,"Meter not found")
        if config["revision"]!=data["expected_revision"]:
            raise ConfigurationConflict("Configuration changed; reload before requesting a reading")
        if config["operation"]["enabled"] is not True:
            raise ConfigurationConflict("Acquisition is paused; explicitly enable it before requesting a reading")
        current=runtime
        if current is None:raise HTTPException(503,"Scheduled acquisition is not available")
        anchor=None
        def capture_anchor():
            nonlocal anchor
            anchor=readings.request_anchor(meter_id,config["revision"])
        if not current.scheduler.request_now(meter_id,config["revision"],before_schedule=capture_anchor):
            raise ConfigurationConflict("Acquisition not eligible, already running or scheduled; wait for its next attempt")
        return {"meter_id":meter_id,"status":"scheduled","anchor_observation_id":anchor}

    @app.get("/api/v1/meters/{meter_id}/history")
    async def get_history(meter_id: str,request:Request):
        check_meter_id(meter_id)
        pairs=request.query_params.multi_items()
        if (len(pairs)>1 or (pairs and (pairs[0][0]!="limit" or
                not re.fullmatch(r"[1-9][0-9]{0,2}",pairs[0][1])))):
            raise HTTPException(422,"History limit must be an integer from 1 to 100")
        limit=int(pairs[0][1]) if pairs else 100
        if limit>100:
            raise HTTPException(422,"History limit must be an integer from 1 to 100")
        result=await run_in_threadpool(readings.history_snapshot,meter_id,limit)
        if result is None:
            raise HTTPException(404,"Meter not found")
        return result

    @app.get("/api/v1/meters/{meter_id}/reading-series")
    async def get_reading_series(meter_id:str,request:Request):
        check_meter_id(meter_id)
        if request.query_params:
            raise HTTPException(422,"Reading series does not accept query parameters")
        result=await run_in_threadpool(readings.reading_series,meter_id)
        if result is None:
            raise HTTPException(404,"Meter not found")
        return result

    def learning_example_id(value):
        if not valid_id(value):raise HTTPException(404,"Learning example not found")

    async def learning_call(func,*args):
        try:return await run_in_threadpool(func,*args)
        except LearningConflict as exc:raise HTTPException(409,str(exc)) from None
        except ValueError as exc:raise HTTPException(422,str(exc)) from None

    @app.get("/api/v1/meters/{meter_id}/learning")
    async def get_learning(meter_id:str):
        check_meter_id(meter_id)
        result=await learning_call(learning.snapshot,meter_id)
        if result is None:raise HTTPException(404,"Meter not found")
        return result

    @app.get("/api/v1/meters/{meter_id}/learning/status")
    async def get_learning_status(meter_id:str):
        check_meter_id(meter_id)
        result=await learning_call(learning.snapshot,meter_id,False)
        if result is None:raise HTTPException(404,"Meter not found")
        return result

    @app.patch("/api/v1/meters/{meter_id}/learning")
    async def configure_learning(meter_id:str,request:Request):
        check_meter_id(meter_id)
        body=await json_body(request)
        base={"expected_revision","enabled"};schedule={"schedule_cron","schedule_timezone"}
        if type(body) is not dict or set(body) not in (base,base|schedule):
            raise HTTPException(422,"Expected revision and explicit enabled setting required")
        if schedule<=set(body) and any(type(body[key]) is not str for key in schedule):
            raise HTTPException(422,"Explicit training schedule and timezone required")
        result=await learning_call(learning.configure,meter_id,body["expected_revision"],body["enabled"],
                                   body.get("schedule_cron"),body.get("schedule_timezone"))
        if result is None:raise HTTPException(404,"Meter not found")
        return result

    @app.patch("/api/v1/meters/{meter_id}/learning/examples/{example_id}/label")
    async def label_learning(meter_id:str,example_id:str,request:Request):
        check_meter_id(meter_id);learning_example_id(example_id)
        body=await json_body(request)
        if type(body) is not dict or set(body)!={"expected_revision","status","label_m3"}:
            raise HTTPException(422,"Explicit label status, raw value and revision required")
        result=await learning_call(learning.label,meter_id,example_id,body["expected_revision"],body["status"],body["label_m3"])
        if result is None:raise HTTPException(404,"Learning example not found")
        return result

    @app.delete("/api/v1/meters/{meter_id}/learning/examples/{example_id}",status_code=204)
    async def delete_learning(meter_id:str,example_id:str,request:Request):
        check_meter_id(meter_id);learning_example_id(example_id)
        body=await json_body(request)
        if type(body) is not dict or set(body)!={"expected_revision","confirm_delete"} or body["confirm_delete"] is not True:
            raise HTTPException(422,"Explicit example deletion confirmation and revision required")
        if not await learning_call(learning.delete,meter_id,example_id,body["expected_revision"]):
            raise HTTPException(404,"Learning example not found")
        return Response(status_code=204)

    @app.post("/api/v1/meters/{meter_id}/learning/delete-confirmed")
    async def delete_confirmed_learning(meter_id:str,request:Request):
        check_meter_id(meter_id)
        body=await json_body(request,maximum_bytes=32768)
        if type(body) is not dict or set(body)!={"confirm_delete","examples"} or body["confirm_delete"] is not True:
            raise HTTPException(422,"Explicit confirmed-example deletion list required")
        result=await learning_call(learning.delete_confirmed,meter_id,body["examples"])
        if result is None:raise HTTPException(404,"Meter not found")
        return result

    @app.post("/api/v1/meters/{meter_id}/learning/delete-all")
    async def delete_all_learning(meter_id:str,request:Request):
        check_meter_id(meter_id)
        body=await json_body(request,maximum_bytes=32768)
        if type(body) is not dict or set(body)!={"confirm_delete","examples"} or body["confirm_delete"] is not True:
            raise HTTPException(422,"Explicit all-example deletion snapshot required")
        result=await learning_call(learning.delete_all,meter_id,body["examples"])
        if result is None:raise HTTPException(404,"Meter not found")
        return result

    @app.get("/api/v1/meters/{meter_id}/learning/examples/{example_id}/image")
    async def get_learning_image(meter_id:str,example_id:str,request:Request):
        check_meter_id(meter_id);learning_example_id(example_id)
        await claim_image_slot(request)
        image=await learning_call(learning.image,meter_id,example_id)
        if image is None:raise HTTPException(404,"Learning example image not found")
        return Response(image.data,media_type="image/jpeg",headers=image.headers)

    @app.get("/api/v1/meters/{meter_id}/learning/examples/{example_id}/preview")
    async def get_learning_preview(meter_id:str,example_id:str,request:Request):
        check_meter_id(meter_id);learning_example_id(example_id)
        await claim_image_slot(request)
        result=await learning_call(learning.preview,meter_id,example_id)
        if result is None:raise HTTPException(404,"Learning example preview not available")
        image,source_digest=result
        return Response(image.data,media_type="image/jpeg",
                        headers={**image.headers,"X-WMR-Source-SHA256":source_digest})

    @app.get("/api/v1/meters/{meter_id}/learning/export")
    async def export_learning_examples(meter_id:str):
        check_meter_id(meter_id)
        from .learning_export import export_learning
        return await run_in_threadpool(export_learning,store,meter_id)

    @app.get("/api/v1/meters/{meter_id}/learning/export-bursts")
    async def export_learning_burst_examples(meter_id: str):
        check_meter_id(meter_id)
        from .learning_export import export_learning_bursts
        return await run_in_threadpool(export_learning_bursts, store, meter_id)

    @app.get("/api/v1/meters/{meter_id}/attempts/{observation_id}/v3-shadow")
    async def get_v3_shadow(meter_id:str,observation_id:str):
        check_meter_id(meter_id)
        if not valid_id(observation_id):raise HTTPException(404,"V3 shadow not found")
        result=await run_in_threadpool(readings.v3_shadow,meter_id,observation_id)
        if result is None:raise HTTPException(404,"V3 shadow not found")
        # Presentation-only derivation, kept outside the raw retained shadow
        # and learning export contract. No database or operational mutation.
        from .v3_shadow_r3 import burst_diagnostic
        summary=burst_diagnostic(result)
        return {**result,'r3_burst_diagnostic':summary} if summary is not None else result

    @app.get("/api/v1/meters/{meter_id}/attempts/{observation_id}/v3-shadow/{frame_index}/sheet")
    async def get_r3_sheet(meter_id:str,observation_id:str,frame_index:str,request:Request):
        check_meter_id(meter_id)
        if not valid_id(observation_id) or frame_index not in tuple(str(i) for i in range(10)):
            raise HTTPException(404,"R3 crop sheet not found")
        await claim_image_slot(request)
        image=await run_in_threadpool(readings.r3_sheet,meter_id,observation_id,int(frame_index))
        if image is None:
            raise HTTPException(404,"R3 crop sheet not found")
        return Response(image.data,media_type="image/jpeg",headers=image.headers)

    @app.get("/api/v1/meters/{meter_id}/attempts/{observation_id}/v3-shadow/{frame_index}/pipeline")
    async def get_r3_pipeline_image(meter_id:str,observation_id:str,frame_index:str,request:Request):
        check_meter_id(meter_id)
        if not valid_id(observation_id) or frame_index not in ("0","1"):
            raise HTTPException(404,"R3 pipeline image not found")
        await claim_image_slot(request)
        image=await run_in_threadpool(readings.r3_pipeline_image,meter_id,observation_id,int(frame_index))
        if image is None:raise HTTPException(404,"R3 pipeline image not found")
        return Response(image.data,media_type="image/jpeg",headers=image.headers)

    @app.get("/api/v1/meters/{meter_id}/attempts/{observation_id}/digit-evidence")
    async def get_digit_evidence(meter_id:str,observation_id:str):
        check_meter_id(meter_id)
        if not valid_id(observation_id):
            raise HTTPException(404,"Digit evidence not found")
        evidence=await run_in_threadpool(readings.digit_evidence,meter_id,observation_id)
        if evidence is None:
            raise HTTPException(404,"Digit evidence not found")
        return evidence

    @app.get("/api/v1/meters/{meter_id}/attempts/{observation_id}/digit-evidence/{frame_index}/sheet")
    async def get_digit_evidence_sheet(meter_id:str,observation_id:str,frame_index:str,request:Request):
        check_meter_id(meter_id)
        if not valid_id(observation_id) or frame_index not in tuple(str(i) for i in range(10)):
            raise HTTPException(404,"Digit evidence sheet not found")
        await claim_image_slot(request)
        image=await run_in_threadpool(readings.digit_evidence_sheet,meter_id,observation_id,int(frame_index))
        if image is None:
            raise HTTPException(404,"Digit evidence sheet not found")
        return Response(image.data,media_type="image/jpeg",headers=image.headers)

    @app.get("/api/v1/meters/{meter_id}/attempts/{observation_id}/diagnostic/{kind}")
    async def get_attempt_image(meter_id:str,observation_id:str,kind:str,request:Request):
        check_meter_id(meter_id)
        if not valid_id(observation_id) or kind not in {"original","overlay"}:
            raise HTTPException(404,"Diagnostic image not found")
        await claim_image_slot(request)
        image=await run_in_threadpool(readings.diagnostic_image,meter_id,observation_id,kind)
        if image is None:
            raise HTTPException(404,"Diagnostic image not found")
        return Response(image.data,media_type="image/jpeg",headers=image.headers)

    @app.post("/api/v1/meters/{meter_id}/configuration/resume")
    async def confirm_resume(meter_id:str,request:Request):
        check_meter_id(meter_id)
        data=await json_body(request)
        if (not isinstance(data,dict) or data.keys()!={"expected_revision","reference_digest","manual_event_id",
                "previous_observation_id","confirm_replacement"}
                or data["confirm_replacement"] is not True
                or type(data["expected_revision"]) is not int or data["expected_revision"]<0
                or type(data["manual_event_id"]) is not int or data["manual_event_id"]<0
                or not isinstance(data["reference_digest"],str)
                or not re.fullmatch(r"[a-f0-9]{64}",data["reference_digest"])
                or not valid_id(data["previous_observation_id"])):
            raise CalibrationError("Explicit reviewed replacement or resume requires prior observation and manual event")
        if await run_in_threadpool(store.get,meter_id) is None:
            raise HTTPException(404,"Meter not found")
        await run_in_threadpool(readings.confirm_resume,meter_id,data["expected_revision"],data["reference_digest"],
                                data["manual_event_id"],data["previous_observation_id"])
        await refresh_runtime()
        return await run_in_threadpool(readings.overview,meter_id)

    async def calibration_body(request: Request, *, reserve_image=False):
        # The wizard includes a bounded encoded JPEG. Large step updates
        # reserve capacity before accumulating bytes, while small non-image
        # edits remain available during simultaneous captures.
        if reserve_image:
            await claim_image_slot(request)

        async def reserve_large_body(size):
            if size > 65536:
                await claim_image_slot(request)

        try:
            async with asyncio.timeout(calibration_read_timeout_seconds):
                body = await json_bytes(request, MAX_CALIBRATION_JSON_BYTES, on_size=reserve_large_body)
        except TimeoutError:
            raise HTTPException(408, "Configuration upload timed out") from None
        if configuration_parse_slots.locked():
            raise HTTPException(429, "Configuration parsing is busy; try again")
        await configuration_parse_slots.acquire()
        try:
            worker = asyncio.create_task(asyncio.to_thread(parse_calibration_json, body))
        except BaseException:
            configuration_parse_slots.release()
            raise

        def release_parser(completed):
            # A request timeout or cancellation cannot release capacity
            # while the bounded, off-loop parser is still running.
            configuration_parse_slots.release()
            if not completed.cancelled():
                completed.exception()

        worker.add_done_callback(release_parser)
        try:
            async with asyncio.timeout(calibration_parse_timeout_seconds):
                data = await asyncio.shield(worker)
        except TimeoutError:
            raise HTTPException(408, "Configuration parsing timed out") from None
        if not isinstance(data, dict):
            raise CalibrationError("Expected configuration JSON object")
        return data

    def proposal_options(data,base_fields):
        options={k:v for k,v in data.items() if k not in base_fields}
        if set(options) not in (set(),{"digit_roi","wheel_count"},{"anchor_preview"}):
            raise CalibrationError("Invalid proposal options")
        if "digit_roi" in options and (options["digit_roi"] is None or options["wheel_count"] is None):
            raise CalibrationError("Digit strip and count are required")
        if "anchor_preview" in options:
            value=options["anchor_preview"]
            if not isinstance(value,dict) or value.keys()!={"digits","dials","static_anchors"}:
                raise CalibrationError("Anchor preview requires geometry and static anchors")
        return options

    async def compute_proposal(image_input, orientation, revision, geometry_revision, *, encoded=False, options=None):
        if proposal_slots.locked():
            raise ImageError("proposal_busy", "Proposal processing is busy; try again", 429)
        await proposal_slots.acquire()

        def run():
            image = decode_reference_base64(image_input) if encoded else image_input
            if options and "anchor_preview" in options:
                return {"anchor_preview":static_anchor_preview(image,orientation,**options["anchor_preview"],probe=True),
                        "reference":{"raw_digest":image.digest,"orientation":orientation,"revision":revision,"geometry_revision":geometry_revision}}
            return build_proposal(image, orientation, revision, geometry_revision,**(options or {}))

        try:
            worker = asyncio.create_task(asyncio.to_thread(run))
        except BaseException:
            proposal_slots.release()
            raise

        def release_proposal(completed):
            # Never release the CPU slot while a timed-out/cancelled request's
            # actual worker remains active.
            proposal_slots.release()
            if not completed.cancelled():
                completed.exception()

        worker.add_done_callback(release_proposal)
        try:
            async with asyncio.timeout(proposal_timeout_seconds):
                return await asyncio.shield(worker)
        except TimeoutError:
            raise ImageError("proposal_timeout", "Proposal processing timed out; use manual regions", 408) from None

    @app.post("/api/v1/proposals")
    async def propose_transient(request: Request):
        data = await calibration_body(request, reserve_image=True)
        base={"reference_jpeg_base64","orientation"}
        if not base<=data.keys():
            raise CalibrationError("Proposal requires raw JPEG and orientation")
        options=proposal_options(data,base)
        orientation = validate_orientation(data["orientation"])
        return await compute_proposal(data["reference_jpeg_base64"],orientation,None,None,encoded=True,options=options)

    @app.post("/api/v1/meters/{meter_id}/proposals")
    async def propose_stored(meter_id: str, request: Request):
        check_meter_id(meter_id)
        try:
            async with asyncio.timeout(calibration_read_timeout_seconds):
                data = await json_body(request, 16384)
        except TimeoutError:
            raise HTTPException(408,"Stored proposal request timed out") from None
        base={"expected_revision","reference_digest","orientation"}
        if (not isinstance(data,dict) or not base<=data.keys()
                or not isinstance(data["reference_digest"],str)
                or not re.fullmatch(r"[a-f0-9]{64}",data["reference_digest"])):
            raise CalibrationError("Stored proposal requires configuration revision, reference digest and orientation")
        options=proposal_options(data,base)
        orientation = validate_orientation(data["orientation"])
        await claim_image_slot(request)
        snapshot = await run_in_threadpool(store.proposal_snapshot,meter_id,data["expected_revision"],data["reference_digest"])
        if snapshot is None:
            raise HTTPException(404,"Meter not found")
        image,geometry_revision = snapshot
        result = await compute_proposal(image,orientation,data["expected_revision"],geometry_revision,options=options)
        await run_in_threadpool(store.check_proposal_snapshot,meter_id,data["expected_revision"],
                                data["reference_digest"],geometry_revision)
        return result

    @app.get("/api/v1/meters/{meter_id}/portable")
    async def export_portable(meter_id: str, request: Request):
        check_meter_id(meter_id)
        await claim_image_slot(request)
        def run():
            snapshot=store.portable_snapshot(meter_id)
            if snapshot is None: return None
            return validate_portable(snapshot.document(),normalize_name,camera_policy).document()
        document=await run_in_threadpool(run)
        if document is None: raise HTTPException(404,"Meter not found")
        return JSONResponse(document,headers={"Cache-Control":"no-store"})

    @app.post("/api/v1/meters/import/preview")
    async def preview_portable(request: Request):
        data=await calibration_body(request,reserve_image=True)
        setup=await run_in_threadpool(validate_portable,data,normalize_name,camera_policy)
        result=await run_in_threadpool(store.preview_portable,setup)
        return JSONResponse(result,headers={"Cache-Control":"no-store"})

    @app.post("/api/v1/meters/import",status_code=201)
    async def import_portable(request: Request):
        data=await calibration_body(request,reserve_image=True)
        controls={"review_token","confirm_new","acknowledge_conflicts","credentials"}
        confirmations={"confirm_calibration","confirm_baseline"}
        # Legacy import creates an unconfirmed paused copy. The setup wizard
        # can explicitly review both calibration and manual baseline before
        # the same atomic import, without weakening portable validation.
        fields=PORTABLE_FIELDS|(data.keys()&PORTABLE_OPTIONAL_FIELDS)
        confirmed=data.keys()==fields|controls|confirmations
        if confirmed and (data["confirm_calibration"] is not True or data["confirm_baseline"] is not True):
            raise CalibrationError("Explicitly confirm calibration and the initial manual baseline")
        if ((not confirmed and data.keys()!=fields|controls) or data["confirm_new"] is not True
                or type(data["acknowledge_conflicts"]) is not bool
                or not isinstance(data["review_token"],str)
                or re.fullmatch(r"[0-9a-f]{64}",data["review_token"]) is None):
            raise CalibrationError("Explicit portable import confirmation required")
        setup=await run_in_threadpool(validate_portable,{k:v for k,v in data.items() if k in fields},normalize_name,camera_policy)
        credentials=validate_local_credentials(setup,data["credentials"])
        try:
            result=await run_in_threadpool(store.import_portable,setup,data["review_token"],data["acknowledge_conflicts"],credentials,confirmed=confirmed)
        except OverflowError as exc:
            raise HTTPException(409,str(exc)) from exc
        await refresh_runtime()
        return JSONResponse(result,status_code=201,headers={"Cache-Control":"no-store"})

    @app.post("/api/v1/meters/setup", status_code=201)
    async def setup_meter(request: Request):
        data = await calibration_body(request, reserve_image=True)
        keys = {"name","source_id","source_revision","reference_jpeg_base64","orientation","digits","dials","operation",
                "confirm_calibration","confirm_baseline"}
        if not keys<=data.keys() or data.keys()-keys-{"static_anchors"} or ("static_anchors" in data and not isinstance(data["static_anchors"],list)):
            raise CalibrationError("Complete setup requires all configuration fields")
        if data["confirm_calibration"] is not True or data["confirm_baseline"] is not True:
            raise CalibrationError("Explicitly confirm calibration and the initial manual baseline")
        name=normalize_name(data["name"])
        if data["source_id"] is not None and not valid_id(data["source_id"]):
            raise CalibrationError("Invalid camera source ID")
        image=await run_in_threadpool(decode_reference_base64, data["reference_jpeg_base64"])
        try:
            result=await run_in_threadpool(store.create_setup, str(uuid4()), name, data["source_id"], data["source_revision"],
                                           image, data["orientation"], data["digits"], data["dials"], data["operation"], data.get("static_anchors"))
            await refresh_runtime()
            return result
        except OverflowError as exc:
            raise HTTPException(409, str(exc)) from exc

    @app.patch("/api/v1/meters/{meter_id}/configuration")
    async def patch_configuration(meter_id: str, request: Request):
        check_meter_id(meter_id)
        data = await calibration_body(request)
        if not {"expected_revision", "step"} <= data.keys() or not isinstance(data["step"], str):
            raise CalibrationError("Configuration step and expected revision are required")
        step = data["step"]
        expected = data["expected_revision"]
        changes = {key:value for key,value in data.items() if key not in {"expected_revision","step"}}
        image = None
        if step == "source":
            if (not changes or changes.keys() - {"name","source_id","source_revision"}
                    or ("source_id" in changes) != ("source_revision" in changes)):
                raise CalibrationError("Source selection requires the paired source revision")
            if "name" in changes:
                changes["name"] = normalize_name(changes["name"])
            if "source_id" in changes and changes["source_id"] is not None and not valid_id(changes["source_id"]):
                raise CalibrationError("Invalid camera source ID")
        elif step == "reference":
            if "orientation" not in changes or changes.keys() - {"orientation","reference_jpeg_base64"}:
                raise CalibrationError("Reference step requires orientation and optional JPEG")
            if "reference_jpeg_base64" in changes:
                await claim_image_slot(request)
                image = await run_in_threadpool(decode_reference_base64, changes.pop("reference_jpeg_base64"))
        elif step in {"digits","dials","static_anchors"}:
            if changes.keys() != {step}:
                raise CalibrationError("Region step contains invalid fields")
        elif step == "operation":
            if (not {"operation","confirm_baseline"} <= changes.keys()
                    or changes.keys()-{"operation","confirm_baseline","refresh_baseline"}
                    or type(changes["confirm_baseline"]) is not bool
                    or ("refresh_baseline" in changes and type(changes["refresh_baseline"]) is not bool)):
                raise CalibrationError("Operation settings and explicit baseline confirmation flag are required")
        else:
            raise CalibrationError("Unknown configuration step")
        result = await run_in_threadpool(store.patch_configuration, meter_id, expected, step, changes, image)
        if result is None:
            raise HTTPException(404, "Meter not found")
        await refresh_runtime()
        return result

    @app.post("/api/v1/meters/{meter_id}/configuration/confirm")
    async def confirm_configuration(meter_id: str, request: Request):
        check_meter_id(meter_id)
        data = await json_body(request)
        if (not isinstance(data, dict) or data.keys() != {"expected_revision","reference_digest"}
                or not isinstance(data["reference_digest"], str)
                or not re.fullmatch(r"[a-f0-9]{64}",data["reference_digest"])):
            raise CalibrationError("Expected configuration revision and reference digest are required")
        result = await run_in_threadpool(store.confirm_configuration, meter_id,
                                         data["expected_revision"], data["reference_digest"])
        if result is None:
            raise HTTPException(404, "Meter not found")
        await refresh_runtime()
        return result


    @app.post("/api/v1/meters/{meter_id}/configuration/test-recognition")
    async def test_recognition(meter_id: str, request: Request):
        check_meter_id(meter_id)
        try:
            async with asyncio.timeout(3):
                data = await json_body(request, 512)
        except TimeoutError:
            raise HTTPException(408,"Diagnostic request timed out") from None
        if (not isinstance(data,dict) or not {"expected_revision","reference_digest"} <= data.keys()
                or data.keys() - {"expected_revision","reference_digest","engine"}
                or data.get("engine","phase") not in ("phase","stock")
                or type(data["expected_revision"]) is not int or data["expected_revision"] < 0
                or not isinstance(data["reference_digest"],str)
                or not re.fullmatch(r"[a-f0-9]{64}",data["reference_digest"])):
            raise CalibrationError("Expected configuration revision and reference digest are required")
        if proposal_slots.locked():
            raise ImageError("recognition_busy","Local vision processing is busy; try again",429)
        await proposal_slots.acquire()
        worker = None
        try:
            await claim_image_slot(request)
            config = await run_in_threadpool(store.get_configuration,meter_id)
            if config is None:
                raise HTTPException(404,"Meter not found")
            if (config["revision"] != data["expected_revision"]
                    or config["reference"] is None
                    or config["reference"]["digest"] != data["reference_digest"]):
                raise ConfigurationConflict("Reference or configuration changed; reload before testing")
            if config["calibration_status"] != "confirmed":
                raise CalibrationError("Confirm current reference geometry before testing")
            snapshot = await run_in_threadpool(store.proposal_snapshot,meter_id,data["expected_revision"],data["reference_digest"])
            if snapshot is None:
                raise ConfigurationConflict("Meter changed; reload before testing")
            reference, geometry_revision = snapshot
            if geometry_revision != config["geometry_revision"]:
                raise ConfigurationConflict("Geometry changed; reload before testing")
            worker = asyncio.create_task(asyncio.to_thread(
                build_recognition_diagnostic,reference,config,recognition_engine,
                max(0,recognition_timeout_seconds-2),wheel_engine,data.get("engine","phase"),window_model))
            def release(completed):
                proposal_slots.release()
                if not completed.cancelled():
                    completed.exception()
            worker.add_done_callback(release)
            try:
                async with asyncio.timeout(recognition_timeout_seconds):
                    result = await asyncio.shield(worker)
            except TimeoutError:
                raise ImageError("recognition_timeout","Recognition diagnostic timed out",408) from None
            await run_in_threadpool(store.check_proposal_snapshot,meter_id,data["expected_revision"],
                                    data["reference_digest"],geometry_revision)
            return result
        finally:
            # The worker owns CPU slot after creation; a timed-out/cancelled
            # request must not release while native work remains active.
            if worker is None:
                proposal_slots.release()

    # Outer ASGI middleware retains image slots through actual responses.
    app.add_middleware(HoldImageResponseSlots, send_timeout_seconds=image_send_timeout_seconds)
    return app


app = create_app()
