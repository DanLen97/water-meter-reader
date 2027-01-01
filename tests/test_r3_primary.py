"""Synthetic primary R3 proof, durable transaction and MQTT revalidation."""
import copy
import hashlib
import io
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from PIL import Image,ImageDraw
from reader.consensus import Status,Reason
from reader.images import verify_jpeg
from reader.mqtt_runtime import publication_snapshot
from reader.mqtt_settings import MqttSettingsStore
from reader.operational_identity import (approved_r3_identity,R3_PRIMARY_DIGIT_SHA,R3_PRIMARY_QUALITY_SHA,
      V2_OPERATIONAL_POLICY,R3_PRIMARY_POLICY_ID,R3_SINGLE_POLICY_ID)
from reader.reading_store import DiagnosticPair,ReadingStore,r3_event_valid,_context
from reader.r3_primary import make_burst,direct_decision,pair_decision,policy_for,canonical,digests_of
from reader.scheduler_runtime import ClockSample
from reader.store import Store
from reader.v3_shadow_r3 import R3Spec,geometry_fingerprint
from test_operational_provenance import JPEG,DIGITS,METER,SOURCE
from test_calibration_api import OPERATION,BASE_ORIENTATION

SESSION="12345678-1000-4000-8000-000000000001:0"

def image(seq):
    im=Image.new("RGB",(384,96),"white");ImageDraw.Draw(im).rectangle((20,20,30,30),fill=(seq*53%255,seq*83%255,seq*113%255))
    out=io.BytesIO();im.save(out,"JPEG",quality=95);return verify_jpeg(out.getvalue())

class R3PrimaryTests(unittest.TestCase):
    def setUp(self):
        tmp=TemporaryDirectory();self.addCleanup(tmp.cleanup)
        self.store=Store(Path(tmp.name)/"db.sqlite3");self.store.initialize()
        self.store.create_source(SOURCE,"Synthetic","http://192.168.10.2/image",None,None)
        self.cfg=self.store.create_setup(METER,"Synthetic",SOURCE,0,JPEG,BASE_ORIENTATION,DIGITS,[],
             {**OPERATION,"baseline_m3":"1.234","max_rate_m3_per_hour":"360","enabled":True,
              "frames_per_attempt":2,"ha_included":True,"rollover_capacity_m3":None})
        with self.store.connect() as db:
            db.execute("UPDATE manual_baseline_events SET recorded_at=? WHERE meter_id=?",
                       ("2025-01-01T00:00:00+00:00",METER))
        self.cfg=self.store.get_configuration(METER)
        self.spec=R3Spec("a"*64,JPEG.digest,geometry_fingerprint(self.cfg),R3_PRIMARY_DIGIT_SHA,R3_PRIMARY_QUALITY_SHA)
        self.identity=approved_r3_identity(self.spec)
        self.readings=ReadingStore(self.store,operational_identity=self.identity,r3_spec=self.spec)
        self.settings=MqttSettingsStore(self.store.path);self.settings.initialize()
        self.settings.patch(self.settings.public()["revision"],{"url":"mqtt://192.168.10.2","enabled":True})

    def prepared(self,offset,raw="00001235",alter=None):
        f=self.readings.prepare(METER,self.cfg["revision"],2,clock_session=SESSION)
        base=f.snapshot.confirmed.observed_at_ms+offset
        obs=[];evidence=[]
        for i in range(2):
            seq=f.first_sequence+i; t=base+1500*i
            pic=image(seq);sample=ClockSample(t,(offset+1500*i)/1000,True)
            obs.append(SimpleNamespace(sequence=seq,sample=sample,image=pic))
            evidence.append({"sequence":seq,"capture_digest":pic.digest,"reason":"complete",
               "wheels":[{"exponent":4-j,"candidate":int(n),"raw_class":int(n),"score_ppm":700000 if j in (5,6) else 850000,
                           "quality_known_ppm":970000,"reason":"visible_digit"} for j,n in enumerate(raw)]})
        if alter:alter(evidence)
        start=ClockSample(base-1000,(offset-1000)/1000,True);end=ClockSample(base+2000,(offset+2000)/1000,True)
        b=make_burst(f,self.identity,self.spec.geometry_fingerprint,start,end,obs,evidence)
        return f,b,end,DiagnosticPair(obs[-1].image,obs[-1].image)

    def commit(self,f,b,end,diag,prev=None,proof=True,force=None):
        decision,used=pair_decision(b,prev,f.layout,policy_for(f.layout,360000000,2),self.identity)
        self.assertIsNotNone(decision)
        if force is not None:decision=force
        kw={}
        if decision.status==Status.ACCEPTED:
            kw={"accepted_digests":tuple(x["optical"]["capture_digest"] for x in b["frames"]),
                "clock_session":SESSION,"clock_monotonic_ms":b["frames"][-1]["monotonic_ms"]}
        provenance=self.identity if decision.status in (Status.ACCEPTED,Status.CORROBORATION_REQUIRED) else None
        doc={"current":b,"previous":prev if used else None} if provenance and proof else None
        result=self.readings.record(f,decision,completed_at_ms=end.utc_ms,lease_check=lambda:True,
             diagnostic=diag,provenance=provenance,r3_proof=doc,**kw)
        return result,decision

    def snapshot(self):
        return publication_snapshot(self.settings,lambda _:True,operational_identity=self.identity)[1]

    def test_two_bursts_persist_and_only_then_publish(self):
        f,b,t,d=self.prepared(100000)
        ok,decision=self.commit(f,b,t,d)
        self.assertTrue(ok);self.assertEqual(decision.status,Status.CORROBORATION_REQUIRED)
        self.assertIsNone(self.readings.last_accepted(METER))
        self.assertFalse(any(m.publication_allowed for m in self.snapshot().meters))
        f2,b2,t2,d2=self.prepared(223000)
        ok,decision=self.commit(f2,b2,t2,d2,b)
        self.assertTrue(ok);self.assertEqual(decision.status,Status.ACCEPTED)
        event=self.readings.last_accepted(METER)
        self.assertEqual(event.total_ml,1235000)
        self.assertEqual(event.provenance,self.identity.serialized)
        self.assertTrue(any(m.publication_allowed for m in self.snapshot().meters))
        # The proof is durable and corruption cannot publish even under a qualified adapter.
        with self.store.connect() as db:
            db.execute("UPDATE reading_r3_primary SET proof_sha256=? WHERE observation_id=?",("b"*64,event.observation_id))
        self.assertFalse(any(m.publication_allowed for m in self.snapshot().meters))

    def test_missing_proof_cannot_commit(self):
        f,b,t,d=self.prepared(100000)
        ok,_=self.commit(f,b,t,d,proof=False)
        self.assertFalse(ok);self.assertIsNone(self.readings.last_accepted(METER))
        self.assertTrue(self.commit(f,b,t,d)[0])
        f2,b2,t2,d2=self.prepared(223000)
        self.assertFalse(self.commit(f2,b2,t2,d2,b,proof=False)[0])

    def test_wrong_score_quality_and_conflict_rejected(self):
        def low(e):
            e[0]["reason"]="incomplete";e[0]["wheels"][5].update(candidate=None,score_ppm=699999,reason="below_threshold")
        f,b,t,d=self.prepared(100000,alter=low)
        ok,decision=self.commit(f,b,t,d);self.assertTrue(ok);self.assertEqual(decision.reason,Reason.REGION_UNRESOLVED)
        def poor(e):
            e[0]["reason"]="incomplete";e[0]["wheels"][0].update(candidate=None,quality_known_ppm=969999,reason="quality_rejected")
        f,b,t,d=self.prepared(223000,alter=poor)
        self.assertEqual(self.commit(f,b,t,d)[1].status,Status.REJECTED)
        f,b,t,d=self.prepared(350000);self.assertTrue(self.commit(f,b,t,d)[0])
        f2,b2,t2,d2=self.prepared(473000,raw="00001236")
        ok,decision=self.commit(f2,b2,t2,d2,b)
        self.assertTrue(ok);self.assertEqual(decision.reason,Reason.BURST_DISAGREEMENT)
        self.assertIsNone(self.readings.last_accepted(METER))

    def test_replay_and_prior_forgery(self):
        f,b,t,d=self.prepared(100000);self.assertTrue(self.commit(f,b,t,d)[0])
        f2,b2,t2,d2=self.prepared(223000)
        copy_b=copy.deepcopy(b);copy_b["frames"][0]["optical"]["wheels"][0]["score_ppm"]=860000
        self.assertTrue(pair_decision(b2,copy_b,f2.layout,policy_for(f2.layout,360000000,2),self.identity)[1])
        self.assertFalse(self.commit(f2,b2,t2,d2,copy_b)[0])
        replay=copy.deepcopy(b2)
        replay["frames"][0]["optical"]["capture_digest"]=b["frames"][0]["optical"]["capture_digest"]
        decision,used=pair_decision(replay,b,f2.layout,policy_for(f2.layout,360000000,2),self.identity)
        self.assertFalse(used);self.assertEqual(decision.reason,Reason.REPLAY)

    def test_r3_crop_sheet_identity_budget_and_pruning(self):
        import time
        from reader.digit_evidence import capture_aligned_sheet
        from reader.vision import oriented_image
        from reader.reading_store import Retention
        from fastapi.testclient import TestClient
        from reader.app import create_app
        f,b,t,d=self.prepared(100000);self.assertTrue(self.commit(f,b,t,d)[0])
        frames=[x['optical'] for x in b['frames']]
        self.assertTrue(self.readings.append_v3_shadow(f,d,frames,completed_at_ms=t.utc_ms,
            deadline=time.monotonic()+2,allowed=lambda:True,threshold_ppm=850000,r3_spec=self.spec,profile='target-6-7-70'))
        aligned=oriented_image(JPEG,self.cfg['orientation'])
        sheet=capture_aligned_sheet(aligned,self.cfg,time.monotonic()+3)
        self.assertIsNotNone(sheet)
        kw=dict(completed_at_ms=t.utc_ms,deadline=time.monotonic()+4)
        self.assertNotIn('visual_artifacts',self.readings.v3_shadow(METER,f.observation_id))
        self.assertFalse(self.readings.append_r3_sheets(f,d,((0,'f'*64,sheet),),**kw))
        self.assertFalse(self.readings.append_r3_sheets(f,d,((2,frames[0]['capture_digest'],sheet),),**kw))
        tiny=ReadingStore(self.store,Retention(diagnostic_count=1,diagnostic_total_bytes=1),operational_identity=self.identity,r3_spec=self.spec)
        self.assertFalse(tiny.append_r3_sheets(f,d,((0,frames[0]['capture_digest'],sheet),),**kw))
        self.assertTrue(self.readings.append_r3_sheets(f,d,((0,frames[0]['capture_digest'],sheet),),**kw))
        self.assertFalse(self.readings.append_r3_sheets(f,d,((1,frames[1]['capture_digest'],sheet),),**kw))
        view=self.readings.v3_shadow(METER,f.observation_id)
        self.assertEqual(view['visual_artifacts'],{'schema':'wmr-v3-visual-artifacts-v1','frames':[{
            'frame_index':0,'sequence':frames[0]['sequence'],'capture_digest':frames[0]['capture_digest'],
            'stage':'aligned_region_contact_sheet','width':640,'height':96,'media_type':'image/jpeg'}]})
        self.assertEqual(self.readings.r3_sheet(METER,f.observation_id,0),sheet)
        other='cccccccc-cccc-4ccc-8ccc-cccccccccccc'
        self.assertIsNone(self.readings.r3_sheet(other,f.observation_id,0))
        self.assertIsNone(self.readings.r3_sheet(METER,f.observation_id,1))
        with TestClient(create_app(self.store.path,start_scheduler=False),base_url='http://localhost') as client:
            path=f'/api/v1/meters/{METER}/attempts/{f.observation_id}/v3-shadow'
            self.assertEqual(client.get(path).json()['visual_artifacts'],view['visual_artifacts'])
            response=client.get(path+'/0/sheet');self.assertEqual(response.status_code,200)
            self.assertEqual(response.content,sheet.data);self.assertEqual(response.headers['content-type'],'image/jpeg')
            self.assertEqual(client.get(path+'/1/sheet').status_code,404)
            self.assertEqual(client.get(path.replace(METER,other)+'/0/sheet').status_code,404)
        # A v21 migration is additive. Dropping the optional new table in a
        # v21 fixture must not invalidate prior readings or reconstruct crops.
        with self.store.connect() as db:
            db.execute('DROP TABLE reading_r3_sheets');db.execute('PRAGMA user_version=21')
        self.store.initialize()
        self.assertNotIn('visual_artifacts',self.readings.v3_shadow(METER,f.observation_id))
        self.assertIsNone(self.readings.r3_sheet(METER,f.observation_id,0))
        self.assertTrue(self.readings.append_r3_sheets(f,d,((0,frames[0]['capture_digest'],sheet),),**kw))
        tiny.apply_retention()
        with self.store.connect() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM reading_r3_sheets').fetchone()[0],0)
        self.assertIsNone(self.readings.v3_shadow(METER,f.observation_id))
        self.assertEqual(self.readings.history_snapshot(METER)['attempts'][0]['status'],'provisional')

    def test_historical_failed_last_registration_is_explicitly_unavailable(self):
        import time
        def fail_alignment(frames):frames[-1].update(reason='alignment_failed',wheels=[])
        f,b,t,d=self.prepared(100000,alter=fail_alignment)
        ok,decision=self.commit(f,b,t,d);self.assertTrue(ok);self.assertEqual(decision.status,Status.REJECTED)
        frames=[x['optical'] for x in b['frames']]
        self.assertTrue(self.readings.append_v3_shadow(f,d,frames,completed_at_ms=t.utc_ms,
            deadline=time.monotonic()+2,allowed=lambda:True,threshold_ppm=850000,r3_spec=self.spec,profile='target-6-7-70'))
        self.assertTrue(self.readings.overview(METER)['latest_attempt']['recognition_image_unavailable'])
        self.assertIsNone(self.readings.r3_sheet(METER,f.observation_id,1))

    def test_failed_registration_overlay_never_displays_unaligned_original(self):
        from reader.scheduler_runtime import _diagnostic_overlay
        overlay=_diagnostic_overlay(JPEG,None,self.cfg,'synthetic_alignment_failure')
        with Image.open(io.BytesIO(overlay.data)) as result:
            self.assertEqual(result.size,(640,360))
            self.assertEqual(result.getpixel((600,300)),(28,33,36))
        self.assertNotEqual(overlay.digest,JPEG.digest)

    def test_primary_mode_requires_explicit_compatible_profile(self):
        from unittest.mock import patch
        from reader.r3_primary import configured_primary
        for settings in ({},{"WMR_R3_PRIMARY":"1"},{"WMR_R3_PRIMARY":"1","WMR_V3_SHADOW_MODEL":"r3",
                "WMR_V3_SHADOW_THRESHOLD_PPM":"900000","WMR_V3_SHADOW_PROFILE":"target-6-7-70"}):
            with patch.dict("os.environ",settings,clear=True),patch("reader.r3_primary.load_spec") as load:
                self.assertIsNone(configured_primary());load.assert_not_called()

    def test_wrong_artifacts_not_approved(self):
        wrong=R3Spec("a"*64,JPEG.digest,self.spec.geometry_fingerprint,"b"*64,R3_PRIMARY_QUALITY_SHA)
        self.assertIsNone(approved_r3_identity(wrong))
        with self.assertRaises(ValueError):ReadingStore(self.store,operational_identity=self.identity,r3_spec=wrong)

class R3SingleBurstTests(unittest.TestCase):
    # Same calibrated synthetic fixture; old tests continue exercising the
    # historical two-burst policy, not the new path by accident.
    prepared=R3PrimaryTests.prepared
    snapshot=R3PrimaryTests.snapshot

    def setUp(self):
        R3PrimaryTests.setUp(self)
        self.dual_identity=self.identity;self.dual_readings=self.readings
        self.identity=approved_r3_identity(self.spec,R3_SINGLE_POLICY_ID)
        self.readings=ReadingStore(self.store,operational_identity=self.identity,r3_spec=self.spec)

    def decide(self,f,b):return direct_decision(b,f.layout,policy_for(f.layout,360000000,2,R3_SINGLE_POLICY_ID),self.identity)

    def write(self,f,b,end,diag,decision=None,proof=None,**overrides):
        decision=self.decide(f,b) if decision is None else decision
        self.assertIsNotNone(decision)
        kwargs={"completed_at_ms":end.utc_ms,"lease_check":lambda:True,"diagnostic":diag}
        if decision.status==Status.ACCEPTED:
            kwargs.update(provenance=self.identity,r3_proof={"current":b} if proof is None else proof,
                          accepted_digests=digests_of(b),clock_session=SESSION,clock_monotonic_ms=b["frames"][-1]["monotonic_ms"])
        kwargs.update(overrides)
        return self.readings.record(f,decision,**kwargs)

    def test_direct_single_burst_durable_two_images_and_publication(self):
        f,b,t,d=self.prepared(100000);decision=self.decide(f,b)
        self.assertEqual(decision.status,Status.ACCEPTED);self.assertEqual(len(decision.candidates),2)
        self.assertEqual(decision.accepted.observed_at_ms,b['frames'][-1]['utc_ms'])
        self.assertIsNone(self.readings.last_accepted(METER))
        self.assertFalse(self.write(f,b,t,d,proof={'current':b,'previous':None})) # old shape not promotable
        self.assertFalse(self.write(f,b,t,d,clock_monotonic_ms=0))
        self.assertFalse(self.write(f,b,t,d,lease_check=lambda:False))
        bad=copy.deepcopy(b);bad['frames'][0]['optical']['wheels'][7].update(candidate=None,score_ppm=840000,reason='below_threshold');bad['frames'][0]['optical']['reason']='incomplete'
        self.assertFalse(self.write(f,bad,t,d,decision=decision)) # no partial-wheel proof fabricated
        self.assertTrue(self.write(f,b,t,d))
        event=self.readings.last_accepted(METER);self.assertEqual(event.total_ml,1235000);self.assertEqual(event.provenance,self.identity.serialized)
        self.assertTrue(any(x.publication_allowed for x in self.snapshot().meters))
        self.assertFalse(any(x.publication_allowed for x in publication_snapshot(self.settings,lambda _:True,operational_identity=self.dual_identity)[1].meters))
        with self.store.connect() as db:
            stored=db.execute('SELECT proof FROM reading_r3_primary WHERE observation_id=?',(event.observation_id,)).fetchone()[0]
            self.assertEqual(stored,canonical({'current':b}))
            forged=canonical({'current':b,'previous':None})
            db.execute('UPDATE reading_r3_primary SET proof=?,proof_sha256=? WHERE observation_id=?',(forged,hashlib.sha256(forged.encode()).hexdigest(),event.observation_id))
        self.assertFalse(any(x.publication_allowed for x in self.snapshot().meters))
        with self.store.connect() as db:
            forged_capture=copy.deepcopy(b);forged_capture['frames'][0]['capture_id']='foreign-capture'
            encoded=canonical({'current':forged_capture})
            db.execute('UPDATE reading_r3_primary SET proof=?,proof_sha256=? WHERE observation_id=?',(encoded,hashlib.sha256(encoded.encode()).hexdigest(),event.observation_id))
        self.assertFalse(any(x.publication_allowed for x in self.snapshot().meters))
        with self.store.connect() as db:
            db.execute('UPDATE reading_r3_primary SET proof=?,proof_sha256=? WHERE observation_id=?',(stored,hashlib.sha256(stored.encode()).hexdigest(),event.observation_id))
            db.execute('UPDATE reading_context_clock SET monotonic_ms=0 WHERE observation_id=?',(event.observation_id,))
        self.assertFalse(any(x.publication_allowed for x in self.snapshot().meters))

    def test_unqualified_either_capture_disagreement_and_no_9_to_0_shortcut(self):
        def low(e):e[1]['reason']='incomplete';e[1]['wheels'][-1].update(candidate=None,score_ppm=840000,reason='below_threshold')
        def unknown(e):e[0]['reason']='incomplete';e[0]['wheels'][-1].update(candidate=None,raw_class=10,reason='unknown_class')
        def quality(e):e[0]['reason']='incomplete';e[0]['wheels'][-1].update(candidate=None,quality_known_ppm=969999,reason='quality_rejected')
        def unaligned(e):e[0].update(reason='alignment_failed',wheels=[])
        def conflict(e):e[0]['wheels'][-1].update(candidate=9,raw_class=9);e[1]['wheels'][-1].update(candidate=0,raw_class=0)
        # Even one perfect frame cannot rescue a missing, weak, or contradictory peer.
        for i,alter in enumerate((low,unknown,quality,unaligned,conflict)):
            f,b,t,d=self.prepared(100000+i*10000,alter=alter);result=self.decide(f,b)
            self.assertEqual(result.status,Status.REJECTED);self.assertTrue(self.write(f,b,t,d))
            self.assertIsNone(self.readings.last_accepted(METER))
        self.assertFalse(any(x.publication_allowed for x in self.snapshot().meters))

    def test_native_flow_backward_clock_and_long_gap_controls(self):
        f,b,t,d=self.prepared(100000,raw='00001233');self.assertEqual(self.decide(f,b).reason,Reason.BACKWARD);self.assertTrue(self.write(f,b,t,d))
        f,b,t,d=self.prepared(120000,raw='99999999');self.assertEqual(self.decide(f,b).reason,Reason.FLOW);self.assertTrue(self.write(f,b,t,d))
        f,b,t,d=self.prepared(140000);valid=self.decide(f,b);bad=copy.deepcopy(b);bad['frames'][0]['verified']=False
        self.assertIsNone(self.decide(f,bad));self.assertFalse(self.write(f,bad,t,d,decision=valid))
        bad=copy.deepcopy(b);bad['frames'][1]['monotonic_ms']+=1000
        self.assertIsNone(self.decide(f,bad));self.assertFalse(self.write(f,bad,t,d,decision=valid))
        replay=copy.deepcopy(b);replay['frames'][0]['optical']['capture_digest']=replay['frames'][1]['optical']['capture_digest']
        self.assertIsNone(self.decide(f,replay));self.assertFalse(self.write(f,replay,t,d,decision=valid))
        f,b,t,d=self.prepared(86400000+200000,raw='00001260');result=self.decide(f,b)
        self.assertEqual(result.status,Status.REJECTED);self.assertEqual(result.reason,Reason.LONG_GAP);self.assertTrue(self.write(f,b,t,d))
        self.assertIsNone(self.readings.last_accepted(METER))

    def test_upgrade_and_rollback_provenance_no_old_seed_or_accepted_digest_reuse(self):
        new=self.identity;new_store=self.readings
        self.identity=self.dual_identity;self.readings=self.dual_readings
        f,b,t,d=self.prepared(100000);self.assertTrue(R3PrimaryTests.commit(self,f,b,t,d)[0]);old_pending=b
        self.identity=new;self.readings=new_store
        f2,b2,t2,d2=self.prepared(120000)
        replay=copy.deepcopy(b2);replay['frames'][0]['optical']['capture_digest']=old_pending['frames'][0]['optical']['capture_digest']
        self.assertFalse(self.write(f2,replay,t2,d2))
        self.assertTrue(self.write(f2,b2,t2,d2));event=self.readings.last_accepted(METER)
        # New identity accepted a genuinely fresh pair, old pending remained provisional.
        self.assertEqual(event.provenance,new.serialized)
        self.identity=self.dual_identity;self.readings=self.dual_readings
        self.assertFalse(any(m.publication_allowed for m in self.snapshot().meters))
        f3,b3,t3,d3=self.prepared(150000);self.assertTrue(R3PrimaryTests.commit(self,f3,b3,t3,d3)[0])
        f4,b4,t4,d4=self.prepared(273000);self.assertTrue(R3PrimaryTests.commit(self,f4,b4,t4,d4,b3)[0])
        old_event=self.readings.last_accepted(METER);self.assertEqual(old_event.provenance,self.dual_identity.serialized)
        self.assertTrue(any(m.publication_allowed for m in self.snapshot().meters))
        self.identity=new;self.readings=new_store
        self.assertFalse(any(m.publication_allowed for m in self.snapshot().meters))
        f5,b5,t5,d5=self.prepared(300000);replay=copy.deepcopy(b5)
        replay['frames'][0]['optical']['capture_digest']=b3['frames'][0]['optical']['capture_digest']
        self.assertFalse(self.write(f5,replay,t5,d5)) # old first confirmation digest included
        self.assertTrue(self.write(f5,b5,t5,d5));self.assertTrue(any(m.publication_allowed for m in self.snapshot().meters))

    def test_default_single_explicit_dual_and_invalid_mode_fails_closed(self):
        from unittest.mock import patch
        from reader.r3_primary import configured_primary
        settings={'WMR_R3_PRIMARY':'1','WMR_V3_SHADOW_MODEL':'r3','WMR_V3_SHADOW_THRESHOLD_PPM':'850000','WMR_V3_SHADOW_PROFILE':'target-6-7-70'}
        for mode,expected in ((None,R3_SINGLE_POLICY_ID),('single',R3_SINGLE_POLICY_ID),('dual',R3_PRIMARY_POLICY_ID),('bad',None)):
            env=dict(settings)
            if mode is not None:env['WMR_R3_PRIMARY_MODE']=mode
            with patch.dict('os.environ',env,clear=True),patch('reader.r3_primary.load_spec',return_value=self.spec) as load,patch('reader.r3_primary.load_artifacts',return_value=(b'd',b'q')),patch('reader.r3_primary.R3Worker',return_value=SimpleNamespace(available=True)):
                value=configured_primary()
                if expected is None:self.assertIsNone(value);load.assert_not_called()
                else:self.assertEqual(value.identity.policy_id,expected)


class R3SchedulerTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_scheduler_confirms_second_burst_and_retains_r3_without_v2(self):
        await self._exercise(False)

    async def test_single_mode_real_scheduler_accepts_first_two_and_normal_interval(self):
        await self._exercise(True)

    async def test_learning_retries_transient_optional_write_without_delay_to_acceptance(self):
        from unittest.mock import patch
        from reader.learning_store import LearningStore
        original=LearningStore.collect_burst
        calls=[]
        def transient(store,*args,**kwargs):
            calls.append(True)
            if len(calls)==1:return False
            return original(store,*args,**kwargs)
        with patch.object(LearningStore,'collect_burst',transient):
            await self._exercise(True)
        self.assertGreaterEqual(len(calls),2)

    async def _exercise(self,direct):
        import asyncio
        from reader.host_clock import HostClockSampler
        from reader.r3_primary import R3PrimaryVision
        from reader.scheduler_runtime import AcquisitionRuntime
        from test_v2_operational_runtime import DIGITS,synthetic
        from test_v2_optical_gate import OP
        from test_scheduler_runtime import VirtualUtcClock
        with TemporaryDirectory() as tmp:
            store=Store(Path(tmp)/"db.sqlite3");store.initialize()
            store.create_source(SOURCE,"Synthetic","http://192.168.10.2/image",None,None)
            images=[synthetic(i) for i in range(5)]
            cfg=store.create_setup(METER,"Synthetic",SOURCE,0,images[0],
                 {"quarter_turns":0,"fine_millidegrees":0},DIGITS,[],
                 {**OP,"baseline_m3":"0","frames_per_attempt":2,"retry_count":0,
                  "interval_seconds":300,"ha_included":True,"enabled":True})
            cfg=store.get_configuration(METER)
            spec=R3Spec("a"*64,cfg["reference"]["digest"],geometry_fingerprint(cfg),
                        R3_PRIMARY_DIGIT_SHA,R3_PRIMARY_QUALITY_SHA)
            identity=approved_r3_identity(spec,R3_SINGLE_POLICY_ID if direct else R3_PRIMARY_POLICY_ID)
            readings=ReadingStore(store,operational_identity=identity,r3_spec=spec)
            if direct:
                from reader.learning_store import LearningStore
                learning=LearningStore(store);learning.configure(METER,0,True,'* * * * *','UTC')
            settings=MqttSettingsStore(store.path);settings.initialize()
            settings.patch(settings.public()["revision"],{"url":"mqtt://192.168.10.2","enabled":True})
            clock=VirtualUtcClock()
            sampler=HostClockSampler(assume_synchronized=True,
                    wall_ns=lambda:(clock.utc0+round((clock.monotonic-100)*1000))*1_000_000,
                    monotonic_ns=lambda:round(clock.monotonic*1_000_000_000))
            sampler();clock.advance(1);sampler();clock.advance(1)
            self.assertTrue(sampler().verified)
            class FakeR3:
                available=True
                def infer(self,pixels,deadline):
                    assert len(pixels)==8*96*48*3
                    return [dict(candidate=0 if i<7 else 1,raw_class=0 if i<7 else 1,
                        score_ppm=950000 if i not in (5,6) else 750000,quality_known_ppm=990000,
                        reason="visible_digit") for i in range(8)]
                def close(self):self.available=False
            worker=FakeR3();calls=[]
            async def capture(source):
                calls.append(source["id"]);return images[len(calls)]
            runtime=AcquisitionRuntime(store,readings,capture=capture,recognize=R3PrimaryVision(spec,identity,worker),
                         clock=clock,sample=sampler,grid_wall_ns=None)
            try:
                await runtime.refresh()
                self.assertEqual(runtime.scheduler.dispatch_due(),1)
                await runtime.scheduler.wait_idle()
                first=readings.history_snapshot(METER,10)["attempts"][0]
                self.assertEqual(first["status"],"accepted" if direct else "provisional",first)
                self.assertEqual(len(calls),2)
                self.assertEqual(readings.last_accepted(METER) is not None,direct)
                self.assertEqual(any(m.publication_allowed for m in publication_snapshot(settings,lambda _:True,operational_identity=identity)[1].meters),direct)
                self.assertEqual(readings.v3_shadow(METER,first["observation_id"])["frames"][0]["reason"],"complete")
                if direct:
                    from reader.learning_burst import parse_burst
                    self.assertTrue(await asyncio.to_thread(runtime._learning_idle.wait,5))
                    with store.connect() as db:
                        row=db.execute('SELECT metadata FROM learning_bursts WHERE observation_id=?',(first['observation_id'],)).fetchone()
                        self.assertIsNotNone(row);doc=parse_burst(row[0]);self.assertIsNotNone(doc)
                        self.assertEqual(doc['operational_policy_id'],R3_SINGLE_POLICY_ID)
                        self.assertEqual(doc['policy']['adapter_policy_id'],R3_SINGLE_POLICY_ID)
                self.assertTrue(await asyncio.to_thread(runtime._digit_detail_idle.wait,5))
                visual=readings.v3_shadow(METER,first['observation_id'])['visual_artifacts']['frames']
                self.assertEqual([a['capture_digest'] for a in visual],[x.digest for x in images[1:3]])
                for i in range(2):
                    retained=readings.r3_sheet(METER,first['observation_id'],i)
                    self.assertIsNotNone(retained);self.assertEqual((retained.width,retained.height),(640,96))
                pipelines=readings.v3_shadow(METER,first['observation_id'])['pipeline_artifacts']
                self.assertEqual([a['capture_digest'] for a in pipelines],[x.digest for x in images[1:3]])
                for i in range(2):
                    retained=readings.r3_pipeline_image(METER,first['observation_id'],i)
                    self.assertIsNotNone(retained);self.assertEqual((retained.width,retained.height),(768,864))
                    self.assertEqual([s['stage'] for s in pipelines[i]['stages']],
                        ['original','oriented','aligned','aligned_regions','canonical_rgb','raw_min','chroma_soft','quality_channels'])
                clock.advance(124);self.assertEqual(runtime.scheduler.dispatch_due(),0)
                clock.advance(2);self.assertEqual(runtime.scheduler.dispatch_due(),0 if direct else 1)
                if direct:
                    self.assertEqual(len(calls),2) # 125-second confirmation no longer scheduled.
                    clock.advance(180);self.assertEqual(runtime.scheduler.dispatch_due(),1)
                await runtime.scheduler.wait_idle()
                second=readings.history_snapshot(METER,10)["attempts"][0]
                self.assertEqual(second["status"],"accepted",second)
                self.assertEqual(readings.last_accepted(METER).total_ml,1000)
                self.assertEqual(len(calls),4)
                self.assertTrue(any(m.publication_allowed for m in publication_snapshot(settings,lambda _:True,operational_identity=identity)[1].meters))
            finally:
                runtime.stop_learning();runtime.stop_v3_shadow();runtime.stop_digit_evidence()
                await runtime.scheduler.close()
                await asyncio.to_thread(runtime._learning_idle.wait,5)
                await asyncio.to_thread(runtime._digit_detail_idle.wait,5)
