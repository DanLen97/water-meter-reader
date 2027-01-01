"""Synthetic pilot decision and persistence. No real camera, data or model."""
import json
import time
import unittest
from dataclasses import replace
from io import BytesIO
from types import SimpleNamespace
from threading import RLock
from unittest.mock import patch
from PIL import Image

from reader.consensus import Attempt,Frame,Reason,RegionEvidence,Status,evaluate_burst
from reader.digit_evidence import PendingDigitEvidence
from reader.fallback_pilot import CaptureBinding,enabled,inspect_burst,pair,document
from reader.operational_identity import V2_OPERATIONAL_POLICY as V2
from reader.reading_store import DiagnosticPair,ReadingStore,Retention
from reader.scheduler import GuardedLease
from reader.scheduler_runtime import ClockSample,_Evaluated
from reader.v3_shadow import TARGET_6_7_PROFILE
from reader.v3_shadow_r3 import R3Spec,geometry_fingerprint
from reader.window_model import WindowDiagnosticObservation
from reader.window_operational import operational_regions
from reader.wheel_phase import WheelPhaseEvidence
from reader.mqtt_runtime import publication_snapshot
import test_operational_provenance as fixture
from test_reading_store import POLICY

SESSION="00000000-0000-4000-8000-000000000001:0"

class PilotTests(unittest.TestCase):
    def setUp(self):
        f=fixture.OperationalStoreTests('runTest');f.setUp();self.addCleanup(f.doCleanups);self.f=f
        cfg=f.store.get_configuration(fixture.METER)
        op={k:v for k,v in cfg["operation"].items() if k not in {"baseline_confirmed","baseline_confirmation_error"}}
        f.store.patch_configuration(fixture.METER,cfg["revision"],"operation",{"operation":{**op,"frames_per_attempt":2,"retry_count":0,"ha_included":True},"confirm_baseline":False})
        f.enable_global()
        self.config=f.store.get_configuration(fixture.METER)
        fence,decision,done=f.decision(clock_session=SESSION)
        self.assertEqual(decision.status,Status.ACCEPTED)
        self.assertTrue(f.commit(fence,decision,done,clock_session=SESSION,clock_monotonic_ms=decision.accepted.observed_at_ms))
        self.anchor=f.readings.last_accepted(fixture.METER)
        self.policy=replace(POLICY,frame_count=2,adapter_policy_id=V2.policy_id)
        self.spec=R3Spec('a'*64,self.config['reference']['digest'],geometry_fingerprint(self.config),'b'*64,'c'*64)
        self.lease=GuardedLease(lambda:True,RLock())

    def build(self,*,delay=2000,raw=None,weak=.73,wrong_first=True,quality=990000,r3_seven=600000,r3_eight=600000,
              duplicate=False,clock_session=SESSION,alignment=True):
        f=self.f
        fence=f.readings.prepare(fixture.METER,self.config["revision"],2,clock_session=clock_session)
        raw=self.anchor.raw_ml+1000 if raw is None else raw
        start=max(fence.snapshot.confirmed.observed_at_ms,fence.snapshot.watermark.observed_at_ms)+delay
        images=f.burst(fence)
        if duplicate:images=(images[0],images[0])
        pending=[];native=[];observations=[];shadow=[]
        for i,image in enumerate(images):
            sequence=fence.first_sequence+i;utc=start+1000*i
            sample=ClockSample(utc,utc/1000,True)
            observations.append(CaptureBinding(sequence,image.digest,sample))
            raw_digits=[raw//r.weight_ml%10 for r in fence.layout.regions]
            actual=[]
            for j,(r,d) in enumerate(zip(self.config["digits"],raw_digits)):
                candidate=(d+1)%10 if j==5 and i==0 and wrong_first else d
                score=weak if j==5 else .99
                actual.append(WindowDiagnosticObservation(r["id"],r["exponent"],WheelPhaseEvidence("uncertain","synthetic"),
                    candidate,score,.99,j*10+5,8,score,"visible_digit"))
            actual=tuple(actual)
            regions=operational_regions(actual,self.config,fence.layout) or tuple(RegionEvidence(r.id,None,None,"unknown") for r in fence.layout.regions)
            native.append(Frame(fixture.METER,fence.snapshot.calibration_revision,fence.snapshot.acquisition_revision,
                fence.capture_id(sequence),sequence,utc,regions,None,False,registration_gate=alignment))
            pending.append(PendingDigitEvidence(image.digest,sequence,True,"aligned",Image.open(BytesIO(image.data)).convert("RGB"),actual,False))
            wheels=[]
            for j,(r,d) in enumerate(zip(self.config["digits"],raw_digits)):
                score=r3_seven if j==6 else r3_eight if j==7 else 950000
                threshold=700000 if j in (5,6) else 850000
                reason="below_threshold" if score<threshold else "quality_rejected" if quality<970000 else "visible_digit"
                wheels.append(dict(exponent=r["exponent"],candidate=d if reason=="visible_digit" else None,
                    raw_class=d,score_ppm=score,reason=reason,quality_known_ppm=quality))
            shadow.append(dict(sequence=sequence,capture_digest=image.digest,wheels=wheels,
                reason="complete" if all(w["candidate"] is not None for w in wheels) else "incomplete"))
        completed=ClockSample(start+1500,(start+1500)/1000,True)
        started=ClockSample(start-100,(start-100)/1000,True)
        decision=evaluate_burst(fence.snapshot,fence.layout,Attempt(tuple(native),started.utc_ms,completed.utc_ms,True),self.policy)
        diag=DiagnosticPair(images[-1],fixture.JPEG)
        evaluation=_Evaluated(decision,completed,diag,digit_pending=tuple(pending),learning_clock_qualified=True,
            learning_policy=self.policy,pilot_frames=tuple(native),pilot_lease=self.lease)
        prepared=SimpleNamespace(fence=fence,started=started)
        return prepared,evaluation,tuple(observations),shadow,images

    def inspect(self,data):
        p,e,obs,shadow,_=data
        return inspect_burst(p,e,obs,shadow,self.spec,self.config,deadline=time.monotonic()+2)

    def commit(self,data,previous=None):
        p,e,obs,shadow,images=data;f=self.f;fence=p.fence
        self.assertTrue(f.commit(fence,e.decision,e.completed.utc_ms,provenance=None,images=images))
        self.assertTrue(f.readings.append_v3_shadow(fence,e.diagnostic,shadow,completed_at_ms=e.completed.utc_ms,
             deadline=time.monotonic()+2,allowed=lambda:True,threshold_ppm=850000,r3_spec=self.spec,profile=TARGET_6_7_PROFILE))
        before=publication_snapshot(f.settings,qualified=lambda _:True,operational_identity=V2)[1]
        reason,burst=self.inspect(data)
        seed=f.readings.append_fallback_pilot(fence,burst,previous,reason,decision=e.decision,completed_at_ms=e.completed.utc_ms,
             deadline=time.monotonic()+2,allowed=lambda:True,lease=self.lease)
        self.assertEqual(publication_snapshot(f.settings,qualified=lambda _:True,operational_identity=V2)[1],before)
        return seed,f.readings.v3_shadow(fixture.METER,fence.observation_id).get("fallback_pilot")

    def test_local_provisional_then_qualified_no_accepted_or_mqtt_change(self):
        before=publication_snapshot(self.f.settings,qualified=lambda _:True,operational_identity=V2)[1]
        a=self.build();self.assertEqual(a[1].decision.reason,Reason.REGION_UNRESOLVED)
        seed,first=self.commit(a);self.assertIsNotNone(seed);self.assertEqual(first["status"],"provisional")
        b=self.build(delay=180000)
        seed,last=self.commit(b,seed);self.assertIsNone(seed)
        self.assertEqual(last["status"],"qualified");self.assertTrue(last["local_only"])
        self.assertEqual(len(last["captures"]),4)
        self.assertEqual(len({x["digest"] for x in last["captures"]}),4)
        self.assertEqual(self.f.readings.last_accepted(fixture.METER),self.anchor)
        history=self.f.readings.history_snapshot(fixture.METER,20)
        self.assertEqual(len(history["readings"]),1)
        self.assertEqual(history["attempts"][0]["status"],"rejected")
        self.assertTrue(history["attempts"][0]["has_fallback_pilot"])
        after=publication_snapshot(self.f.settings,qualified=lambda _:True,operational_identity=V2)[1]
        self.assertEqual(before.meters[0].latest_accepted,after.meters[0].latest_accepted)
        self.assertEqual(after.meters[0].status,"rejected")
        ReadingStore(self.f.store,Retention(diagnostic_count=0)).apply_retention()
        with self.f.store.connect() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM reading_fallback_pilot").fetchone()[0],0)

    def test_real_native_capture_and_complementary_optical_vetoes(self):
        data=self.build()
        reason,burst=self.inspect(data);self.assertEqual(reason,"eligible")
        p,e,obs,shadow,images=data
        cases=[]
        for index,change,reason in (
            (6,{"score_ppm":500000},"r3_score"),(0,{"quality_known_ppm":960000,"candidate":None,"reason":"quality_rejected"},"r3_quality_or_class"),
            (0,{"raw_class":10,"candidate":None,"reason":"unknown_class"},"r3_quality_or_class"),
            (1,{"raw_class":None,"candidate":None,"reason":"tied_class"},"r3_quality_or_class"),
            (1,{"raw_class":3,"candidate":3},"model_conflict")):
            altered=json.loads(json.dumps(shadow))
            altered[0]["wheels"][index].update(change)
            cases.append(((p,e,obs,altered,images),reason))
        bad=json.loads(json.dumps(shadow))
        for frame in bad:frame["wheels"][7]["score_ppm"]=500000
        cases.append(((p,e,obs,bad,images),"wheel8_no_support"))
        cases.append(((p,replace(e,learning_clock_qualified=False),obs,shadow,images),"clock_or_identity"))
        cases.append(((p,replace(e,pilot_frames=e.pilot_frames[:1]),obs,shadow,images),"incomplete_or_unsupported"))
        cases.append(((p,replace(e,pilot_frames=(replace(e.pilot_frames[0],registration_gate=False),e.pilot_frames[1])),obs,shadow,images),"capture_or_alignment"))
        cases.append(((p,e,(replace(obs[0],digest='f'*64),obs[1]),shadow,images),"capture_or_alignment"))
        for candidate,reason in cases:
            with self.subTest(reason=reason):self.assertEqual(self.inspect(candidate),(reason,None))

    def test_independent_r3_summary_with_missing_v2_centre_no_reading_or_publication(self):
        from reader.v3_shadow_r3 import burst_diagnostic
        from fastapi.testclient import TestClient
        from reader.app import create_app
        data=self.build(r3_seven=800000,r3_eight=900000)
        p,e,obs,shadow,images=data
        pending=tuple(replace(item,observed=tuple(replace(d,center_count=7) for d in item.observed))
                      for item in e.digit_pending)
        e=replace(e,digit_pending=pending);p.config=self.config
        self.assertEqual(self.inspect((p,e,obs,shadow,images)),('v2_missing_regions',None))
        self.assertEqual(e.decision.status,Status.REJECTED)
        before=publication_snapshot(self.f.settings,qualified=lambda _:True,operational_identity=V2)[1]
        self.assertTrue(self.f.commit(p.fence,e.decision,e.completed.utc_ms,provenance=None,images=images))
        # R3 actually runs on aligned calibrated crops despite the V2 centre
        # rejection. Only model inference is substituted, not storage/API.
        from reader.scheduler_runtime import AcquisitionRuntime
        runtime=AcquisitionRuntime(self.f.store,self.f.readings,capture=None,recognize=None,
            v3_shadow_digest=self.spec.manifest_sha256,v3_shadow_threshold_env='850000',
            v3_shadow_model_env='r3',v3_shadow_profile_env=TARGET_6_7_PROFILE,r3_fallback_pilot_env='1')
        runtime._v3_shadow_r3_spec=self.spec
        self.addCleanup(runtime.stop_v3_shadow)
        class Worker:
            calls=0
            def infer(worker,pixels,deadline):
                self.assertEqual(len(pixels),8*96*48*3)
                i=worker.calls;worker.calls+=1
                return [{k:v for k,v in w.items() if k!='exponent'} for w in shadow[i]['wheels']]
            def close(worker):pass
        worker=Worker();runtime._v3_shadow_worker=worker
        runtime._schedule_v3_shadow(p,e.diagnostic,pending,e.completed.utc_ms,pilot=(e,obs))
        self.assertTrue(runtime._v3_shadow_idle.wait(5))
        self.assertEqual(worker.calls,2)
        evidence=self.f.readings.v3_shadow(fixture.METER,p.fence.observation_id)
        self.assertEqual(evidence['fallback_pilot']['reason'],'v2_missing_regions')
        self.assertNotIn('r3_burst_diagnostic',evidence)
        diag=burst_diagnostic(evidence)
        self.assertEqual(diag['status'],'profile_agreement')
        self.assertEqual(diag['frame_count'],2);self.assertTrue(diag['local_only'])
        self.assertEqual(diag['below_score_wheels'],[]);self.assertEqual(diag['below_quality_wheels'],[])
        self.assertEqual(diag['min_score_ppm'],800000)
        with TestClient(create_app(self.f.store.path,start_scheduler=False),base_url='http://localhost') as client:
            response=client.get(f'/api/v1/meters/{fixture.METER}/attempts/{p.fence.observation_id}/v3-shadow')
            self.assertEqual(response.status_code,200);self.assertEqual(response.json(),{**evidence,'r3_burst_diagnostic':diag})
        self.assertEqual(self.f.readings.last_accepted(fixture.METER),self.anchor)
        self.assertEqual(before.meters[0].latest_accepted,publication_snapshot(self.f.settings,qualified=lambda _:True,operational_identity=V2)[1].meters[0].latest_accepted)
        with self.f.store.connect() as db:
            persisted=json.loads(db.execute('SELECT metadata FROM reading_v3_shadow WHERE observation_id=?',
                                            (p.fence.observation_id,)).fetchone()[0])
        self.assertNotIn('r3_burst_diagnostic',persisted)
        self.assertEqual(burst_diagnostic(persisted),diag)

    def test_pair_requires_new_captures_identity_and_timing(self):
        a=self.build();first=self.commit(a)[0]
        b=self.build(delay=180000);reason,second=self.inspect(b);self.assertEqual(reason,"eligible")
        self.assertEqual(pair(second,first)[:2],("qualified","two_bursts"))
        self.assertEqual(pair(second,None)[:2],("provisional","first_burst"))
        self.assertEqual(pair(replace(second,identity='new'),first)[:2],("provisional","context_changed"))
        self.assertEqual(pair(replace(second,prior_watermark=(0,-1)),first)[:2],("provisional","context_changed"))
        self.assertEqual(pair(replace(second,raw_ml=second.raw_ml+1000),first)[:2],("rejected","intervening_disagreement"))
        duplicate=replace(second,captures=(dict(second.captures[0],digest=first.captures[0]["digest"]),second.captures[1]))
        self.assertEqual(pair(duplicate,first)[:2],("rejected","capture_replay"))
        for elapsed,expected in [(119999,"interval_too_short"),(120000,"two_bursts"),(300000,"two_bursts"),(300001,"interval_too_long")]:
            delta=elapsed-(second.captures[0]["utc_ms"]-first.captures[-1]["utc_ms"])
            adjusted=replace(second,captures=tuple(dict(c,utc_ms=c["utc_ms"]+delta,monotonic_ms=c["monotonic_ms"]+delta) for c in second.captures))
            self.assertEqual(pair(adjusted,first)[:2],("qualified" if expected=='two_bursts' else "provisional",expected))
        reversed_clock=replace(second,captures=(dict(second.captures[0],monotonic_ms=first.captures[-1]["monotonic_ms"]),second.captures[1]))
        self.assertEqual(pair(reversed_clock,first)[:2],("rejected","clock_discontinuity"))

    def test_intervening_attempt_and_restart_cannot_qualify(self):
        a=self.build();first=self.commit(a)[0]
        intervening=self.build(delay=1000)
        p,e,_,_,images=intervening
        self.assertTrue(self.f.commit(p.fence,e.decision,e.completed.utc_ms,provenance=None,images=images))
        b=self.build(delay=180000)
        seed,doc=self.commit(b,first)
        self.assertIsNotNone(seed);self.assertEqual(doc["status"],"provisional")
        c=self.build(delay=180000)
        seed,doc=self.commit(c,None)
        self.assertIsNotNone(seed);self.assertEqual(doc["status"],"provisional")

    def test_physical_gates_precedence_and_no_anchor_renewal(self):
        for raw,delay,expected in (
            (self.anchor.raw_ml-1000,2000,"backward_or_overflow"),
            ((self.anchor.raw_ml//100000+1)*100000,2000,"prefix_changed"),
            (self.anchor.raw_ml+1000,self.policy.long_gap_ms,"long_gap")):
            with self.subTest(expected=expected):
                self.assertEqual(self.inspect(self.build(raw=raw,delay=delay)),(expected,None))
        data=self.build()
        p,e,obs,shadow,images=data
        strict=replace(e,learning_policy=replace(self.policy,max_ml_per_hour=1))
        self.assertEqual(self.inspect((p,strict,obs,shadow,images)),("flow_limit",None))
        self.assertEqual(self.inspect((p,replace(e,decision=replace(e.decision,status=Status.ACCEPTED)),obs,shadow,images)),("v2_precedence",None))
        self.assertEqual(self.inspect(self.build(clock_session="00000000-0000-4000-8000-000000000002:0")),("independent_anchor_required",None))

    def test_persistent_shared_model_error_can_qualify_diagnostic_only(self):
        # The synthetic truth is unchanged; both models instead confidently
        # report the same admissible but wrong +2 L. Temporal agreement is
        # not truth and the independent accepted/MQTT value must stay put.
        truth=self.anchor.raw_ml;wrong=truth+2000
        seed,first=self.commit(self.build(raw=wrong))
        self.assertEqual(first["status"],"provisional")
        _,second=self.commit(self.build(raw=wrong,delay=180000),seed)
        self.assertEqual(second["status"],"qualified")
        self.assertNotEqual(int(second["raw_ml"]),truth)
        self.assertEqual(self.f.readings.last_accepted(fixture.METER).raw_ml,truth)
        # Corrupt pilot-only persistence cannot conceal ordinary V3 evidence.
        with self.f.store.connect() as db:
            db.execute("UPDATE reading_fallback_pilot SET metadata='broken' WHERE observation_id=?",(second["observation_ids"][-1],))
        shadow=self.f.readings.v3_shadow(fixture.METER,second["observation_ids"][-1])
        self.assertNotIn("fallback_pilot",shadow);self.assertEqual(len(shadow["frames"]),2)

    def test_late_shadow_never_can_seed_after_new_reservation(self):
        data=self.build();p,e,_,shadow,images=data;f=self.f
        self.assertTrue(f.commit(p.fence,e.decision,e.completed.utc_ms,provenance=None,images=images))
        self.assertTrue(f.readings.append_v3_shadow(p.fence,e.diagnostic,shadow,completed_at_ms=e.completed.utc_ms,
             deadline=time.monotonic()+2,allowed=lambda:True,threshold_ppm=850000,r3_spec=self.spec,profile=TARGET_6_7_PROFILE))
        reason,burst=self.inspect(data);self.assertEqual(reason,"eligible")
        f.readings.prepare(fixture.METER,self.config["revision"],2,clock_session=SESSION)
        self.assertIsNone(f.readings.append_fallback_pilot(p.fence,burst,None,reason,decision=e.decision,completed_at_ms=e.completed.utc_ms,
             deadline=time.monotonic()+2,allowed=lambda:True,lease=self.lease))
        self.assertNotIn("fallback_pilot",f.readings.v3_shadow(fixture.METER,p.fence.observation_id))

    def test_cross_session_prior_requires_exact_persisted_provenance_and_current_clock(self):
        new_session="00000000-0000-4000-8000-000000000002:0"
        data=self.build(clock_session=new_session);p,e,obs,shadow,images=data;f=self.f
        self.assertIsNone(p.fence.context_anchor)
        self.assertTrue(f.commit(p.fence,e.decision,e.completed.utc_ms,provenance=None,images=images))
        self.assertTrue(f.readings.append_v3_shadow(p.fence,e.diagnostic,shadow,completed_at_ms=e.completed.utc_ms,
             deadline=time.monotonic()+2,allowed=lambda:True,threshold_ppm=850000,r3_spec=self.spec,profile=TARGET_6_7_PROFILE))
        def lookup():
            return f.readings.cross_session_pilot_prior(p.fence,deadline=time.monotonic()+2,allowed=lambda:True)
        cross=lookup();self.assertEqual(cross[1],SESSION);self.assertIsNone(cross[0].monotonic_ms)
        def inspect(ev=e,prior=cross):
            return inspect_burst(p,ev,obs,shadow,self.spec,self.config,deadline=time.monotonic()+2,cross_session_anchor=prior)
        reason,burst=inspect();self.assertEqual(reason,"eligible")
        self.assertFalse(burst.provenance["anchor_clock_qualified"])
        self.assertIsNone(burst.provenance["anchor"]["monotonic_ms"])
        self.assertEqual(inspect(replace(e,learning_clock_qualified=False)),("clock_or_identity",None))
        self.assertEqual(inspect(replace(e,pilot_lease=GuardedLease(lambda:False,RLock()))),("clock_or_identity",None))
        self.assertEqual(inspect(prior=(replace(cross[0],monotonic_ms=1000),SESSION)),("independent_anchor_required",None))
        # Persisted prior disappearance after live inspection must fail closed
        # at the writer; no old unqualified session may be silently renewed.
        with f.store.connect() as db:
            db.execute("DELETE FROM reading_context_clock WHERE observation_id=?",(self.anchor.observation_id,))
        self.assertIsNone(lookup())
        self.assertIsNone(f.readings.append_fallback_pilot(p.fence,burst,None,reason,decision=e.decision,completed_at_ms=e.completed.utc_ms,
             deadline=time.monotonic()+2,allowed=lambda:True,lease=self.lease))
        self.assertNotIn("fallback_pilot",f.readings.v3_shadow(fixture.METER,p.fence.observation_id))
        self.assertEqual(f.readings.last_accepted(fixture.METER),self.anchor)


    def test_default_off_and_cap(self):
        self.assertFalse(enabled(None,"r3",850000,TARGET_6_7_PROFILE))
        self.assertFalse(enabled("true","r3",850000,TARGET_6_7_PROFILE))
        self.assertFalse(enabled("1","r3",900000,TARGET_6_7_PROFILE))
        self.assertFalse(enabled("1","legacy",850000,TARGET_6_7_PROFILE))
        self.assertTrue(enabled("1","r3",850000,TARGET_6_7_PROFILE))
        from reader.scheduler_runtime import AcquisitionRuntime
        r=AcquisitionRuntime(self.f.store,self.f.readings,capture=None,recognize=None,v3_shadow_digest='a'*64,
            v3_shadow_threshold_env='850000',v3_shadow_model_env='r3',v3_shadow_profile_env=TARGET_6_7_PROFILE)
        self.assertFalse(r._pilot_enabled)
        data=self.build()
        with patch("reader.fallback_pilot.MAX_TOTAL_BYTES",1):
            seed,doc=self.commit(data)
        self.assertIsNone(seed);self.assertIsNone(doc)
        self.assertEqual(self.f.readings.last_accepted(fixture.METER),self.anchor)


class NativePilotRuntimeTests(unittest.IsolatedAsyncioTestCase):
    async def test_native_scheduler_uses_same_two_capture_bursts_without_publishing(self):
        await self.exercise(restart=False)

    async def test_native_restart_with_only_earlier_independent_v2_anchor_remains_optical_only(self):
        await self.exercise(restart=True)

    async def exercise(self,*,restart):
        import asyncio
        import tempfile
        from pathlib import Path
        from reader.store import Store
        from reader.scheduler_runtime import AcquisitionRuntime,WindowOperationalVision
        from reader.host_clock import HostClockSampler
        from reader.model_package import WindowModelSpec
        from reader.window_model import WindowDiagnosticModel
        from test_v2_operational_runtime import EightDigitSession,DIGITS,synthetic
        from test_v2_optical_gate import METER,SOURCE,OP
        from test_window_model import manifest
        from test_scheduler_runtime import VirtualUtcClock
        from reader.mqtt_settings import MqttSettingsStore
        from fastapi.testclient import TestClient
        from reader.app import create_app

        with tempfile.TemporaryDirectory() as tmp:
            store=Store(Path(tmp)/'synthetic.sqlite3');store.initialize()
            store.create_source(SOURCE,'Synthetic','http://192.168.10.2/image',None,None)
            images=[synthetic(i) for i in range(7)]
            cfg=store.create_setup(METER,'Synthetic',SOURCE,0,images[0],
                 {'quarter_turns':0,'fine_millidegrees':0},DIGITS,[],
                 {**OP,'frames_per_attempt':2,'retry_count':0,'interval_seconds':180,'ha_included':True})
            readings=ReadingStore(store,operational_identity=V2);readings.initialize()
            settings=MqttSettingsStore(store.path);settings.initialize()
            settings.patch(settings.public()['revision'],{"url":"mqtt://192.168.10.2","enabled":True})
            clock=VirtualUtcClock()
            def new_sampler():
                value=HostClockSampler(assume_synchronized=True,
                    wall_ns=lambda:(clock.utc0+round((clock.monotonic-100)*1000))*1_000_000,
                    monotonic_ns=lambda:round(clock.monotonic*1_000_000_000))
                value();clock.advance(1);value();clock.advance(1);self.assertTrue(value().verified)
                return value
            sampler=new_sampler();anchor_session=sampler.continuity_token()
            artifact=b'synthetic-test-no-real-weights'
            spec=WindowModelSpec.from_manifest(json.dumps(manifest(artifact)).encode())
            # The first full burst establishes an independent V2 anchor.
            # Both later bursts have one weak agreement and one weak conflict
            # on wheel 6, so native V2 context cannot accept either burst.
            session=EightDigitSession(roller_faults=((4,5,"weak"),(5,5,"conflict"),(6,5,"weak"),(7,5,"conflict")))
            model=WindowDiagnosticModel(spec,artifact,session_factory=lambda _:session)
            r3_spec=R3Spec('a'*64,cfg['reference']['digest'],geometry_fingerprint(cfg),'b'*64,'c'*64)
            class FakeR3:
                def infer(self,pixels,deadline):
                    self.assert_pixels=len(pixels)
                    return [dict(candidate=0 if i<7 else None,raw_class=0 if i<7 else 1,
                        score_ppm=950000 if i<7 else 600000,quality_known_ppm=990000,
                        reason='visible_digit' if i<7 else 'below_threshold') for i in range(8)]
                def close(self):pass
            worker=FakeR3();calls=[]
            async def capture(source):
                calls.append(source['id']);return images[len(calls)]
            with patch('reader.scheduler_runtime.operational_model_supported',side_effect=lambda m:m is model and m.available),                  patch('reader.v3_shadow_r3.load_spec',return_value=r3_spec),                  patch('reader.v3_shadow_r3.load_artifacts',return_value=(b'digit',b'quality')),                  patch('reader.v3_shadow_r3.R3Worker',return_value=worker):
                def new_runtime():
                    return AcquisitionRuntime(store,readings,capture=capture,recognize=WindowOperationalVision(model),
                        clock=clock,sample=sampler,grid_wall_ns=None,v3_shadow_digest=r3_spec.manifest_sha256,
                        v3_shadow_threshold_env='850000',v3_shadow_model_env='r3',v3_shadow_profile_env=TARGET_6_7_PROFILE,r3_fallback_pilot_env='1')
                runtime=new_runtime()
                try:
                    await runtime.refresh()
                    for i in range(3):
                        if i:clock.advance(181)
                        if restart and i==1:
                            clock.advance(3600)
                            runtime.stop_v3_shadow();runtime.stop_digit_evidence();runtime.stop_learning()
                            await runtime.scheduler.close();model.close()
                            # Reopen the durable DB with a fresh runtime, model and
                            # actual HostClockSampler UUID. No new V2 success.
                            store=Store(store.path);store.initialize()
                            readings=ReadingStore(store,operational_identity=V2);readings.initialize()
                            sampler=new_sampler();self.assertNotEqual(anchor_session,sampler.continuity_token())
                            session=EightDigitSession(roller_faults=((2,5,'weak'),(3,5,'conflict'),(4,5,'weak'),(5,5,'conflict')))
                            model=WindowDiagnosticModel(spec,artifact,session_factory=lambda _:session)
                            runtime=new_runtime();await runtime.refresh()
                        self.assertEqual(runtime.scheduler.dispatch_due(),1)
                        await runtime.scheduler.wait_idle()
                        self.assertTrue(await asyncio.to_thread(runtime._v3_shadow_idle.wait,5))
                        self.assertTrue(await asyncio.to_thread(runtime._digit_detail_idle.wait,5))
                        self.assertTrue(await asyncio.to_thread(runtime._learning_idle.wait,5))
                        self.assertEqual(len(calls),(i+1)*2)
                        history=readings.history_snapshot(METER,10)
                        attempt=history['attempts'][0]
                        shadow=readings.v3_shadow(METER,attempt['observation_id'])
                        self.assertIsNotNone(shadow)
                        if i==0:
                            self.assertEqual(attempt['status'],'accepted')
                            self.assertNotIn('fallback_pilot',shadow)
                            anchor=readings.last_accepted(METER)
                            mqtt_anchor=publication_snapshot(settings,qualified=lambda _:True,operational_identity=V2)[1].meters[0].latest_accepted
                        else:
                            self.assertEqual(attempt['reason'],'unresolved_region')
                            pilot=shadow.get('fallback_pilot',{})
                            self.assertEqual(pilot.get('status'),'provisional' if i==1 else 'optical_only' if restart else 'qualified',pilot)
                            self.assertEqual(pilot['provenance']['anchor_clock_qualified'],not restart)
                            self.assertEqual(pilot['provenance']['anchor_clock_session'],anchor_session)
                            if restart:
                                self.assertIsNone(pilot['provenance']['anchor']['monotonic_ms'])
                                self.assertNotEqual(pilot['provenance']['clock_session'],anchor_session)
                                self.assertNotEqual(pilot['status'],'qualified')
                            self.assertEqual(readings.last_accepted(METER),anchor)
                            self.assertEqual(publication_snapshot(settings,qualified=lambda _:True,operational_identity=V2)[1].meters[0].latest_accepted,mqtt_anchor)
                            self.assertEqual(len(history['readings']),1)
                    self.assertEqual(worker.assert_pixels,8*96*48*3)
                finally:
                    runtime.stop_v3_shadow();runtime.stop_digit_evidence();runtime.stop_learning()
                    await runtime.scheduler.close();model.close()
            with TestClient(create_app(store.path,start_scheduler=False),base_url="http://localhost") as client:
                response=client.get('/api/v1/meters/'+METER+'/attempts/'+attempt['observation_id']+'/v3-shadow')
                self.assertEqual(response.status_code,200)
                self.assertEqual(response.json()['fallback_pilot']['status'],'optical_only' if restart else 'qualified')
                foreign=client.get('/api/v1/meters/11111111-1111-4111-8111-111111111111/attempts/'+attempt['observation_id']+'/v3-shadow')
                self.assertEqual(foreign.status_code,404)
