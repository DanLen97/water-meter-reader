"""Independent bounded MQTT output worker, using durable accepted events only.

Stock recognition/clock policy is not qualified. Publication permission defaults
false; no environment or HTTP flag supplies measurement qualification. The
normal app provides the exact reviewed operational identity and a current
model/clock/layout gate only for the limited local V2 policy. Existing owned-topic
cleanup still works with explicit disable/exclusion authorization.
"""
from __future__ import annotations

import asyncio
from contextlib import contextmanager, nullcontext
from datetime import datetime,timedelta,timezone
from threading import Event,Lock
import time
from typing import Callable

from .configuration import configuration_record,load_state,reference_meta
from .reading_store import _context,_last,_event,requires_resume,ReadingConflict,context_event_valid,last_center_event_valid,roller_event_valid
from .operational_identity import OperationalIdentity,V2_OPERATIONAL_POLICY,operational_layout_supported,is_r3_primary_identity
from .mqtt_settings import MqttSettingsStore,PrivateMqttSnapshot
from .mqtt_output import (
    MqttReconciler,OutputJournal,OutputSnapshot,MeterOutput,AcceptedObservation,ReconcileResult,
)
from .mqtt_transport import reconcile_local

_EPOCH=datetime(1970,1,1,tzinfo=timezone.utc)
_MAX_METERS=256

def _not_qualified(_config:dict) -> bool:
    # Do not replace with user-controlled/environment-based enablement. Only
    # a reviewed hardware/clock qualification policy may authorize a meter.
    return False

class _Superseded(Exception):
    pass

def publication_snapshot(settings_store:MqttSettingsStore,
                         qualified:Callable[[dict],bool]=_not_qualified, *, connection=None,
                         operational_identity:OperationalIdentity|None=None) -> tuple[PrivateMqttSnapshot,OutputSnapshot]:
    """Consistent read transaction over private settings/config/accepted rows.

    Current #8 acquisition identity is checked by its own exact read-only
    context helper. Normal operation also requires exact current provenance and
    matching durable history. The legacy explicit `qualified` callback without
    an identity is an in-process synthetic test seam only; create_app never
    enables it. No baseline or diagnostic can become a measurement.
    """
    if operational_identity is not None and operational_identity!=V2_OPERATIONAL_POLICY and not is_r3_primary_identity(operational_identity):
        raise ValueError("Unreviewed operational publication policy")
    with (settings_store.connect() if connection is None else nullcontext(connection)) as db:
        if connection is None:
            db.execute("BEGIN")
        private=settings_store.private_snapshot(db)
        settings=private.settings
        meters=[]
        if settings.enabled and private.broker_key is not None:
            # Only included records are relevant; all included records retain
            # protection of previously owned topics even if no longer eligible.
            # Disabled/demo/unqualified meters do not consume publication capacity.
            rows=db.execute("""SELECT m.* FROM meters m JOIN meter_configuration c ON c.meter_id=m.id
                               WHERE json_extract(c.document, '$.operation.ha_included')=1 ORDER BY m.id""")
            eligible_count=0
            for meter in rows:
                meter_id=meter["id"]
                state=load_state(db,meter_id);reference=reference_meta(db,meter_id)
                config=configuration_record(db,meter,state,reference)
                op=config["operation"]
                included=op["ha_included"] is True
                demo=config["source_id"] is None
                calibrated=(config["calibration_status"]=="confirmed" and
                            config["confirmed_geometry_revision"]==config["geometry_revision"] and
                            op["baseline_confirmed"] is True and reference is not None)
                allowed=False
                event=None
                status="waiting";quality="unknown";errors=0
                acquisition=None
                if (included and not demo and calibrated and op["enabled"] is True and
                    qualified(config) is True and not requires_resume(db,meter_id,state,reference,config["source_id"])
                    and (operational_identity is None or operational_layout_supported(config))):
                    try:
                        context=_context(db,meter_id,config["revision"])
                        acquisition=context.acquisition_revision
                        last=_last(db,meter_id)
                        if is_r3_primary_identity(operational_identity):
                            from .reading_store import r3_event_valid
                            verified_provenance=r3_event_valid(db,last,context,operational_identity)
                        else:
                            verified_provenance=(last is not None and operational_identity is not None and
                                  (last.provenance==operational_identity.serialized or context_event_valid(db,last,context)
                                   or last_center_event_valid(db,last,context) or roller_event_valid(db,last,context)))
                        provenance_ok=(operational_identity is None or (last is not None and verified_provenance
                            and len(last.accepted_digests)==context.frame_count
                            and _event(db.execute("SELECT * FROM accepted_history WHERE meter_id=? AND observation_id=?",
                                                  (meter_id,last.observation_id)).fetchone())==last))
                        if (last is not None and last.acquisition_revision==acquisition and
                            last.calibration_revision==context.layout.calibration_revision and provenance_ok):
                            # A lower physical display may follow only an
                            # explicitly confirmed current manual baseline.
                            # Never derive a reset from a low OCR candidate.
                            reset=db.execute("""SELECT observed_at_ms FROM reading_resumes
                                WHERE meter_id=? AND manual_event_id=? AND source_revision=?
                                AND calibration_revision=? ORDER BY id DESC LIMIT 1""",
                                (meter_id,context.manual_event_id,context.source_revision,context.layout.calibration_revision)).fetchone()
                            reset_at=(_EPOCH+timedelta(milliseconds=reset["observed_at_ms"]) if reset is not None else None)
                            event=AcceptedObservation(last.capture_sequence,last.raw_ml,
                                                      _EPOCH+timedelta(milliseconds=last.observed_at_ms),reset_at)
                            allowed=True
                            status="accepted";quality="unknown" if operational_identity is not None else "good"
                            recent=db.execute("""SELECT status,consecutive_failures,completed_at_ms
                                                 FROM reading_attempts WHERE meter_id=?
                                                 ORDER BY completed_at_ms DESC,observation_id DESC LIMIT 1""",(meter_id,)).fetchone()
                            if recent is not None and recent["completed_at_ms"]>=last.observed_at_ms:
                                errors=recent["consecutive_failures"]
                                if recent["status"]=="rejected":
                                    status="rejected";quality="rejected"
                                elif recent["status"]=="provisional":
                                    status="uncertain";quality="uncertain"
                                elif recent["status"]=="failed":
                                    status="error";quality="unknown"
                    except (ReadingConflict,ValueError,TypeError,OverflowError):
                        # Invalid current policy/evidence abstains. Never use
                        # a stale accepted event or prior manual baseline.
                        allowed=False;event=None
                if allowed:
                    if eligible_count>=_MAX_METERS:
                        allowed=False;event=None
                    else:
                        eligible_count+=1
                meters.append(MeterOutput(meter_id,config["name"],included,calibrated,demo,
                    event,status,quality,errors,publication_allowed=allowed,
                    configuration_revision=config["revision"],source_revision=config["source_revision"],
                    acquisition_revision=acquisition))
        return private,OutputSnapshot(private.revision,settings.enabled,private.broker_key,
                                      private.cleanup_authorized,tuple(meters))

class MqttRuntime:
    """Periodic independent worker; no acquisition or physical acceptance.

    Single one-shot bounded transport per tick. No queued historical readings.
    A stop or committed config change invalidates the load callback before
    every outbound operation; the active socket is disposed, never reused.
    """
    def __init__(self,settings:MqttSettingsStore,*,qualified:Callable[[dict],bool]=_not_qualified,
                 interval:float=5,refresh_interval:float=300,timeout:float=3,budget:float=15,
                 operational_identity:OperationalIdentity|None=None,qualification_lease=None,qualification_sample=None):
        if not .05<=interval<=300 or not interval<=refresh_interval<=86400:
            raise ValueError("Invalid MQTT worker schedule")
        self.settings=settings
        self.qualified=qualified
        if operational_identity is not None and operational_identity!=V2_OPERATIONAL_POLICY and not is_r3_primary_identity(operational_identity):
            raise ValueError("Unreviewed operational publication policy")
        if operational_identity is not None and (not callable(qualification_lease) or not callable(qualification_sample)):
            raise ValueError("Operational publication requires a revocable clock lease")
        self.operational_identity=operational_identity
        self.qualification_lease=qualification_lease
        self.qualification_sample=qualification_sample
        self.interval=interval
        self.refresh_interval=refresh_interval
        self.timeout=timeout
        self.budget=budget
        self._stop=Event()
        self._wake=asyncio.Event()
        self._lock=Lock()
        self._refreshing=False
        self._last_refresh=float("-inf")
        self._broker_revision=None

    def stop(self) -> None:
        """Signal lifecycle worker from owning async loop."""
        self._stop.set()
        self._wake.set()

    @contextmanager
    def idle_guard(self):
        """Prevent stale journal reservations while deleting a local meter.

        Do not wait on a worker performing network I/O; callers report busy.
        The protected local transaction never initiates transport or cleanup.
        """
        acquired=self._lock.acquire(blocking=False)
        try:
            yield acquired
        finally:
            if acquired:self._lock.release()

    def tick(self) -> ReconcileResult:
        if self._stop.is_set() or not self._lock.acquire(blocking=False):
            return ReconcileResult("superseded")
        private=None
        journal=None
        try:
            def sample_clock():
                try:
                    return self.qualification_sample().verified is True
                except (ValueError,TypeError,AttributeError,OverflowError):
                    return False
            # sample before constructing a snapshot; readiness is last observed,
            # never an unconditional promise that time has not since jumped.
            sampled=self.operational_identity is None or sample_clock()
            qualified=self.qualified if sampled else _not_qualified
            private,snapshot=publication_snapshot(self.settings,qualified,operational_identity=self.operational_identity)
            if self._stop.is_set():
                return ReconcileResult("superseded")
            if not snapshot.enabled and not snapshot.cleanup_authorized:
                result=ReconcileResult("disabled",cleanup_pending=self.settings.public()["cleanup_pending"])
            else:
                def needs_clock(value):
                    return self.operational_identity is not None and any(m.publication_allowed and m.latest_accepted is not None
                                                                        for m in value.meters)
                # Bind readiness epoch before network work, without holding
                # its lock. An ABA recovery cannot resurrect this send batch.
                clock_lease=self.qualification_lease() if needs_clock(snapshot) else None
                def clock_current(value):
                    return not needs_clock(value) or (clock_lease is not None and callable(getattr(clock_lease,"guard",None)) and clock_lease())
                journal=OutputJournal(str(self.settings.path))
                reconciler=MqttReconciler(private.installation_id,journal)
                def load():
                    if self._stop.is_set():
                        raise _Superseded
                    current,value=publication_snapshot(self.settings,qualified,operational_identity=self.operational_identity)
                    # Credentials/authority/revision must match the private
                    # settings passed to the transport, not just endpoint key.
                    if current!=private or not clock_current(value):
                        raise _Superseded
                    return value
                @contextmanager
                def send_gate(expected):
                    # All settings, configuration and accepted-reading commits
                    # use this same database writer lock. Revalidate on the very
                    # same transaction, then start the bounded nonblocking send.
                    # No journal writes, connect, network wait or ACK wait here.
                    with self.settings.connect() as db:
                        db.execute("BEGIN IMMEDIATE")
                        # Writer lock first, clock guard second, matching the
                        # acceptance transaction. No clock lock while acquiring
                        # SQLite, connecting, waiting for PUBACK or doing I/O.
                        if needs_clock(expected) and (clock_lease is None or not callable(getattr(clock_lease,"guard",None))):
                            raise _Superseded
                        with clock_lease.guard() if needs_clock(expected) else nullcontext():
                            current,value=publication_snapshot(self.settings,qualified,connection=db,operational_identity=self.operational_identity)
                            if self._stop.is_set() or current!=private or value!=expected:
                                raise _Superseded
                            # The read-only snapshot itself may take time. Take
                            # the actual clock observation last, and revalidate
                            # the bound epoch before admitting the send.
                            if (needs_clock(expected) and not sample_clock()) or not clock_current(expected):
                                raise _Superseded
                            yield True
                broker_revision=(private.broker_key,private.revision)
                if self._broker_revision!=broker_revision:
                    self._broker_revision=broker_revision
                    self._refreshing=False
                    self._last_refresh=float("-inf")
                if (snapshot.enabled and private.broker_key is not None and not self._refreshing and
                    time.monotonic()-self._last_refresh>=self.refresh_interval):
                    # Persist outstanding ACK reset once per refresh cycle so
                    # another bounded tick can finish the unsent tail.
                    journal.invalidate_acknowledgements(private.installation_id,private.broker_key)
                    self._refreshing=True
                result=reconcile_local(private.settings,reconciler,load,policy=self.settings.policy,
                                       timeout=self.timeout,budget=self.budget,send_gate=send_gate)
                if result.status in ("ready","blocked","disabled"):
                    if self._refreshing:
                        self._last_refresh=time.monotonic()
                        self._refreshing=False
                elif not self._refreshing:
                    self._last_refresh=float("-inf")
            self.settings.record_worker_result(private.revision,result)
            return result
        except _Superseded:
            return ReconcileResult("superseded")
        except Exception:
            # Never expose credential/URL/transport exception detail or
            # attempt a fallback publication after a failed state snapshot.
            result=ReconcileResult("blocked")
            if private is not None:
                try:
                    self.settings.record_worker_result(private.revision,result)
                except Exception:
                    pass
            return result
        finally:
            try:
                if journal is not None:
                    journal.close()
            finally:
                self._lock.release()

    async def run(self) -> None:
        """Application lifespan owns this task; cancellation drains active tick."""
        while not self._stop.is_set():
            task=asyncio.create_task(asyncio.to_thread(self.tick))
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                self.stop()
                while not task.done():
                    try:
                        await asyncio.shield(task)
                    except asyncio.CancelledError:
                        continue
                    except Exception:
                        break
                if not task.cancelled():
                    task.exception()
                raise
            if self._stop.is_set():
                break
            try:
                await asyncio.wait_for(self._wake.wait(),timeout=self.interval)
            except TimeoutError:
                pass
            self._wake.clear()
