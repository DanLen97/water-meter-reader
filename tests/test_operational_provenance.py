"""Deterministic operational provenance; synthetic frames and in-memory MQTT only."""
from dataclasses import replace
from io import BytesIO
import hashlib
from PIL import Image,ImageDraw
from reader.scheduler_runtime import ClockSample
from test_host_clock import SyntheticClock,SECOND
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from threading import RLock
from unittest.mock import patch

from fastapi.testclient import TestClient
from reader.app import create_app
from reader.consensus import Attempt,Frame,RegionEvidence,Status,evaluate_burst
from reader.images import verify_jpeg
from reader.mqtt_runtime import MqttRuntime,publication_snapshot
from reader.mqtt_settings import MqttSettingsStore
from reader.operational_identity import V2_CONTEXT_POLICY, V2_OPERATIONAL_POLICY as IDENTITY,V2_OPERATIONAL_SPEC,approved_operational_identity,operational_layout_supported
from reader.reading_store import DiagnosticPair,ReadingStore,Retention
from reader.physics_context import Context,Capture,Digit,native_attempt,operational_limits,serialize_context
from reader.consensus import Policy
from reader.store import Store
from reader.scheduler import GuardedLease
from test_calibration_api import OPERATION,BASE_ORIENTATION,reference
from test_reading_store import METER,SOURCE,POLICY

JPEG=verify_jpeg(reference(384,96))
DIGITS=[{"id":f"roller-{i}","rect":{"x":50_000+i*112_000,"y":250_000,"width":95_000,"height":400_000},"exponent":4-i} for i in range(8)]


class MockTransport:
    def __init__(self):self.broker_key=None;self.messages=[];self.connections=0;self.gate=None;self.before_send=None
    def connect(self):self.connections+=1;return True
    def publish(self,topic,payload,*,qos,retain):
        assert qos==1 and retain is True
        if self.before_send is not None:self.before_send()
        with self.gate() as authorized:
            if authorized is not True:return False
            self.messages.append((topic,payload))
        return True


class OperationalStoreTests(unittest.TestCase):
    def setUp(self):
        temp=TemporaryDirectory();self.addCleanup(temp.cleanup)
        self.store=Store(Path(temp.name)/"db.sqlite3");self.store.initialize()
        self.store.create_source(SOURCE,"Synthetic camera","http://192.168.10.2/image",None,None)
        self.config=self.store.create_setup(METER,"Synthetic eight",SOURCE,0,JPEG,BASE_ORIENTATION,DIGITS,[],{
            **OPERATION,"baseline_m3":"1.234","max_rate_m3_per_hour":"360","enabled":True,"ha_included":False})
        with self.store.connect() as db:
            db.execute("UPDATE manual_baseline_events SET recorded_at=? WHERE meter_id=?",("2025-01-01T00:00:00+00:00",METER))
        self.readings=ReadingStore(self.store,operational_identity=IDENTITY)
        self.settings=MqttSettingsStore(self.store.path);self.settings.initialize()

    def decision(self,readings=None,*,operational=True,verified=True,raw=None,miss=False,clock_session=None):
        readings=readings or self.readings
        config=self.store.get_configuration(METER)
        frame_count=config["operation"]["frames_per_attempt"]
        fence=readings.prepare(METER,config["revision"],frame_count,clock_session=clock_session)
        value=fence.snapshot.confirmed.raw_ml+1000 if raw is None else raw
        started=max(fence.snapshot.confirmed.observed_at_ms,fence.snapshot.watermark.observed_at_ms)+1000
        frames=[]
        for i in range(frame_count):
            seq=fence.first_sequence+i
            regions=[]
            for j,r in enumerate(fence.layout.regions):
                contribution=(value//r.weight_ml)%10*r.weight_ml
                if operational:
                    regions.append(RegionEvidence(r.id,contribution if not (miss and j==0) else None,None,
                                                  "unknown" if miss and j==0 else "resolved",raw_score_ppm=990_000))
                else:regions.append(RegionEvidence(r.id,contribution,990_000,"resolved"))
            frames.append(Frame(METER,fence.snapshot.calibration_revision,fence.snapshot.acquisition_revision,
                fence.capture_id(seq),seq,started+i*1000,tuple(regions),None if operational else 990_000,
                not operational,registration_gate=operational))
        attempt=Attempt(tuple(frames),started,started+(frame_count-1)*1000+500,verified)
        policy=replace(POLICY,frame_count=frame_count,adapter_policy_id=IDENTITY.policy_id if operational else None)
        result=evaluate_burst(fence.snapshot,fence.layout,attempt,policy)
        return fence,result,attempt.completed_at_ms

    def burst(self,fence):
        images=[]
        for seq in range(fence.first_sequence,fence.last_sequence+1):
            color=tuple(hashlib.sha256(fence.capture_id(seq).encode()).digest()[:3])
            image=Image.open(BytesIO(JPEG.data)).convert("RGB")
            ImageDraw.Draw(image).rectangle((0,0,20,20),fill=color)
            out=BytesIO();image.save(out,format="JPEG")
            images.append(verify_jpeg(out.getvalue()))
        return tuple(images)

    def commit(self,fence,decision,done,*,provenance=IDENTITY,readings=None,lease=lambda:True,
               images=None,accepted_digests=None,**metadata):
        images=images or self.burst(fence)
        if accepted_digests is None:
            accepted_digests=tuple(i.digest for i in images) if provenance is not None and decision.status==Status.ACCEPTED else ()
        return (readings or self.readings).record(fence,decision,completed_at_ms=done,lease_check=lease,
                 provenance=provenance,diagnostic=DiagnosticPair(images[-1],JPEG),accepted_digests=accepted_digests,**metadata)

    def accepted(self,**kwargs):
        fence,decision,done=self.decision(**kwargs);self.assertEqual(decision.status,Status.ACCEPTED,decision)
        self.assertTrue(self.commit(fence,decision,done,provenance=IDENTITY if kwargs.get("operational",True) else None,
                                    readings=kwargs.get("readings")))
        return self.readings.last_accepted(METER)

    def include(self):
        cfg=self.store.get_configuration(METER)
        fields={k:v for k,v in cfg["operation"].items() if k not in {"baseline_confirmed","baseline_confirmation_error"}}
        return self.store.patch_configuration(METER,cfg["revision"],"operation",{"operation":{**fields,"ha_included":True},"confirm_baseline":False})

    def enable_global(self):self.settings.patch(self.settings.public()["revision"],{"url":"mqtt://192.168.10.2","enabled":True})

    def _context_attempt(self,session,*,score=600_000):
        cfg=self.store.get_configuration(METER)
        fence=self.readings.prepare(METER,cfg["revision"],cfg["operation"]["frames_per_attempt"],clock_session=session)
        self.assertIsNotNone(fence.context_latest)
        self.assertIsNotNone(fence.context_anchor)
        latest=fence.context_latest
        images=self.burst(fence)
        started=max(latest.time_ms,fence.snapshot.watermark.observed_at_ms)+1_000
        captures=tuple(Capture(latest.identity,fence.capture_id(seq),seq,started+i*1_000,image.digest,True,
            tuple(Digit(j,latest.raw_ml//r.weight_ml%10,score if j==0 else 950_000,750_000,j,8)
                   for j,r in enumerate(fence.layout.regions)),started+i*1_000)
            for i,(seq,image) in enumerate(zip(range(fence.first_sequence,fence.last_sequence+1),images)))
        limits=operational_limits(fence.layout,len(captures),360_000_000)
        evidence=Context(latest.identity,latest,fence.context_anchor,fence.snapshot.watermark.sequence,
            fence.snapshot.watermark.observed_at_ms,limits,True,started,captures[-1].time_ms+500,captures,session)
        policy=Policy(limits.max_ml_per_hour,limits.frame_count,900_000,900_000,limits.min_spacing_ms,limits.max_span_ms,
            limits.max_age_ms,limits.long_gap_ms,limits.resolution_ml*10,300_000,limits.resolution_ml*2,V2_CONTEXT_POLICY.policy_id)
        attempt=native_attempt(evidence,fence.layout)
        result=evaluate_burst(fence.snapshot,fence.layout,attempt,policy,physics_context=evidence)
        self.assertEqual(result.status,Status.ACCEPTED,result)
        self.assertEqual(evaluate_burst(fence.snapshot,fence.layout,attempt,replace(policy,adapter_policy_id=IDENTITY.policy_id)).status,Status.REJECTED)
        return fence,result,evidence,images

    def _last_center_attempt(self,session,complete_index=0):
        from reader.last_center import Capture as LastCapture,LastCenterContext,native_attempt as last_attempt
        from reader.operational_identity import V2_LAST_CENTER_POLICY
        cfg=self.store.get_configuration(METER)
        fence=self.readings.prepare(METER,cfg["revision"],2,clock_session=session)
        self.assertIsNotNone(fence.context_latest);self.assertEqual(fence.context_latest,fence.context_anchor)
        prior=fence.context_latest
        images=self.burst(fence)
        started=max(prior.time_ms,fence.snapshot.watermark.observed_at_ms)+1000
        captures=tuple(LastCapture(prior.identity,fence.capture_id(seq),seq,started+i*1000,image.digest,True,
            tuple(Digit(j,prior.raw_ml//r.weight_ml%10,960000 if j==7 else 900000,750000,j,8 if i==complete_index else 7)
                  for j,r in enumerate(fence.layout.regions) if j<(8 if i==complete_index else 7)),
            started+i*1000,8 if i==complete_index else 7,i!=complete_index,None if i==complete_index else "window_center_unmatched")
            for i,(seq,image) in enumerate(zip(range(fence.first_sequence,fence.last_sequence+1),images)))
        limits=operational_limits(fence.layout,2,360000000)
        evidence=LastCenterContext(prior.identity,prior,fence.snapshot.watermark.sequence,fence.snapshot.watermark.observed_at_ms,
            limits,True,started,captures[-1].time_ms+500,captures,session)
        policy=Policy(limits.max_ml_per_hour,2,900000,900000,limits.min_spacing_ms,limits.max_span_ms,
            limits.max_age_ms,limits.long_gap_ms,limits.resolution_ml*10,300000,limits.resolution_ml*2,V2_LAST_CENTER_POLICY.policy_id)
        result=evaluate_burst(fence.snapshot,fence.layout,last_attempt(evidence,fence.layout),policy,last_center_context=evidence)
        self.assertEqual(result.status,Status.ACCEPTED,result)
        return fence,result,evidence,images

    def test_last_center_writer_proves_actual_capture_and_consumes_both(self):
        from reader.operational_identity import V2_LAST_CENTER_POLICY
        session="00000000-0000-4000-8000-000000000001:0"
        cfg=self.store.get_configuration(METER)
        fields={k:v for k,v in cfg["operation"].items() if k not in {"baseline_confirmed","baseline_confirmation_error"}}
        self.store.patch_configuration(METER,cfg["revision"],"operation",{"operation":{**fields,"frames_per_attempt":2,"ha_included":True},"confirm_baseline":False})
        self.enable_global()
        fence,decision,done=self.decision(clock_session=session)
        self.assertTrue(self.commit(fence,decision,done,clock_session=session,clock_monotonic_ms=decision.accepted.observed_at_ms))
        anchor=self.readings.last_accepted(METER)
        fence,decision,evidence,images=self._last_center_attempt(session)
        self.assertEqual(decision.accepted.capture_sequence,fence.first_sequence)
        def record(proof=evidence,decision=decision,**kwargs):
            fields={"clock_session":session,"clock_monotonic_ms":evidence.frames[0].monotonic_ms,
                "last_center_context":proof,"provenance":V2_LAST_CENTER_POLICY,"images":images,**kwargs}
            return self.commit(fence,decision,evidence.completed_ms,**fields)
        self.assertFalse(record(None))
        self.assertFalse(record(replace(evidence,prior=replace(evidence.prior,observation_id="wrong"))))
        f=evidence.frames[0];partial=evidence.frames[1]
        for forged in (replace(evidence,clock_verified=False),
                       replace(evidence,identity=replace(evidence.identity,source="other")),
                       replace(evidence,watermark_sequence=evidence.watermark_sequence+1),
                       replace(evidence,frames=(replace(f,digest="0"*64),partial)),
                       replace(evidence,frames=(f,replace(partial,center_count=8))),
                       replace(evidence,frames=(f,replace(partial,sequence=f.sequence))),
                       replace(evidence,frames=(f,replace(partial,digits=(replace(partial.digits[0],raw_score_ppm=899999),*partial.digits[1:]))))):
            self.assertFalse(record(forged))
        self.assertFalse(record(clock_session=session[:-1]+"1"))
        self.assertFalse(record(lease=lambda:False))
        self.assertFalse(record(decision=replace(decision,accepted=replace(decision.accepted,capture_sequence=fence.last_sequence))))
        self.assertFalse(record(clock_monotonic_ms=evidence.frames[1].monotonic_ms))
        self.assertEqual(self.readings.last_accepted(METER),anchor)
        self.assertTrue(record())
        self.assertFalse(record())
        event=self.readings.last_accepted(METER)
        self.assertEqual(event.provenance,V2_LAST_CENTER_POLICY.serialized)
        self.assertEqual(event.capture_sequence,fence.first_sequence)
        self.assertEqual(event.observed_at_ms,evidence.frames[0].time_ms)
        self.assertEqual(event.accepted_digests,tuple(f.digest for f in evidence.frames))
        dto=self.readings.overview(METER)
        self.assertTrue(dto["last_accepted"]["partial_corroboration"])
        self.assertTrue(dto["latest_attempt"]["partial_corroboration"])
        self.assertEqual(dto["latest_attempt"]["partial_raw_score_ppm"],900000)
        self.assertEqual(dto["latest_attempt"]["complete_last_score_ppm"],960000)
        self.assertEqual(dto["latest_attempt"]["complete_capture_index"],0)
        self.assertIsNone(dto["latest_attempt"]["model_score_ppm"])
        cfg=self.store.get_configuration(METER)
        following=self.readings.prepare(METER,cfg["revision"],2,clock_session=session)
        self.assertIsNone(following.context_latest)
        self.assertIsNone(following.context_anchor)
        self.assertEqual(following.snapshot.watermark.sequence,fence.last_sequence)
        self.assertEqual(following.snapshot.watermark.observed_at_ms,evidence.frames[1].time_ms)
        _,snapshot=publication_snapshot(self.settings,lambda _:True,operational_identity=IDENTITY)
        output=next(m for m in snapshot.meters if m.meter_id==METER)
        self.assertTrue(output.publication_allowed)
        from datetime import datetime,timezone,timedelta
        self.assertEqual(output.latest_accepted.event_sequence,fence.first_sequence)
        self.assertEqual(output.latest_accepted.observed_at,datetime(1970,1,1,tzinfo=timezone.utc)+timedelta(milliseconds=evidence.frames[0].time_ms))
        # History chart shares the real accepted event time, not the later
        # consumed partial capture or a fabricated second measurement.
        series=self.readings.reading_series(METER)
        self.assertEqual(len(series["points"]),2)
        self.assertEqual(series["points"][-1],{"observed_at_ms":evidence.frames[0].time_ms,
                                               "raw_m3":dto["last_accepted"]["raw_m3"],"break_before":False})
        # Publication rechecks original complete index, proof hash and actual
        # scores. Optional diagnostic pruning cannot invalidate the proof.
        def allowed_output():
            _,snapshot=publication_snapshot(self.settings,lambda _:True,operational_identity=IDENTITY)
            return next(m for m in snapshot.meters if m.meter_id==METER).publication_allowed
        ReadingStore(self.store,Retention(diagnostic_count=0)).apply_retention()
        self.assertTrue(allowed_output())
        for field,bad,good in (("complete_capture_index",1,0),("raw_score_ppm",910000,900000),
                               ("complete_last_score_ppm",970000,960000)):
            with self.store.connect() as db:
                db.execute(f"UPDATE reading_last_center_evidence SET {field}=? WHERE observation_id=?",(bad,event.observation_id))
            self.assertFalse(allowed_output())
            with self.store.connect() as db:
                db.execute(f"UPDATE reading_last_center_evidence SET {field}=? WHERE observation_id=?",(good,event.observation_id))
            self.assertTrue(allowed_output())
        with self.store.connect() as db:
            db.execute("DELETE FROM reading_last_center_evidence WHERE observation_id=?",(event.observation_id,))
        self.assertFalse(allowed_output())

    def test_v10_upgrade_never_invents_partial_proof(self):
        old=self.accepted()
        with self.store.connect() as db:
            db.execute("DROP TABLE reading_last_center_evidence")
            db.execute("PRAGMA user_version=10")
        self.store.initialize()
        self.assertEqual(self.readings.last_accepted(METER),old)
        dto=self.readings.overview(METER)
        self.assertNotIn("partial_corroboration",dto["last_accepted"])
        self.assertNotIn("partial_corroboration",dto["latest_attempt"])
        with self.store.connect() as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0],23)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM reading_last_center_evidence").fetchone()[0],0)

    def test_context_writer_rederives_bound_proof_and_mqtt_revalidates(self):
        session="00000000-0000-4000-8000-000000000001:0"
        self.include();self.enable_global()
        fence,decision,done=self.decision(clock_session=session)
        self.assertTrue(self.commit(fence,decision,done,clock_session=session,clock_monotonic_ms=decision.accepted.observed_at_ms))
        anchor=self.readings.last_accepted(METER)
        fence,decision,evidence,images=self._context_attempt(session)
        def record(proof=evidence,decision=decision,**kwargs):
            fields={"clock_session":session,"clock_monotonic_ms":evidence.frames[-1].monotonic_ms,
                    "physics_context":proof,"provenance":V2_CONTEXT_POLICY,"images":images,**kwargs}
            return self.commit(fence,decision,evidence.completed_ms,**fields)
        f=evidence.frames[0];d=f.digits[0]
        for forged in (None,replace(evidence,anchor=replace(evidence.anchor,observation_id="wrong")),
                replace(evidence,clock_verified=False),
                replace(evidence,identity=replace(evidence.identity,source="other")),
                replace(evidence,frames=(replace(f,digest="0"*64),*evidence.frames[1:])),
                replace(evidence,frames=(replace(f,sequence=f.sequence+1),*evidence.frames[1:])),
                replace(evidence,frames=(replace(f,digits=(replace(d,raw_score_ppm=700_000),*f.digits[1:])),*evidence.frames[1:]))):
            self.assertFalse(record(forged))
        self.assertFalse(record(decision=replace(decision,candidates=(replace(decision.candidates[0],minimum_raw_score_ppm=900_000),*decision.candidates[1:]))))
        self.assertFalse(record(clock_session=session[:-1]+"1"))
        self.assertFalse(record(clock_monotonic_ms=evidence.frames[-1].monotonic_ms+1))
        self.assertEqual(self.readings.last_accepted(METER),anchor)
        self.assertTrue(record())
        self.assertFalse(record())
        event=self.readings.last_accepted(METER)
        self.assertEqual(event.provenance,V2_CONTEXT_POLICY.serialized)
        def output():
            _,snapshot=publication_snapshot(self.settings,lambda _:True,operational_identity=IDENTITY)
            return next(m for m in snapshot.meters if m.meter_id==METER)
        self.assertTrue(output().publication_allowed)
        # Ordinary diagnostic retention is independent of acceptance proof.
        ReadingStore(self.store,Retention(diagnostic_count=0)).apply_retention()
        self.assertTrue(output().publication_allowed)
        self.assertFalse(self.readings.overview(METER)["latest_attempt"]["has_diagnostic"])
        with self.store.connect() as db:
            db.execute("UPDATE reading_context_evidence SET raw_score_ppm=700000 WHERE observation_id=?",(event.observation_id,))
        self.assertFalse(output().publication_allowed)
        with self.store.connect() as db:
            db.execute("UPDATE reading_context_evidence SET raw_score_ppm=600000,proof=? WHERE observation_id=?",
                (serialize_context(replace(evidence,anchor=replace(evidence.anchor,observation_id="wrong"))),event.observation_id))
        self.assertFalse(output().publication_allowed)
        with self.store.connect() as db:
            db.execute("UPDATE reading_context_evidence SET proof=? WHERE observation_id=?",(serialize_context(evidence),event.observation_id))
        self.assertTrue(output().publication_allowed)
        # Bounded history can remove the independent anchor: previously
        # validated current event remains publishable, but no new contextual
        # acceptance can use a pruned anchor.
        ReadingStore(self.store,Retention(history_count=1)).apply_retention()
        self.assertTrue(output().publication_allowed)
        cfg=self.store.get_configuration(METER)
        next_fence=self.readings.prepare(METER,cfg["revision"],cfg["operation"]["frames_per_attempt"],clock_session=session)
        self.assertIsNone(next_fence.context_anchor)
        with self.store.connect() as db:
            db.execute("DELETE FROM reading_context_evidence WHERE observation_id=?",(event.observation_id,))
        self.assertFalse(output().publication_allowed)

    def test_roller_migration_preserves_existing_events_without_backfill(self):
        self.accepted()
        old=self.readings.last_accepted(METER)
        with self.store.connect() as db:
            db.execute("DROP TABLE reading_roller_evidence")
            db.execute("PRAGMA user_version=12")
        self.store.initialize()
        self.assertEqual(self.readings.last_accepted(METER),old)
        self.assertNotIn("roller_corroboration",self.readings.overview(METER)["last_accepted"])
        with self.store.connect() as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0],23)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM reading_roller_evidence").fetchone()[0],0)

    def test_v9_migration_does_not_invent_clock_anchor_for_old_v1_events(self):
        self.accepted()
        old=self.readings.last_accepted(METER)
        with self.store.connect() as db:
            db.execute("DROP TABLE reading_context_clock")
            db.execute("DROP TABLE reading_context_evidence")
            db.execute("PRAGMA user_version=9")
        self.store.initialize()
        self.assertEqual(self.readings.last_accepted(METER),old)
        self.assertNotIn("context_assisted",self.readings.overview(METER)["last_accepted"])
        cfg=self.store.get_configuration(METER)
        fence=self.readings.prepare(METER,cfg["revision"],cfg["operation"]["frames_per_attempt"],
            clock_session="00000000-0000-4000-8000-000000000001:0")
        self.assertIsNone(fence.context_anchor)

    def test_complete_native_burst_model_score_is_minimum_across_frames_only(self):
        fence,decision,done=self.decision()
        self.assertEqual(decision.status,Status.ACCEPTED)
        candidate=replace(decision.candidates[-1],minimum_raw_score_ppm=942_123)
        decision=replace(decision,candidates=(*decision.candidates[:-1],candidate))
        self.assertTrue(self.commit(fence,decision,done,duration_ms=3150))
        event=self.readings.last_accepted(METER)
        self.assertEqual(event.provenance,IDENTITY.serialized)
        path="/api/v1/meters/"+METER
        with TestClient(create_app(self.store.path,start_scheduler=False),base_url="http://localhost") as client:
            reading=client.get(path+"/reading").json()
            history=client.get(path+"/history").json()
        attempt=reading["latest_attempt"]
        self.assertEqual(attempt["duration_ms"],3150)
        self.assertEqual(attempt["model_score_ppm"],942_123)
        self.assertIsNone(attempt["quality_ppm"])
        self.assertEqual(reading["latest_diagnostic"],attempt)
        self.assertEqual(history["attempts"][0],attempt)
        self.assertNotIn("model_score_ppm",reading["last_accepted"])
        # A rejected incomplete/clock-gated attempt may have elapsed time
        # but cannot masquerade as an accepted model score.
        fence,rejected,done=self.decision(verified=False)
        self.assertTrue(self.commit(fence,rejected,done,duration_ms=2700))
        latest=self.readings.overview(METER)["latest_attempt"]
        self.assertEqual(latest["duration_ms"],2700)
        self.assertIsNone(latest["model_score_ppm"])
        self.assertEqual(self.readings.last_accepted(METER),event)

    def test_v7_upgrade_never_backfills_model_score_or_duration(self):
        fence,decision,done=self.decision()
        self.assertTrue(self.commit(fence,decision,done,duration_ms=3150))
        event=self.readings.last_accepted(METER);old=self.readings.overview(METER)
        self.assertEqual(old["latest_attempt"]["model_score_ppm"],990_000)
        self.assertEqual(old["latest_attempt"]["duration_ms"],3150)
        with self.store.connect() as db:
            db.execute("ALTER TABLE reading_attempts DROP COLUMN duration_ms")
            db.execute("ALTER TABLE reading_attempts DROP COLUMN model_score_ppm")
            db.execute("PRAGMA user_version=7")
        self.store.initialize()
        upgraded=self.readings.overview(METER)
        self.assertEqual(upgraded["last_accepted"],old["last_accepted"])
        self.assertEqual(upgraded["latest_attempt"],{**old["latest_attempt"],"duration_ms":None,"model_score_ppm":None})
        self.assertEqual(upgraded["latest_diagnostic"],upgraded["latest_attempt"])
        self.assertEqual(self.readings.last_accepted(METER),event)
        self.assertEqual(self.readings.history(METER),[event])
        with self.store.connect() as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0],23)
            self.assertEqual(tuple(db.execute("SELECT duration_ms,model_score_ppm FROM reading_attempts").fetchone()),(None,None))

    def test_exact_registry_and_confirmed_physical_scope(self):
        self.assertEqual(approved_operational_identity(V2_OPERATIONAL_SPEC),IDENTITY)
        for changes in ({"model_id":"alternate"},{"size":1},{"sha256":"0"*64},{"manifest_sha256":None},{"manifest_sha256":"0"*64}):
            self.assertIsNone(approved_operational_identity(replace(V2_OPERATIONAL_SPEC,**changes)))
        self.assertTrue(operational_layout_supported(self.config))
        for bad in ({**self.config,"calibration_status":"needs_confirmation"},{**self.config,"digits":DIGITS[:-1]},
                    {**self.config,"digits":list(reversed(DIGITS))},{**self.config,"dials":[{}]},
                    {**self.config,"digits":[{**DIGITS[0],"rect":DIGITS[-1]["rect"]},*DIGITS[1:]]}):
            self.assertFalse(operational_layout_supported(bad))

    def test_v6_migration_existing_accepted_rows_remain_unprovenanced(self):
        legacy=ReadingStore(self.store)
        event=self.accepted(readings=legacy,operational=False)
        self.assertIsNone(event.provenance)
        with self.store.connect() as db:
            db.execute("ALTER TABLE accepted_history DROP COLUMN provenance")
            db.execute("ALTER TABLE last_accepted DROP COLUMN provenance")
            db.execute("ALTER TABLE accepted_history DROP COLUMN accepted_digests")
            db.execute("ALTER TABLE last_accepted DROP COLUMN accepted_digests")
            db.execute("PRAGMA user_version=6")
        self.store.initialize()
        self.assertEqual(self.readings.last_accepted(METER),event)
        self.assertEqual(self.readings.history(METER),[event])
        with self.store.connect() as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0],23)
            self.assertEqual(tuple(db.execute("SELECT provenance,accepted_digests FROM last_accepted").fetchone()),(None,None))

    def test_provenance_required_raw_gates_static_burst_and_accepted_pair(self):
        fence,decision,done=self.decision();self.assertEqual(decision.status,Status.ACCEPTED,decision)
        self.assertFalse(self.commit(fence,decision,done,provenance=None))
        self.assertFalse(self.commit(fence,decision,done,provenance=replace(IDENTITY,model_sha256="0"*64)))
        self.assertFalse(self.commit(fence,decision,done,readings=ReadingStore(self.store)))
        self.assertFalse(self.commit(fence,decision,done,lease=lambda:False))
        first=decision.candidates[0]
        for forged in (replace(first,minimum_raw_score_ppm=899_999),replace(first,registration_gate=False),
                       replace(first,minimum_confidence_ppm=990_000),replace(first,raw_ml=first.raw_ml+1000)):
            with self.assertRaises(ValueError):
                self.commit(fence,replace(decision,candidates=(forged,*decision.candidates[1:])),done)
        self.assertIsNone(self.readings.last_accepted(METER))
        self.assertTrue(self.commit(fence,decision,done))
        event=self.readings.last_accepted(METER)
        self.assertEqual(event.provenance,IDENTITY.serialized)
        self.assertEqual(self.readings.history(METER),[event])
        overview=self.readings.overview(METER)
        self.assertEqual(overview["last_accepted"]["operational_policy_id"],IDENTITY.policy_id)
        self.assertEqual(overview["latest_diagnostic"],overview["latest_attempt"])
        self.assertIsNone(overview["latest_attempt"]["quality_ppm"])
        self.assertIsNone(overview["latest_attempt"]["optical_hint_m3"])
        self.assertEqual(self.readings.diagnostic_image(METER,event.observation_id,"overlay"),JPEG)
        self.assertFalse(self.commit(fence,decision,done),"reservation consumed exactly once")

    def test_two_independent_frames_support_normal_new_default_policy(self):
        cfg=self.store.get_configuration(METER)
        fields={k:v for k,v in cfg["operation"].items() if k not in {"baseline_confirmed","baseline_confirmation_error"}}
        updated=self.store.patch_configuration(METER,cfg["revision"],"operation",{"operation":{**fields,"frames_per_attempt":2,"retry_count":1},"confirm_baseline":False})
        self.assertEqual((updated["operation"]["frames_per_attempt"],updated["operation"]["retry_count"]),(2,1))
        fence,decision,done=self.decision()
        self.assertEqual(len(decision.candidates),2)
        self.assertEqual(decision.status,Status.ACCEPTED)
        self.assertTrue(self.commit(fence,decision,done))
        self.assertEqual(self.readings.last_accepted(METER).provenance,IDENTITY.serialized)
        self.assertEqual(self.readings.attempts(METER)[0].model_score_ppm,990_000)

    def test_clock_or_missing_evidence_cannot_create_provenance(self):
        for kwargs in ({"verified":False},{"miss":True}):
            fence,decision,done=self.decision(**kwargs)
            self.assertNotEqual(decision.status,Status.ACCEPTED)
            self.assertTrue(self.commit(fence,decision,done))
            self.assertIsNone(self.readings.last_accepted(METER))
        self.assertEqual(self.readings.history(METER),[])

    def test_stale_config_or_unsupported_layout_never_marks_event(self):
        fence,decision,done=self.decision();cfg=self.store.get_configuration(METER)
        self.store.patch_configuration(METER,cfg["revision"],"source",{"name":"Renamed synthetic"})
        self.assertFalse(self.commit(fence,decision,done))
        cfg=self.store.get_configuration(METER)
        self.store.patch_configuration(METER,cfg["revision"],"digits",{"digits":DIGITS[:-1]})
        self.assertFalse(operational_layout_supported(self.store.get_configuration(METER)))
        self.assertIsNone(self.readings.last_accepted(METER))

    def test_restart_replay_durable_burst_and_store_transaction_recheck(self):
        fence,decision,done=self.decision();images=self.burst(fence)
        self.assertTrue(self.commit(fence,decision,done,images=images))
        previous=self.readings.last_accepted(METER)
        self.assertEqual(previous.accepted_digests,tuple(i.digest for i in images))
        restarted=ReadingStore(Store(self.store.path),operational_identity=IDENTITY)
        next_fence,next_decision,next_done=self.decision(restarted,raw=previous.raw_ml)
        self.assertEqual(next_fence.accepted_digests,previous.accepted_digests)
        fresh=self.burst(next_fence)
        self.assertEqual(next_decision.status,Status.ACCEPTED)
        for digests in ((),("x"*64,)*len(fresh),tuple(i.digest for i in fresh)[:-1],
                        (fresh[0].digest,)*len(fresh),tuple(i.digest.upper() for i in fresh)):
            self.assertFalse(self.commit(next_fence,next_decision,next_done,readings=restarted,images=fresh,accepted_digests=digests))
        # Deliberately skip runtime precheck and replay one prior frame under
        # a new sequence; storage transaction itself must refuse.
        mixed=(images[0],*fresh[1:])
        self.assertFalse(self.commit(next_fence,next_decision,next_done,readings=restarted,images=mixed))
        self.assertEqual(restarted.last_accepted(METER),previous)
        self.assertEqual(restarted.history(METER),[previous])
        self.assertTrue(self.commit(next_fence,next_decision,next_done,readings=restarted,images=fresh))
        self.assertEqual(restarted.last_accepted(METER).accepted_digests,tuple(i.digest for i in fresh))

    def test_live_clock_sample_detects_unsampled_jump_before_send(self):
        self.enable_global();self.include();self.accepted()
        clock=SyntheticClock();sampler=clock.sampler()
        sampler()
        for _ in range(2):clock.advance(SECOND);sampler()
        self.assertTrue(sampler.ready)
        transport=MockTransport()
        runtime=MqttRuntime(self.settings,qualified=lambda config:sampler.ready,
                            operational_identity=IDENTITY,qualification_lease=sampler.qualification_lease,
                            qualification_sample=sampler)
        def reconcile(settings,reconciler,load,**kwargs):
            snapshot=load();transport.broker_key=snapshot.authorized_broker
            transport.gate=lambda:kwargs["send_gate"](snapshot)
            return reconciler.reconcile(transport,load)
        def jump():
            self.assertTrue(sampler.ready,"cached readiness has not yet noticed jump")
            clock.advance(SECOND,10*SECOND)
            transport.before_send=None
        transport.before_send=jump
        with patch("reader.mqtt_runtime.reconcile_local",side_effect=reconcile):
            self.assertEqual(runtime.tick().status,"superseded")
            self.assertFalse(sampler.ready)
            self.assertEqual(sampler.reason,"wall_clock_discontinuity")
            self.assertEqual(transport.messages,[])

    def test_clock_jump_during_writer_snapshot_is_detected_before_send(self):
        self.enable_global();self.include();self.accepted()
        clock=SyntheticClock();sampler=clock.sampler()
        sampler()
        for _ in range(2):clock.advance(SECOND);sampler()
        self.assertTrue(sampler.ready)
        transport=MockTransport()
        runtime=MqttRuntime(self.settings,qualified=lambda config:sampler.ready,
                            operational_identity=IDENTITY,qualification_lease=sampler.qualification_lease,
                            qualification_sample=sampler)
        def reconcile(settings,reconciler,load,**kwargs):
            snapshot=load();transport.broker_key=snapshot.authorized_broker
            transport.gate=lambda:kwargs["send_gate"](snapshot)
            return reconciler.reconcile(transport,load)
        def snapshot_and_jump(*args,**kwargs):
            result=publication_snapshot(*args,**kwargs)
            if kwargs.get("connection") is not None:
                self.assertTrue(sampler.ready)
                clock.advance(SECOND,10*SECOND)
            return result
        with patch("reader.mqtt_runtime.reconcile_local",side_effect=reconcile),patch("reader.mqtt_runtime.publication_snapshot",side_effect=snapshot_and_jump):
            self.assertEqual(runtime.tick().status,"superseded")
            self.assertFalse(sampler.ready)
            self.assertEqual(sampler.reason,"wall_clock_discontinuity")
            self.assertEqual(transport.messages,[])

    def test_mock_mqtt_publishes_only_fresh_current_exact_operational_events(self):
        transport=MockTransport();model_ready=True;clock_ready=True;clock_epoch=0;lock=RLock()
        def lease_factory():
            epoch=clock_epoch;permitted=clock_ready
            return GuardedLease(lambda:permitted and clock_ready and clock_epoch==epoch,lock)
        runtime=MqttRuntime(self.settings,qualified=lambda config:model_ready and clock_ready,
                            operational_identity=IDENTITY,qualification_lease=lease_factory,
                            qualification_sample=lambda:ClockSample(0,0,clock_ready))
        def reconcile(settings,reconciler,load,**kwargs):
            snapshot=load();transport.broker_key=snapshot.authorized_broker
            transport.gate=lambda:kwargs["send_gate"](snapshot)
            return reconciler.reconcile(transport,load)
        with patch("reader.mqtt_runtime.reconcile_local",side_effect=reconcile):
            first=self.accepted()
            self.assertEqual(runtime.tick().status,"disabled");self.assertEqual(transport.messages,[])
            self.enable_global();self.assertEqual(transport.messages,[])
            runtime.tick();self.assertEqual(transport.messages,[],"per-meter opt-in still off")
            self.include();runtime.tick();self.assertEqual(transport.messages,[],"must be fresh after inclusion revision")
            # A synthetically injected old acceptance with current exact layout
            # and acquisition identity cannot leak through the normal policy.
            legacy=ReadingStore(self.store)
            old=self.accepted(readings=legacy,operational=False)
            self.assertIsNone(old.provenance);runtime.tick();self.assertEqual(transport.messages,[])
            self.assertEqual(transport.connections,0)
            event=self.accepted()
            def revoke_between_load_and_send():
                nonlocal clock_ready,clock_epoch
                # Detect ABA readiness loss immediately before the send gate;
                # the durable valid event itself remains unchanged.
                with lock:clock_ready=False;clock_epoch+=1;clock_ready=True
                transport.before_send=None
            transport.before_send=revoke_between_load_and_send
            self.assertEqual(runtime.tick().status,"superseded")
            self.assertEqual(transport.messages,[],"revoked clock epoch cannot start a send")
            self.assertEqual(self.readings.last_accepted(METER),event)
            self.assertEqual(runtime.tick().status,"ready")
            installation=self.settings.private_snapshot().installation_id
            water=f"water_meter_reader/{installation}/{METER}/water"
            self.assertIn((water,f"{event.raw_ml//1_000_000}.{event.raw_ml%1_000_000:06d}"),transport.messages)
            prior=len(transport.messages)
            model_ready=False;runtime.tick();self.assertEqual(len(transport.messages),prior)
            model_ready=True
            # Durable history mirror and current identity are both required.
            with self.store.connect() as db:db.execute("UPDATE accepted_history SET provenance=NULL WHERE observation_id=?",(event.observation_id,))
            self.assertEqual(runtime.tick().status,"blocked");self.assertEqual(len(transport.messages),prior)
            with self.store.connect() as db:db.execute("UPDATE accepted_history SET provenance=? WHERE observation_id=?",(IDENTITY.serialized,event.observation_id))
            cfg=self.store.get_configuration(METER);self.store.patch_configuration(METER,cfg["revision"],"source",{"name":"New synthetic name"})
            self.assertEqual(runtime.tick().status,"blocked");self.assertEqual(len(transport.messages),prior)
            self.assertEqual(self.readings.last_accepted(METER),event)


class OperationalApplicationSelectionTests(unittest.TestCase):
    def test_verified_owned_model_selects_normal_policy_but_injection_and_wrong_identity_do_not(self):
        class SyntheticLoadedModel:
            available=True
            model_id=IDENTITY.model_id
            verified_spec=V2_OPERATIONAL_SPEC
            def close(self):pass
        with TemporaryDirectory() as tmp:
            base=Path(tmp)
            with patch("reader.app.configured_window_model",return_value=SyntheticLoadedModel()),patch("reader.window_operational.operational_model_supported",return_value=True),patch("reader.scheduler_runtime.WindowOperationalVision",return_value=object()):
                with TestClient(create_app(base/"normal.sqlite3"),base_url="http://localhost") as c:
                    status=c.get("/api/v1/recognition-engine").json()
                    self.assertTrue(status["phase"]["diagnostic_only"])
                    self.assertEqual(status["operational"],{"available":True,"model_id":IDENTITY.model_id,"policy_id":IDENTITY.policy_id,
                                     "clock_policy":IDENTITY.clock_policy,"clock_ready":False,"scope":"eight_confirmed_rollers"})
                    self.assertFalse(c.get("/api/v1/home-assistant").json()["enabled"])
            injected=SyntheticLoadedModel()
            with TestClient(create_app(base/"injected.sqlite3",window_model=injected),base_url="http://localhost") as c:
                self.assertNotIn("operational",c.get("/api/v1/recognition-engine").json())
            unknown=SyntheticLoadedModel();unknown.verified_spec=replace(V2_OPERATIONAL_SPEC,manifest_sha256="0"*64)
            with patch("reader.app.configured_window_model",return_value=unknown):
                with TestClient(create_app(base/"unknown.sqlite3"),base_url="http://localhost") as c:
                    self.assertNotIn("operational",c.get("/api/v1/recognition-engine").json())
